"""Bounded, local, read-only project navigation. SQLite cache is private host state.

Never return source from the database. Each displayed span and edge is checked
against the current workspace policy and the digest of the file opened now.
No subprocesses, models, fetches, or changes to the project.
"""
from __future__ import annotations

import hashlib
import json
from core.project_structure import metadata_file, structure, ignore_rules, ignored
from core import project_watcher
from core.context_redaction import scrub_lines, secret_literal
import os
from pathlib import Path
import re
import sqlite3
import stat
import threading
import time

# Fixed stripe count: spelling many project roots cannot grow a process-global map.
_LOCKS = [threading.Lock() for _ in range(32)]
_VERSION = '11'
_WINDOWS = os.name == 'nt'
_MAX_FILE = 1_500_000
_MAX_FILES = 25000
_MAX_ENTRIES = 90000
_MAX_COLD_BYTES = 32 * 1024 * 1024
_SCAN_SECS = 6.0
_SNAPSHOT_TTL = 2.0
_FULL_RESCAN_SECS = 180.0
_MAX_WINDOWS = 1200
# Explicit source allowlist. Never crawl an arbitrary tree of personal documents.
_EXT = set("py pyi cs js jsx mjs cjs ts mts cts tsx rs go java c h cpp hpp cc cxx hh md rb php kt kts swift lua sh sql html css vue svelte".split())
_SKIP = set("node_modules __pycache__ venv env site-packages bin obj dist build builds out target release debug vendor vendors coverage logs log temp tmp cache caches backups backup archives archive private secrets credentials library packagecache testresults testreports generated intermediates saved crashdumps artifacts artifacts_tmp bepinex plugins_cache userdata user-data browser-profiles browser-data keyrings keychains auth-cache session-store".split())
_SECRET = re.compile(r'(?:^|[._-])(?:secrets?|credentials?|passwords?|passwd|id_rsa|id_ed25519|apikey|api_key|apikeys|api_keys|private_key|privatekeys|service_account|serviceaccount|tokens?|auth_token|authtoken|accesstokens?|refresh_tokens?|clientsecret|client_secret|session_cookie)(?:[._-]|$)',re.I)
_WORD = re.compile(r'[^\W_]+', re.UNICODE)
_CREDENTIAL_LINE = re.compile(r"(?i)(?:\b(?:api[_-]?key|access[_-]?token|auth[_-]?token|password|passwd|passphrase|client[_-]?secret|private[_-]?key)\b[\"']?\s*[:=]\s*[\"']|-----BEGIN [A-Z ]*PRIVATE KEY-----|\bAuthorization\s*[:=]\s*[\"'](?:Bearer|Basic)\b)")
def _public_line(line):
    # Defense-in-depth only. Workspace ACL/blocked paths are authoritative.
    # Never cache/display obvious inline credential material.
    return "[possible credential literal redacted]" if _CREDENTIAL_LINE.search(line) else line

_CAMEL = re.compile(r'(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])')
_STOP = set("a an the is are in to of on and how for from what where which who does do when are where two this why with code function find show me где как что из или в во это на и мне найти покажи работает функция".split())


def _terms(text, count=32):
    words = []
    known = set()
    for token in _WORD.findall(text):
        if len(token) > 96:
            continue
        for w in [token, *_CAMEL.split(token)]:
            w = w.casefold()
            if w not in _STOP and w not in known:
                known.add(w)
                words.append(w)
            if len(words) == count:
                return words
    return words


def _vocab(text, limit):
    return ' '.join(_terms(text[:16000], limit))


def _under(p, root):
    try:
        return os.path.normcase(os.path.commonpath([p,root])) == os.path.normcase(root)
    except (OSError,ValueError):
        return False


def _badstat(st):
    return bool(getattr(st,'st_file_attributes',0) & getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',1024)) or stat.S_ISLNK(st.st_mode)


def _stamp(st):
    return f'{st.st_dev}:{st.st_ino}:{st.st_size}:{st.st_mtime_ns}:{st.st_ctime_ns}'


def _source_stat(st):
    return (not _badstat(st) and stat.S_ISREG(st.st_mode)
            and st.st_nlink==1 and st.st_ino!=0 and 0<=st.st_size<=_MAX_FILE)


def _same_file(path_stat, fd_stat):
    if not _source_stat(path_stat) or not _source_stat(fd_stat):
        return False
    # On Windows, path- and descriptor-based CPython stats may report
    # different creation/ctime values  even for the same ordinary file.
    # Compare their shared identity and modification metadata only across APIs;
    # always compare full stamps within each API before/after the read.
    def common(st):
        return (st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns)
    return (common(path_stat)==common(fd_stat)
            and (_WINDOWS or path_stat.st_ctime_ns==fd_stat.st_ctime_ns))


def _eligible_name(name, directory):
    n=name.casefold()
    if n.startswith('.') or n in _SKIP or _SECRET.search(n):
        return False
    if directory:
        return not n.startswith(('backup_', 'backup-', 'backups_', 'build-', 'cmake-build-'))
    return (metadata_file(n) or n.rpartition('.')[2] in _EXT) and '.' in n and not n.endswith(('.min.js','.min.css','.g.cs','.generated.cs','.designer.cs','.bundle.js','.d.ts.map'))


def eligible_directory(name):
    """True if this single path component is in the traversal policy."""
    return _eligible_name(name,True)


def _permit(p,root,resolve):
    if not _under(p,root):
        return False
    try:
        # WS resolves junctions and symlinks; no aliases accepted even within root.
        return (os.path.normcase(str(resolve(p))) == os.path.normcase(p) and
                os.path.normcase(os.path.realpath(p)) == os.path.normcase(p))
    except Exception:
        return False


def _safe_read(p,root,resolve):
    """Regular file only; validate descriptor identity and scope on both sides."""
    if not _permit(p,root,resolve):
        return None
    try:
        before=os.lstat(p)
        if not _source_stat(before):
            return None
        flags=os.O_RDONLY | getattr(os,'O_BINARY',0) | getattr(os,'O_NOFOLLOW',0) | getattr(os,'O_NONBLOCK',0)
        with os.fdopen(os.open(p,flags),'rb') as f:
            st=os.fstat(f.fileno())
            if not _same_file(before,st) or not _permit(p,root,resolve):
                return None
            data=f.read(_MAX_FILE+1)
            after_fd=os.fstat(f.fileno())
            if not _source_stat(after_fd) or _stamp(after_fd)!=_stamp(st):
                return None
        if len(data)!=st.st_size or b'\0' in data or not _permit(p,root,resolve):
            return None
        after_path=os.lstat(p)
        if not _source_stat(after_path) or _stamp(after_path)!=_stamp(before):
            return None
        return data.decode('utf-8-sig'), hashlib.sha256(data).hexdigest(), _stamp(before)
    except (OSError,UnicodeError,ValueError):
        return None


def _schema(db):
    db.execute('PRAGMA foreign_keys=ON')
    db.execute('PRAGMA trusted_schema=OFF')
    db.execute('PRAGMA temp_store=MEMORY')
    page_size=db.execute('PRAGMA page_size').fetchone()[0]
    db.execute(f'PRAGMA max_page_count={max(1,128*1024*1024//page_size)}')
    # Short-lived connections and rollback journaling work across multiple local processes.
    db.execute('CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, stamp TEXT NOT NULL, digest TEXT NOT NULL, issue TEXT NOT NULL, generation INTEGER NOT NULL, backend TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS spans(id INTEGER PRIMARY KEY, path TEXT NOT NULL, name TEXT, qualified TEXT, kind TEXT, lo INTEGER, hi INTEGER, confidence TEXT NOT NULL)')
    db.execute('CREATE INDEX IF NOT EXISTS span_path ON spans(path)')
    db.execute('CREATE INDEX IF NOT EXISTS span_name ON spans(name COLLATE NOCASE)')
    db.execute('CREATE INDEX IF NOT EXISTS span_qualified ON spans(qualified COLLATE NOCASE)')
    db.execute('CREATE TABLE IF NOT EXISTS edges(path TEXT, owner TEXT, target TEXT, kind TEXT, line INTEGER, full_target TEXT NOT NULL, confidence TEXT NOT NULL)')
    db.execute('CREATE INDEX IF NOT EXISTS edge_source ON edges(path,owner)')
    db.execute('CREATE INDEX IF NOT EXISTS edge_target ON edges(target COLLATE NOCASE)')
    db.execute('CREATE TABLE IF NOT EXISTS scan_state(id INTEGER PRIMARY KEY CHECK(id=1), generation INTEGER, started REAL, finished REAL, root_stamp TEXT, uncertain TEXT, watch_key TEXT, scan_mode TEXT, last_full REAL)')
    db.execute('CREATE TABLE IF NOT EXISTS queue(path TEXT PRIMARY KEY, after_name TEXT NOT NULL, stamp TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS dirty_file(path TEXT PRIMARY KEY)')
    db.execute('CREATE TABLE IF NOT EXISTS ignore_rule(path TEXT, pattern TEXT, anchored INTEGER)')
    try:
        db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS terms USING fts5(names,paths,body,tokenize='porter unicode61')")
        return True
    except sqlite3.OperationalError as e:
        if 'no such module' not in str(e).lower(): raise
        db.execute('CREATE TABLE IF NOT EXISTS words(id INTEGER PRIMARY KEY,names TEXT,paths TEXT,body TEXT)')
        return False


def _forget(db,rel,fts):
    table,key=('terms','rowid') if fts else ('words','id')
    db.execute(f'DELETE FROM {table} WHERE {key} IN (SELECT id FROM spans WHERE path=?)',(rel,))
    for table in ('edges','spans','files'):
        db.execute(f'DELETE FROM {table} WHERE path=?',(rel,))


def _store(db,rel,stamp,text,digest,fts,generation):
    from core.smart_context_parser import parse_source
    original=text.splitlines() or ['']
    lines=scrub_lines(original)
    paths=_vocab(rel,60)
    issue=[]
    if metadata_file(rel):
        entries,clipped=structure(rel,'\n'.join(scrub_lines(original,only_blocks=True)))
        records=[(name,name,kind,i,i,'syntax') for i,name,target,kind in entries]
        refs=[]
        backend='structure'
        if clipped:issue.append('metadata_limit')
    else:
        # Source parser consumes text locally/transiently (like _safe_read already
        # does). Replacing entire literal-containing Python lines with a marker
        # can invalidate otherwise valid syntax, so retain grammar and filter
        # every emitted symbol/reference from masked lines before persistence.
        parsed=parse_source(rel,text)
        masked={i+1 for i,(raw,scrubbed) in enumerate(zip(original,lines)) if raw!=scrubbed}
        backend=parsed.get('backend','unknown')
        records=[('', '', 'text', i+1, min(i+28,len(lines)), 'lexical') for i in range(0,min(len(lines),28*_MAX_WINDOWS),28)]
        for sym in parsed['symbols'][:600]:
            name=sym.get('name','')
            if not name or secret_literal(name) or secret_literal(str(sym.get('qualified',name))):continue
            if int(sym['start']) in masked:continue
            lo=max(1,min(int(sym['start']),len(lines)))
            hi=max(lo,min(int(sym['end']),len(lines)))
            records.append((name[:200],sym.get('qualified',name)[:350],str(sym['kind'])[:50],lo,hi,sym.get('confidence','heuristic')))
        refs=[e for e in parsed['refs'][:1800] if int(e.get('line',0)) not in masked and not secret_literal(str(e.get('target',''))) and not secret_literal(str(e.get('source','')))]
        if len(lines)>28*_MAX_WINDOWS:issue.append('text_tail_limit')
        if parsed.get('truncated') or len(parsed['symbols'])>600 or len(parsed['refs'])>1800:issue.append('syntax_limit')
        if backend=='unparsed':issue.append('syntax_unparsed')
    db.execute('INSERT INTO files VALUES(?,?,?,?,?,?)',(rel,stamp,digest,','.join(issue),generation,backend))
    table,key=('terms','rowid') if fts else ('words','id')
    for name,qualified,kind,lo,hi,confidence in records:
        i=db.execute('INSERT INTO spans(path,name,qualified,kind,lo,hi,confidence) VALUES(?,?,?,?,?,?,?)',(rel,name,qualified,kind,lo,hi,confidence)).lastrowid
        # Metadata only: don't retain/echo unchecked values in config/asset lines.
        body='' if metadata_file(rel) else _vocab('\n'.join(_public_line(line)[:650] for line in lines[lo-1:min(lo+28,hi)]),160)
        db.execute(f'INSERT INTO {table}({key},names,paths,body) VALUES(?,?,?,?)',(i,_vocab(qualified or name,30),paths,body))
        if kind in ('guid_reference','dependency'):
            db.execute('INSERT INTO edges VALUES(?,?,?,?,?,?,?)',(rel,'',name,kind,lo,name,confidence))
    for e in refs:
        full=str(e.get('target','')).strip(' .:')[:250]
        target=re.split(r'[^\w]+',full)[-1][:200]
        line=int(e.get('line',0))
        if target and 1<=line<=len(lines):
            db.execute('INSERT INTO edges VALUES(?,?,?,?,?,?,?)',(rel,str(e.get('source',''))[:250],target,str(e.get('kind','reference'))[:30],line,full,e.get('confidence','heuristic')))


def _under_rel(rel,prefix):
    return not prefix or rel==prefix or rel.startswith(prefix+'/')


def _subtree_pred(rel):
    # Escape SQL wildcard characters; file names may legitimately contain them.
    return rel,rel.replace('!','!!').replace('%','!%').replace('_','!_')+'/%'


def _dirty_paths(root,names,resolve,db):
    """Return (directories, files, deletions), or None for uncertain event aliases."""
    directories=set();files=set();removed=set()
    for raw in names:
        parts=raw.split('/')
        if not raw or any(part in ('','.','..') or ':' in part or '~' in part for part in parts):
            return None
        if any(not _eligible_name(n,True) for n in parts[:-1]):continue
        if raw.endswith('/.gitignore') or raw=='.gitignore':
            rel='/'.join(parts[:-1]);directories.add(rel);continue
        path=os.path.join(root,*parts)
        # Excluded descendants cannot cause private file content to enter the index.
        # Directory NAME events can refer to a removed subtree; no stat required.
        if not _eligible_name(parts[-1],True):continue
        try:st=os.lstat(path)
        except FileNotFoundError:
            # Removed source or whole subtree; compare actual indexed spelling.
            removed.add(raw);continue
        except OSError:return None
        if not _permit(path,root,resolve) or _badstat(st):
            removed.add(raw);continue
        canonical=Path(os.path.realpath(path)).relative_to(root).as_posix()
        if os.path.normcase(canonical)!=os.path.normcase(raw):return None
        if stat.S_ISDIR(st.st_mode):
            directories.add(canonical)
        elif stat.S_ISREG(st.st_mode) and _eligible_name(parts[-1],False):
            files.add(canonical)
    # A parent directory scan supersedes narrower scan tasks.
    collapsed=[]
    for rel in sorted(directories,key=lambda x:(len(x),x)):
        if not any(_under_rel(rel,x) for x in collapsed):collapsed.append(rel)
    return collapsed,sorted(r for r in files if not any(_under_rel(r,x) for x in collapsed)),removed


def _refresh(db,root,resolve,fts,seconds=6.0,force=False):
    """Bounded persistent scans + native Windows recursive change notifications.
    When watcher continuity is lost, overflow occurs, or on periodic verification,
    return to a full resumable scan. External file changes never rely only on
    root directory mtime. Every emitted path is independently revalidated.
    """
    now=time.time()
    root_stat=os.lstat(root);root_stamp=_stamp(root_stat)
    watch,names,lost=project_watcher.changes(root,(root_stat.st_dev,root_stat.st_ino))
    state=db.execute('SELECT generation,started,finished,root_stamp,uncertain,watch_key,scan_mode,last_full FROM scan_state WHERE id=1').fetchone()
    if state:
        generation,started,finished,previous,uncertain,saved_watch,scan_mode,last_full=state
    else:
        generation,started,finished,previous,uncertain,saved_watch,scan_mode,last_full=0,0,0,'','','','full',0
    same_watch=bool(watch and watch==saved_watch and not lost)
    # Fail closed if any event cannot be safely mapped to existing canonical paths.
    dirty=_dirty_paths(root,names,resolve,db) if same_watch else None
    pending_old=bool(state and not finished)
    full_required=(not state or force or (watch and not same_watch) or
                   (same_watch and dirty is None) or
                   (same_watch and not pending_old and now-last_full>=_FULL_RESCAN_SECS) or
                   (not watch and saved_watch) or (pending_old and bool(names)))
    if pending_old and force and not names and not lost and (same_watch or not watch and not saved_watch):
        full_required=False  # continue the requested bounded generation
    if state and finished and not full_required:
        if same_watch and dirty is not None:
            dirs,files,removed=dirty
            if not dirs and not files and not removed and root_stamp==previous:
                return 0,False,generation,finished,uncertain,watch
            # Root mtime alone can't detect nested changes, but an unexplained
            # change when the watcher has no usable events triggers full scan.
            if not dirs and not files and not removed:
                full_required=True
            else:
                generation+=1;started=now;finished=0;scan_mode='incremental'
                db.execute('DELETE FROM queue');db.execute('DELETE FROM dirty_file')
                for rel in set(dirs)|set(removed):
                    if rel:
                        db.execute("UPDATE files SET generation=0 WHERE path=? COLLATE NOCASE OR path LIKE ? ESCAPE '!'",_subtree_pred(rel))
                        db.execute("DELETE FROM ignore_rule WHERE path=? COLLATE NOCASE OR path LIKE ? ESCAPE '!'",_subtree_pred(rel))
                    else:
                        db.execute('UPDATE files SET generation=0')
                        db.execute('DELETE FROM ignore_rule')
                for rel in dirs:db.execute("INSERT OR IGNORE INTO queue VALUES(?,'','')",(rel,))
                for rel in files:
                    db.execute('UPDATE files SET generation=0 WHERE path=? COLLATE NOCASE',(rel,))
                    db.execute('INSERT OR IGNORE INTO dirty_file VALUES(?)',(rel,))
                previous=root_stamp
                db.execute('INSERT OR REPLACE INTO scan_state VALUES(1,?,?,?,?,?,?,?,?)',(generation,started,0,previous,uncertain,watch or '',scan_mode,last_full))
        elif previous==root_stamp and 0<=now-finished<_SNAPSHOT_TTL:
            return 0,False,generation,finished,uncertain,None
        else:
            full_required=True
    if full_required:
        generation+=1;started=now;finished=0;uncertain='';previous=root_stamp;scan_mode='full'
        db.execute('DELETE FROM queue')
        db.execute('DELETE FROM dirty_file')
        db.execute('DELETE FROM ignore_rule')
        db.execute("INSERT INTO queue VALUES('','','')")
        db.execute('INSERT OR REPLACE INTO scan_state VALUES(1,?,?,?,?,?,?,?,?)',(generation,started,0,previous,'',watch or '',scan_mode,last_full))
    parsed=0; consumed=0; entries=0
    deadline=time.monotonic()+max(.05,min(seconds,_SCAN_SECS))
    def current_rules(rel):
        parts=rel.split('/')
        rules=[]
        for i in range(len(parts)):
            parent='/'.join(parts[:i]);path=os.path.join(root,*parts[:i],'.gitignore')
            if os.path.isfile(path):
                found=_safe_read(path,root,resolve)
                if found:rules.extend(ignore_rules(found[0],parent))
        return rules
    while time.monotonic()<deadline and entries<_MAX_ENTRIES and parsed<_MAX_FILES:
        dirty=db.execute('SELECT path FROM dirty_file ORDER BY path LIMIT 1').fetchone()
        if not dirty:break
        rel=dirty[0];path=os.path.join(root,*rel.split('/'))
        if not _permit(path,root,resolve) or ignored(rel,current_rules(rel)):
            db.execute('DELETE FROM dirty_file WHERE path=?',(rel,));continue
        try:
            st=os.lstat(path)
            if consumed+st.st_size>_MAX_COLD_BYTES:break
            if _source_stat(st):
                found=_safe_read(path,root,resolve)
                old=db.execute('SELECT path FROM files WHERE path=? COLLATE NOCASE',(rel,)).fetchall()
                for (name,) in old:_forget(db,name,fts)
                if found:
                    content,digest,stamp=found;consumed+=st.st_size
                    _store(db,rel,stamp,content,digest,fts,generation);parsed+=1
                else:uncertain='unreadable_source'
            else:uncertain='oversized_or_unreadable_source'
        except OSError:uncertain='unreadable_source'
        db.execute('DELETE FROM dirty_file WHERE path=?',(rel,));entries+=1
    while time.monotonic()<deadline and entries<_MAX_ENTRIES:
        item=db.execute('SELECT path,after_name,stamp FROM queue ORDER BY path LIMIT 1').fetchone()
        if not item:break
        rel_dir,after,old_dir_stamp=item
        directory=os.path.join(root,*rel_dir.split('/')) if rel_dir else root
        if not _permit(directory,root,resolve):
            db.execute('DELETE FROM queue WHERE path=?',(rel_dir,)); continue
        try:
            ds=os.lstat(directory); directory_stamp=_stamp(ds)
            if _badstat(ds) or not stat.S_ISDIR(ds.st_mode):raise OSError('directory disappeared')
            if old_dir_stamp and old_dir_stamp!=directory_stamp:
                # Enumeration changed between pages. Restart this directory;
                # already parsed files keep their stamp and aren't reparsed.
                after=''
            if not after:
                db.execute('DELETE FROM ignore_rule WHERE path=?',(rel_dir,))
                ignore_file=os.path.join(directory,'.gitignore')
                if os.path.isfile(ignore_file):
                    found=_safe_read(ignore_file,root,resolve)
                    if found:
                        db.executemany('INSERT INTO ignore_rule VALUES(?,?,?)',ignore_rules(found[0],rel_dir))
            rules=list(db.execute('SELECT path,pattern,anchored FROM ignore_rule WHERE path=? OR path="" OR ? LIKE path||"/%"',(rel_dir,rel_dir)))
            # Sorting bounds cursor continuity without trusting FS enumerator order.
            names=[]
            with os.scandir(directory) as listing:
                for entry in listing:
                    if len(names)>=_MAX_ENTRIES:
                        uncertain='directory_entry_limit';break
                    names.append(entry.name)
            names.sort(key=lambda n:(n.casefold(),n))
            exhausted=True;last=after;last_before=after
            for name in names:
                if after and (name.casefold(),name)<=(after.casefold(),after):continue
                if time.monotonic()>deadline or entries>=_MAX_ENTRIES or consumed>=_MAX_COLD_BYTES or parsed>=_MAX_FILES:
                    exhausted=False;break
                entries+=1
                child=(rel_dir+'/'+name) if rel_dir else name
                p=os.path.join(directory,name)
                last=name
                if name.startswith('.') or ignored(child,rules):
                    last_before=last;continue
                try:
                    st=os.lstat(p)
                    isdir=stat.S_ISDIR(st.st_mode)
                    if not _eligible_name(name,isdir) or _badstat(st) or not _permit(p,root,resolve):continue
                    if isdir:
                        db.execute("INSERT OR IGNORE INTO queue VALUES(?,'','')",(child,))
                        continue
                    if not _source_stat(st):
                        if stat.S_ISREG(st.st_mode) and st.st_size>_MAX_FILE:uncertain='oversized_source'
                        continue
                    cached=db.execute('SELECT stamp FROM files WHERE path=?',(child,)).fetchone()
                    if cached and cached[0]==_stamp(st):
                        db.execute('UPDATE files SET generation=? WHERE path=?',(generation,child)); continue
                    if consumed+st.st_size>_MAX_COLD_BYTES:
                        # Retry this file in the next request; no permanent skip.
                        last=after if name==names[0] else last_before
                        exhausted=False;break
                    found=_safe_read(p,root,resolve)
                    if cached:_forget(db,child,fts)
                    if not found:
                        uncertain='unreadable_source';continue
                    content,digest,stamp=found
                    consumed+=st.st_size
                    _store(db,child,stamp,content,digest,fts,generation)
                    parsed+=1
                except OSError:
                    uncertain='unreadable_source'
                finally:
                    last_before=last
            if exhausted:
                db.execute('DELETE FROM queue WHERE path=?',(rel_dir,))
            else:
                db.execute('UPDATE queue SET after_name=?,stamp=? WHERE path=?',(last,directory_stamp,rel_dir))
                break
        except OSError:
            uncertain='directory_unreadable'
            db.execute('DELETE FROM queue WHERE path=?',(rel_dir,))
    pending=db.execute('SELECT COUNT(*) FROM queue').fetchone()[0]+db.execute('SELECT COUNT(*) FROM dirty_file').fetchone()[0]
    if not pending:
        predicate='generation<>?' if scan_mode=='full' else 'generation=?'
        for rel, in db.execute('SELECT path FROM files WHERE '+predicate,(generation if scan_mode=='full' else 0,)).fetchall():_forget(db,rel,fts)
        finished=time.time()
        if scan_mode=='full':last_full=finished
    if root_stamp!=previous:uncertain='changed_during_scan'
    db.execute('UPDATE scan_state SET finished=?,uncertain=?,root_stamp=?,last_full=? WHERE id=1',(finished,uncertain,previous,last_full))
    return parsed,bool(pending),generation,finished,uncertain,watch


def _hits(db,fts,terms,cap):
    cols='s.path,s.name,s.kind,s.lo,s.hi,f.digest,s.qualified,s.confidence'
    if fts:
        expr=' OR '.join('"'+t+'"' for t in terms)
        sql=f'SELECT {cols},bm25(terms,12,2,1) AS score FROM terms JOIN spans s ON s.id=terms.rowid JOIN files f ON f.path=s.path WHERE terms MATCH ? ORDER BY bm25(terms,12,2,1), s.path, s.lo LIMIT ?'
        rows=list(db.execute(sql,(expr,cap)))
        # Skip weak alternatives for a clear lexical leader; retain plausible
        # contrasting evidence up to the requested result count.
        return [r[:-1] for r in rows if r[-1]<=rows[0][-1]*0.64]
    # Portable fallback for sqlite builds which omit the FTS5 extension.
    score=' + '.join('(12*(instr(" "||w.names||" ",?)>0)+2*(instr(" "||w.paths||" ",?)>0)+(instr(" "||w.body||" ",?)>0))' for _ in terms)
    args=[f' {t} ' for t in terms for _ in range(3)]
    return [r[:-1] for r in db.execute(f'SELECT {cols},({score}) AS rank FROM words w JOIN spans s ON s.id=w.id JOIN files f ON f.path=s.path WHERE rank>0 ORDER BY rank DESC,s.path,s.lo LIMIT ?',args+[cap])]


def _packet(db,root,query,resolve,cap,limit,cache_note,mode='auto',fmt='text',cursor=None,max_ms=6000,refresh=False):
    t=_terms(query[:1200],24)
    if not t and mode!='overview':raise ValueError('query must include a searchable word')
    deadline=time.monotonic()+max(.1,max_ms/1000)
    request_deadline=deadline
    fts=_schema(db)
    try:
        db.execute('BEGIN IMMEDIATE')
        parsed,pending,generation,finished,uncertain,watch=_refresh(db,root,resolve,fts,min(max_ms/1000,_SCAN_SECS),refresh)
        db.commit()
    except sqlite3.DatabaseError as e:
        if getattr(e,'sqlite_errorcode',None)!=sqlite3.SQLITE_FULL:raise
        db.rollback()
        row=db.execute('SELECT generation,finished FROM scan_state WHERE id=1').fetchone()
        generation,finished=row or (0,0)
        parsed=0;pending=True;uncertain='index_full';watch=None
    # A changed generation OR continued indexing must invalidate old rank cursors.
    # Compute a cheap consistent revision from the committed scan state.
    deadline=max(deadline,time.monotonic()+.05)
    db.set_progress_handler(lambda:int(time.monotonic()>deadline),5000)
    try:
        db.execute('BEGIN')
        total,last=db.execute('SELECT count(*),coalesce(sum(length(stamp)+length(digest)),0) FROM files').fetchone()
        qsize=db.execute('SELECT count(*) FROM queue').fetchone()[0]+db.execute('SELECT count(*) FROM dirty_file').fetchone()[0]
        queued=db.execute('SELECT path,after_name FROM queue ORDER BY path LIMIT 1').fetchone()
        rev=hashlib.sha256(repr((generation,total,last,finished,qsize,queued)).encode()).hexdigest()[:16]
        problems=[]
        if pending:problems.append('scan_pending')
        if project_watcher.pending(root,watch):problems.append('changes_pending')
        if uncertain:problems.append(uncertain)
        problems.extend(x[0] for x in db.execute("SELECT distinct issue FROM files WHERE issue<>'' ORDER BY issue LIMIT 8"))
        tag=hashlib.sha256((query+'\0'+mode+'\0'+fmt).encode()).hexdigest()[:12]
        offset=0
        if cursor:
            parts=cursor.split(':')
            if len(parts)!=3 or parts[:2]!=[rev,tag] or not parts[2].isdigit() or not 0<=int(parts[2])<=72:
                raise ValueError('stale/invalid context cursor; repeat without cursor')
            offset=int(parts[2])
        result=_render(db,root,query,t,resolve,cap,limit,fts,parsed,problems,cache_note,mode,fmt,rev,tag,offset,total,qsize,finished,deadline)
        # On platforms without a native watcher, the short fallback TTL can
        # select a cached entry whose live content changed. Never display the
        # stale evidence. If time permits, reconcile once within the original
        # budget rather than requiring a second model call. Existing cursors
        # must not silently migrate to a different revision.
        remaining=int((request_deadline-time.monotonic())*1000)
        retry_stale=(not refresh and not cursor and watch is None and not pending
                     and 'stale_candidate' in problems and remaining>=100)
    except sqlite3.OperationalError as e:
        if 'interrupted' not in str(e).lower():raise
        if fmt=='json':return json.dumps({'coverage':'partial','reason':['query_timeout'],'matches':[]},separators=(',',':'))
        return 'Smart Context: query time budget exhausted; narrow the project or use a more precise symbol.'[:cap]
    finally:
        db.set_progress_handler(None,0)
    if retry_stale:
        db.rollback()  # close the rendering read snapshot; index changes are already committed
        return _packet(db,root,query,resolve,cap,limit,cache_note,mode,fmt,None,remaining,True)
    return result


def _render(db,root,query,t,resolve,cap,limit,fts,parsed,problems,cache_note,view,fmt,revision,tag,offset,total,qsize,finished,deadline):
    graph_terms={'call','calls','caller','callers','usages','usage','uses','dependencies','depend','impact','test','tests'}
    wants_graph=bool(set(t)&graph_terms) or view in {'references','dependencies','tests','affected'}
    wants_tests=bool(set(t)&{'test','tests'}) or view=='tests'
    # Compiler-resolved calls cannot be promised by this lexical engine.
    qualified_ids=re.findall(r'[^\W\d]\w*(?:\.[^\W\d]\w*)+',query[:1200])[:10]
    ids=[w for w in re.findall(r'[^\W\d]\w*',query[:1200]) if len(w)<=120 and w.casefold() not in _STOP|graph_terms and (wants_graph or '_' in w or _CAMEL.search(w) or w==query.strip())][:10]
    if query.strip() and len(query)<=200 and not re.search(r'\s',query):
        ids.insert(0,query)
    exact=[]
    for word in qualified_ids:
        exact.extend(db.execute("""SELECT s.path,s.name,s.kind,s.lo,s.hi,f.digest,s.qualified,s.confidence FROM spans s JOIN files f ON f.path=s.path WHERE s.qualified=? COLLATE NOCASE ORDER BY s.path,s.lo LIMIT 24""",(word,)))
    if not exact:
        ids.sort(key=lambda w:not ('_' in w or _CAMEL.search(w) or w==query.strip()))
        for word in ids:
            exact.extend(db.execute("""SELECT s.path,s.name,s.kind,s.lo,s.hi,f.digest,s.qualified,s.confidence FROM spans s JOIN files f ON f.path=s.path WHERE s.name=? COLLATE NOCASE ORDER BY s.path,s.lo LIMIT 24""",(word,)))
    exact=list(dict.fromkeys(exact))[:72]
    focused=bool(exact)
    candidates=exact or (_hits(db,fts,t,72) if t and view!='overview' else [])
    # Allow module overview without ever dumping an entire directory tree.
    info=[]
    if view=='overview':
        groups=db.execute("SELECT CASE WHEN instr(path,'/')=0 THEN '.' ELSE substr(path,1,instr(path,'/')-1) END AS module,COUNT(*) FROM files GROUP BY module ORDER BY COUNT(*) DESC,module LIMIT 8")
        group_rows=list(groups)
        candidates=[]
    freshness=round(max(0,time.time()-finished),2) if finished else None
    matches=[];match_positions=[];relations=[];seen={};sources={};selected=[]
    retained_bytes=0;retained_lines=0;ignore_cache={}
    def live(rel,digest):
        nonlocal retained_bytes,retained_lines
        if time.monotonic()>deadline:return None
        if os.path.isabs(rel) or '..' in Path(rel).parts:return None
        p=os.path.join(root,*rel.split('/'))
        parts=Path(rel).parts
        if not all(_eligible_name(n,True) for n in parts[:-1]) or not _eligible_name(parts[-1],False):return None
        if not _permit(p,root,resolve):
            if 'policy_changed' not in problems:problems.append('policy_changed')
            return None
        # Ignore changes must take effect even during a cached generation.
        for i in range(len(parts)):
            parent='/'.join(parts[:i]); rule_path=os.path.join(root,*parts[:i],'.gitignore')
            if parent not in ignore_cache:
                r=_safe_read(rule_path,root,resolve) if os.path.isfile(rule_path) else None
                ignore_cache[parent]=ignore_rules(r[0],parent) if r else []
            if ignored(rel,ignore_cache[parent]):
                if 'policy_changed' not in problems:problems.append('policy_changed')
                return None
        if rel not in sources:
            if len(sources)>=40:return None
            found=_safe_read(p,root,resolve)
            sources[rel]=None
            if found:
                length=len(found[0])
                if retained_bytes+length>8_000_000:return None
                lines=scrub_lines(found[0].splitlines())
                if retained_lines+len(lines)>180_000:return None
                retained_bytes+=length;retained_lines+=len(lines)
                sources[rel]=(lines,found[1],found[2])
        record=sources[rel]
        if not record or record[1]!=digest:
            if 'stale_candidate' not in problems:problems.append('stale_candidate')
            return None
        try:
            current=os.lstat(p)
            if not _source_stat(current) or _stamp(current)!=record[2]:
                if 'stale_candidate' not in problems:problems.append('stale_candidate')
                return None
        except OSError:return None
        return record[0]
    if view=='overview':
        remaining=128
        for name,_count in group_rows:
            if remaining<=0 or time.monotonic()>deadline:break
            if name=='.':
                rows=db.execute("SELECT path,digest FROM files WHERE instr(path,'/')=0 LIMIT ?",(remaining,)).fetchall()
            else:
                rows=db.execute("SELECT path,digest FROM files WHERE path LIKE ? ESCAPE '!' ORDER BY path LIMIT ?",(_subtree_pred(name)[1],remaining)).fetchall()
            checked=0
            for rel,h in rows:
                remaining-=1
                if live(rel,h):checked+=1
            if checked:info.append({'module':name,'files':checked,'count_is_lower_bound':checked!=_count})
        if remaining<=0 and 'overview_limit' not in problems:problems.append('overview_limit')
    next_index=offset
    for i,row in enumerate(candidates[offset:],offset):
        if len(matches)>=limit:break
        if time.monotonic()>deadline:
            next_index=i;break
        next_index=i+1
        rel,name,kind,lo,hi,digest,qualified,confidence=row
        lines=live(rel,digest)
        if not lines or not 1<=lo<=hi<=len(lines):continue
        if any(a<=lo<=b for a,b in seen.get(rel,[])):continue
        shown=range(lo,min(hi,lo+(9 if focused else 5))+1)
        if kind=='text':
            best=max(range(lo,min(hi,lo+27)+1),key=lambda n:sum(w in _public_line(lines[n-1])[:700].casefold() for w in t))
            shown=range(max(lo,best-1),min(hi,best+3)+1)
        # A recognized metadata line may contain unrelated secrets; show
        # only the normalized, allowlisted evidence, not its raw contents.
        if metadata_file(rel):
            snippet=f'{lo}: {kind} {qualified or name}'
            if kind=='config':
                # Re-extract a recognized value from the live line rather
                # than echoing a mixed JSON/XML/TOML record verbatim.
                entries,_=structure(rel,lines[lo-1])
                values=[v for _,v,_,k in entries if k=='config_value']
                if len(values)==1:snippet+=' = '+values[0]
        else:
            snippet='\n'.join(f'{n}: {_public_line(lines[n-1])[:180]}' for n in shown)
        label=f'{rel}:{shown.start}-{shown.stop-1} [{kind} {qualified or name}] rev={digest[:12]}'
        match={'path':rel,'lines':[shown.start,shown.stop-1],'symbol':qualified or name,'kind':kind,'confidence':confidence,'rev':digest[:12],'evidence':snippet,'next_read':{'path':os.path.join(root,*rel.split('/')),'offset':shown.start,'limit':len(shown),'count_total':False}}
        matches.append(match);match_positions.append(i)
        seen.setdefault(rel,[]).append((shown.start,shown.stop-1))
        selected.append((rel,name,lo,hi,digest))
    edge_limit=6 if wants_graph else 1
    edge_seen=set()
    def add_relation(path,line,kind,name,confidence,h,owner=None):
        if len(relations)>=edge_limit:return
        key=(path,line,kind,name)
        if key in edge_seen:return
        source=live(path,h)
        if not source or not 1<=line<=len(source):return
        e={'path':path,'line':line,'target':name,'kind':kind,'confidence':confidence,'rev':h[:12]}
        if owner:e['source']=owner
        if wants_graph and not metadata_file(path):e['evidence']=_public_line(source[line-1]).strip()[:90]
        relations.append(e);edge_seen.add(key)
    def test_path(path):
        parts=path.casefold().split('/')
        stem=parts[-1].rsplit('.',1)[0]
        return (any(p in {'test','tests','spec','specs','__tests__'} for p in parts[:-1])
                or stem.startswith('test_') or stem.endswith(('_test','.test','.spec','tests')))
    test_sql="CASE WHEN lower(e.path) LIKE '%test%' OR lower(e.path) LIKE '%spec%' THEN 0 ELSE 1 END," if wants_tests else ""
    for rel,name,lo,hi,digest in selected:
        if not name or len(relations)>=edge_limit:continue
        incoming=db.execute('SELECT e.path,e.line,e.kind,e.full_target,e.confidence,f.digest FROM edges e JOIN files f ON f.path=e.path WHERE e.target=? COLLATE NOCASE ORDER BY '+test_sql+"CASE WHEN e.kind='call' THEN 0 ELSE 1 END,e.path,e.line LIMIT 24",(name,))
        if view!='dependencies':
            for path,line,k,target,conf,h in incoming:
                relation='test' if wants_tests and k=='call' and test_path(path) else k
                add_relation(path,line,relation,target,'name_candidate' if k=='call' else conf,h)
        outgoing=db.execute("""SELECT e.path,e.line,e.kind,e.full_target,e.confidence,f.digest FROM edges e JOIN files f ON f.path=e.path WHERE e.path=? AND (e.line BETWEEN ? AND ? OR ?='dependencies') ORDER BY e.line LIMIT 24""",(rel,lo,hi,view))
        for path,line,k,target,conf,h in outgoing:
            if wants_graph:
                add_relation(path,line,k,target,conf,h,name)
                # Expose verified candidate definition positions, not resolved calls.
                last=re.split(r'[^\w]+',target)[-1]
                definition=db.execute('SELECT s.path,s.lo,f.digest FROM spans s JOIN files f ON f.path=s.path WHERE s.name=? COLLATE NOCASE LIMIT 3',(last,)).fetchall()
                for dp,dl,dh in definition:add_relation(dp,dl,'definition_candidate',target,'name_candidate',dh,name)
    # Unity GUID joins are exact serialized identifiers. They establish asset
    # associations, not a claim about the runtime component executing.
    for rel,name,lo,hi,digest in selected:
        if len(relations)>=edge_limit:break
        if rel.endswith('.cs') and wants_graph:
            for guid,line,h in db.execute("SELECT s.name,s.lo,f.digest FROM spans s JOIN files f ON f.path=s.path WHERE s.path=? AND s.kind='guid_definition' LIMIT 1",(rel+'.meta',)):
                add_relation(rel+'.meta',line,'unity_guid',guid,'serialized',h,rel)
                for path,ln,ref_hash in db.execute("SELECT e.path,e.line,f.digest FROM edges e JOIN files f ON f.path=e.path WHERE e.full_target=? AND e.kind='guid_reference' LIMIT 8",(guid,)):
                    add_relation(path,ln,'unity_component',guid,'serialized',ref_hash,rel)
        elif rel.endswith('.meta') and wants_graph:
            target=rel[:-5]
            for h, in db.execute('SELECT digest FROM files WHERE path=?',(target,)):
                add_relation(target,1,'unity_asset',name,'serialized',h,rel)
    if time.monotonic()>deadline and 'query_time_limit' not in problems:problems.append('query_time_limit')
    next_cursor=f'{revision}:{tag}:{next_index}' if next_index<len(candidates) else None
    payload={'revision':revision,'coverage':'partial' if problems else 'complete','reason':problems,'parsed':parsed,'indexed_files':total,'pending_dirs':qsize,'snapshot_age_s':freshness,'mode':view,'matches':matches,'relations':relations,'modules':info,'next_cursor':next_cursor,'next_step':'read cited exact span; references are syntactic/name candidates, not resolved calls.' if matches else 'No current, permitted matches; try search_text with a specific file/glob, or narrow the project.'}
    if fmt=='json':
        # Trim whole records, never truncate JSON or claim lost evidence.
        def serialize():return json.dumps(payload,ensure_ascii=False,separators=(',',':'))
        while len(serialize())>cap:
            if payload['relations']:payload['relations'].pop()
            elif payload['matches']:
                if len(payload['matches'])==1 and payload['matches'][0]['evidence']:
                    payload['matches'][0]['evidence']=''
                else:
                    payload['matches'].pop()
                    pos=match_positions.pop()
                    payload['next_cursor']=f'{revision}:{tag}:{pos}' if pos>offset else None
                if 'output_limit' not in problems:problems.append('output_limit')
                payload['coverage']='partial'
            elif payload['modules']:payload['modules'].pop()
            else:return json.dumps({'revision':revision,'coverage':'partial','reason':['output_limit'],'next_step':'increase budget or narrow query','matches':[]},separators=(',',':'))
        return serialize()
    status=f'Smart Context | {"FTS5" if fts else "lexical"} lexical; bounded spans | parsed={parsed} | scan={payload["coverage"]} | rev={revision} | files={total} pending={qsize}{cache_note}'
    output=[status]
    used=len(status)
    def append(block,reserve=0):
        nonlocal used
        if used+len(block)+1+reserve>cap:return False
        output.append(block);used+=len(block)+1;return True
    if problems:append('Coverage: '+','.join(problems))
    if 'stale_candidate' in problems or 'policy_changed' in problems:append('Snapshot changed; retry with refresh=true.')
    for item in info:append(f'{item["module"]}: {item["files"]}'+('+' if item.get('count_is_lower_bound') else '')+' verified files')
    # Reserve budget for direct relationships and precise next read.
    reserve=min(360 if relations else 180,cap//3)
    visible=[]
    for pos,m in zip(match_positions,matches):
        lo,hi=m['lines'];label=f'{m["path"]}:{lo}-{hi} [{m["kind"]} {m["symbol"]}] rev={m["rev"]}'
        free=cap-used-len(label)-2-reserve
        if free<0:
            next_cursor=f'{revision}:{tag}:{pos}' if pos>offset else None;break
        # Give additional exact matches a fair share of the evidence budget.
        if len(matches)>1:free=min(free,max(90,(cap-used-reserve)//max(1,len(matches)-len(visible))-len(label)))
        # Preserve meaningful first lines and avoid reporting a wider span than shown.
        snippet=m['evidence']
        if len(snippet)>free:
            bounded=[]
            for line in snippet.splitlines():
                if len('\n'.join(bounded+[line]))>free:break
                bounded.append(line)
            if not bounded:
                next_cursor=f'{revision}:{tag}:{pos}' if pos>offset else None;break
            snippet='\n'.join(bounded)
            hi=lo+len(bounded)-1
            label=f'{m["path"]}:{lo}-{hi} [{m["kind"]} {m["symbol"]}] rev={m["rev"]}'
            m['next_read']['limit']=hi-lo+1
        if append(label+'\n'+snippet,reserve):visible.append(m)
    for e in relations:
        label=f'{e["kind"]} candidate: {e["path"]}:{e["line"]} -> {e["target"]} [{e["confidence"]}]'
        append(label+(' | '+e['evidence'] if e.get('evidence') else ''),100)
    if visible:
        nr=visible[0]['next_read']
        append('Next read_file: '+json.dumps(nr,ensure_ascii=False,separators=(',',':')))
    elif view!='overview':
        append('Matching evidence exceeds budget; increase max_chars or narrow query.' if matches else 'No current, permitted matches; try search_text with a specific file/glob, or narrow the project.')
    if next_cursor:append('next_cursor='+next_cursor)
    return '\n'.join(output)[:cap]


def _check_cache_object(path, *, directory=False):
    st=os.lstat(path)
    if _badstat(st) or (directory and not stat.S_ISDIR(st.st_mode)) or (
            not directory and (not stat.S_ISREG(st.st_mode) or st.st_nlink!=1)):
        raise PermissionError('unsafe index location')
    if os.name=='posix' and (st.st_uid!=os.geteuid() or stat.S_IMODE(st.st_mode)&0o077):
        raise PermissionError('index location is not owner-private')


def smart_context(*,root:str,query:str,cache_dir:str,resolve,max_chars:int=8000,limit:int=6,mode='auto',format='text',cursor=None,max_ms=6000,refresh=False,policy_key='')->str:
    """Search explicitly named project. resolve(abs_path) returns authorized canonical path."""
    if not root or not os.path.isabs(root) or not str(query).strip():raise ValueError('explicit project root and query required')
    root=os.path.normpath(root)
    home=os.path.realpath(os.path.expanduser('~'))
    if (root==os.path.dirname(root) or _under(home,root) or not os.path.isdir(root)
            or not _eligible_name(os.path.basename(root),True) or not _permit(root,root,resolve) or _badstat(os.lstat(root))):
        raise ValueError('choose an allowed, non-symlink project directory (not home or drive root)')
    cap=max(1,min(int(max_chars),24000));limit=max(1,min(int(limit),20))
    cache=os.path.abspath(cache_dir)
    if _under(cache,root) or _under(root,cache):raise ValueError('private cache must be outside the project')
    if os.path.normcase(cache)!=os.path.normcase(os.path.realpath(cache)):raise ValueError('private cache must not be a link')
    from core.smart_context_parser import parser_fingerprint
    key=hashlib.sha256(('\0'.join((_VERSION,parser_fingerprint(),os.path.normcase(root),str(policy_key)))).encode()).hexdigest()
    lock=_LOCKS[int(key[:4],16)%len(_LOCKS)]
    if not lock.acquire(timeout=9):
        raise ValueError('project index busy; retry')
    try:
        db=None
        try:
            os.makedirs(cache,mode=0o700,exist_ok=True)
            _check_cache_object(cache,directory=True)
            path=os.path.join(cache,key+'.sqlite3')
            if not os.path.lexists(path):
                try:
                    fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600);os.close(fd)
                except FileExistsError:  # another host process initialized it
                    pass
            _check_cache_object(path)
            for suffix in ('-journal','-shm','-wal'):
                if os.path.lexists(path+suffix):_check_cache_object(path+suffix)
            db=sqlite3.connect(path,timeout=8)
            return _packet(db,root,query,resolve,cap,limit,'',mode,format,cursor,max_ms,refresh)
        except (OSError,sqlite3.DatabaseError) as e:
            if db: db.close();db=None
            if isinstance(e,sqlite3.OperationalError) and ('locked' in str(e) or 'busy' in str(e)):
                raise ValueError('project index busy; retry') from e
            # No destructive recovery; do not unlink/overwrite a corrupted cache.
            db=sqlite3.connect(':memory:')
            return _packet(db,root,query,resolve,cap,limit,' | temporary index',mode,format,cursor,max_ms,refresh)
        finally:
            if db:db.close()
    finally:
        lock.release()
