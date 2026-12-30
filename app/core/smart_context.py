"""Bounded, local, read-only project navigation. SQLite cache is private host state.

Never return source from the database. Each displayed span and edge is checked
against the current workspace policy and the digest of the file opened now.
No subprocesses, models, fetches, or changes to the project.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import sqlite3
import stat
import threading
import time

# Fixed stripe count: spelling many project roots cannot grow a process-global map.
_LOCKS = [threading.Lock() for _ in range(32)]
_VERSION = '9'
_WINDOWS = os.name == 'nt'
_MAX_FILE = 1_500_000
_MAX_FILES = 25000
_MAX_ENTRIES = 90000
_MAX_COLD_BYTES = 32 * 1024 * 1024
_SCAN_SECS = 6.0
# Explicit source allowlist. Never crawl an arbitrary tree of personal documents.
_EXT = set("py pyi cs js jsx mjs cjs ts tsx rs go java c h cpp hpp cc cxx hh md rb php kt kts swift lua sh sql html css vue svelte".split())
_SKIP = set("node_modules __pycache__ venv env site-packages bin obj dist build builds out target release debug vendor vendors coverage logs log temp tmp cache caches backups backup archives archive private secrets credentials library packages testresults testreports generated intermediates saved crashdumps artifacts artifacts_tmp bepinex plugins_cache".split())
_SECRET = re.compile(r'(?:^|[._-])(?:secrets?|credentials?|passwords?|passwd|id_rsa|id_ed25519|apikey|api_key|private_key|service_account|tokens?|auth_token)(?:[._-]|$)',re.I)
_WORD = re.compile(r'[^\W_]+', re.UNICODE)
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
    return n.rpartition('.')[2] in _EXT and '.' in n and not n.endswith(('.min.js','.min.css','.g.cs','.generated.cs','.designer.cs','.bundle.js','.d.ts.map'))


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
    db.execute('CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, stamp TEXT NOT NULL, digest TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS spans(id INTEGER PRIMARY KEY, path TEXT NOT NULL, name TEXT, qualified TEXT, kind TEXT, lo INTEGER, hi INTEGER)')
    db.execute('CREATE INDEX IF NOT EXISTS span_path ON spans(path)')
    db.execute('CREATE INDEX IF NOT EXISTS span_name ON spans(name COLLATE NOCASE)')
    db.execute('CREATE INDEX IF NOT EXISTS span_qualified ON spans(qualified COLLATE NOCASE)')
    db.execute('CREATE TABLE IF NOT EXISTS edges(path TEXT, owner TEXT, target TEXT, kind TEXT, line INTEGER)')
    db.execute('CREATE INDEX IF NOT EXISTS edge_source ON edges(path,owner)')
    db.execute('CREATE INDEX IF NOT EXISTS edge_target ON edges(target COLLATE NOCASE)')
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


def _store(db,rel,stamp,text,digest,fts):
    from core.smart_context_parser import parse_source
    parsed=parse_source(rel,text)
    lines=text.splitlines() or ['']
    db.execute('INSERT INTO files VALUES(?,?,?)',(rel,stamp,digest))
    paths=_vocab(rel,60)
    # Always include coarse line windows: comments/module-level UI text matter too.
    records=[('', '', 'text', i+1, min(i+28,len(lines))) for i in range(0,min(len(lines),28*300),28)]
    for s in parsed['symbols'][:600]:
        name=s.get('name','')
        if not name: continue
        lo=max(1,min(int(s['start']),len(lines)))
        hi=max(lo,min(int(s['end']),len(lines)))
        records.append((name[:200],s.get('qualified',name)[:350],str(s['kind'])[:50],lo,hi))
    for name,qualified,kind,lo,hi in records:
        i=db.execute('INSERT INTO spans(path,name,qualified,kind,lo,hi) VALUES(?,?,?,?,?,?)',(rel,name,qualified,kind,lo,hi)).lastrowid
        # No verbatim source copy in index; bounded vocabularies per span.
        body=_vocab('\n'.join(line[:650] for line in lines[lo-1:min(lo+28,hi)]),160)
        table,key=('terms','rowid') if fts else ('words','id')
        db.execute(f'INSERT INTO {table}({key},names,paths,body) VALUES(?,?,?,?)',(i,_vocab(qualified or name,30),paths,body))
    for e in parsed['refs'][:1800]:
        target=re.split(r'[^\w]+',str(e.get('target','')).strip(' .:'))[-1][:200]
        line=int(e.get('line',0))
        if target and 1<=line<=len(lines):
            db.execute('INSERT INTO edges VALUES(?,?,?,?,?)',(rel,str(e.get('source',''))[:250],target,str(e.get('kind','reference'))[:30],line))
    return (parsed.get('truncated',False) or len(lines)>28*300
            or len(parsed['symbols'])>600 or len(parsed['refs'])>1800)


def _refresh(db,root,resolve,fts):
    old=dict(db.execute('SELECT path,stamp FROM files'))
    visited=set(); dirs=[root]; entries=0; parsed=0; consumed=0; incomplete=False; limited=False
    deadline=time.monotonic()+_SCAN_SECS
    while dirs and not incomplete:
        directory=dirs.pop()
        if not _permit(directory,root,resolve):
            continue
        try:
            if _badstat(os.lstat(directory)): continue
            with os.scandir(directory) as listing:
                for entry in listing:
                    entries+=1
                    if entries>_MAX_ENTRIES or len(visited)>=_MAX_FILES or time.monotonic()>deadline:
                        incomplete=True;break
                    name=entry.name
                    if name.startswith('.'): continue
                    try:
                        isdir=entry.is_dir(follow_symlinks=False)
                        if not _eligible_name(name,isdir):continue
                        p=entry.path
                        # Windows DirEntry.stat uses cached enumeration data,
                        # with st_nlink/st_ino/st_dev unset (zero on Python 3.12).
                        # The full lstat carries identity/link count; never
                        # relax those checks or reuse a synthetic zero stamp.
                        st=os.lstat(p) if _WINDOWS else entry.stat(follow_symlinks=False)
                        if _badstat(st) or not _permit(p,root,resolve): continue
                        if isdir: dirs.append(p); continue
                        if not _source_stat(st):continue
                        rel=Path(p).relative_to(root).as_posix()
                        visited.add(rel)
                        if old.get(rel)==_stamp(st):continue
                        if consumed+st.st_size>_MAX_COLD_BYTES:
                            limited=True;continue
                        found=_safe_read(p,root,resolve)
                        if rel in old: _forget(db,rel,fts)
                        if not found: continue
                        content,digest,stamp=found
                        consumed+=st.st_size
                        limited |= bool(_store(db,rel,stamp,content,digest,fts))
                        parsed+=1
                    except OSError:
                        continue
        except OSError:
            continue
    if not incomplete:
        for rel in old.keys()-visited:_forget(db,rel,fts)
    return parsed,incomplete or limited


def _hits(db,fts,terms,cap):
    cols='s.path,s.name,s.kind,s.lo,s.hi,f.digest,s.qualified'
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


def _packet(db,root,query,resolve,cap,limit,cache_note):
    t=_terms(query[:1200],24)
    if not t:raise ValueError('query must include a searchable word')
    fts=_schema(db)
    try:
        db.execute('BEGIN IMMEDIATE')
        parsed,partial=_refresh(db,root,resolve,fts)
        db.commit()
    except sqlite3.DatabaseError as e:
        if getattr(e,'sqlite_errorcode',None)!=sqlite3.SQLITE_FULL: raise
        # Full workspace cache: use the last committed generation, not an
        # unbounded new DB. Every result is still independently revalidated.
        db.rollback();parsed=0;partial=True;cache_note+=' | index full; narrow project'
    deadline=time.monotonic()+2.0
    db.set_progress_handler(lambda:int(time.monotonic()>deadline),5000)
    try:
        return _render(db,root,query,t,resolve,cap,limit,fts,parsed,partial,cache_note)
    except sqlite3.OperationalError as e:
        if 'interrupted' not in str(e).lower(): raise
        return 'Smart Context: query time budget exhausted; narrow the project or use a more precise symbol.'[:cap]
    finally:
        db.set_progress_handler(None,0)

def _render(db,root,query,t,resolve,cap,limit,fts,parsed,partial,cache_note):
    # Snapshot for the read phase; every row remains tied to its content digest.
    db.execute('BEGIN')
    # A named symbol is stronger evidence than a hit on one of its component
    # words. Select its bounded definitions directly; relations can add actual
    # uses. Ordinary free-form questions still use ranked lexical retrieval.
    graph_terms={'call','calls','caller','callers','usages','usage','uses','dependencies','depend','impact','test','tests','вызывает','вызывается','вызов','вызовы','зависит','тесты','тест'}
    wants_graph=bool(set(t)&graph_terms)
    wants_tests=bool(set(t)&{'test','tests','тесты','тест'})
    # Qualified identifiers are matched before simple names, with no wildcard
    # interpretation; otherwise lowercase symbol names work in natural questions.
    qualified_ids=re.findall(r'[^\W\d]\w*(?:\.[^\W\d]\w*)+',query[:1200])[:10]
    ids=[w for w in re.findall(r'[^\W\d]\w*',query[:1200])
         if len(w)<=120 and w.casefold() not in _STOP|graph_terms and
         (wants_graph or '_' in w or _CAMEL.search(w) or w==query.strip())][:10]
    exact=[]
    for word in qualified_ids:
        if len(word)>350:continue
        exact.extend(db.execute("""SELECT s.path,s.name,s.kind,s.lo,s.hi,f.digest,s.qualified FROM spans s
            JOIN files f ON f.path=s.path WHERE s.qualified=? COLLATE NOCASE ORDER BY s.path,s.lo LIMIT 12""",(word,)))
    qualified_focus=bool(exact)
    if not exact:
        # Prefer identifiers with explicit naming syntax to generic words.
        ids.sort(key=lambda w:not ('_' in w or _CAMEL.search(w) or w==query.strip()))
        for word in ids:
            exact.extend(db.execute("""SELECT s.path,s.name,s.kind,s.lo,s.hi,f.digest,s.qualified FROM spans s
                JOIN files f ON f.path=s.path WHERE s.name=? COLLATE NOCASE ORDER BY s.path,s.lo LIMIT 12""",(word,)))
    exact=list(dict.fromkeys(exact))[:72]
    name_counts={}
    for row in exact:name_counts[row[1].casefold()]=name_counts.get(row[1].casefold(),0)+1
    focused=bool(exact)
    candidates=exact or _hits(db,fts,t,72)
    mode='FTS5' if fts else 'lexical'
    header=f'Smart Context | {mode} lexical; bounded spans | parsed={parsed} | scan={"partial" if partial else "complete"}{cache_note}'
    output=[header]; size=len(header); chunks=0; seen={}; sources={}; selected=[]
    # splitlines() on a file with hundreds of thousands of tiny lines consumes
    # much more memory than its bytes. Retain only a bounded number of useful
    # candidates and cap raw text and total line count for this request.
    retained_bytes=0;retained_lines=0
    def live(rel,digest):
        nonlocal retained_bytes,retained_lines
        if os.path.isabs(rel) or '..' in Path(rel).parts:return None
        p=os.path.join(root,*rel.split('/'))
        if not all(_eligible_name(n,True) for n in Path(rel).parts[:-1]) or not _eligible_name(Path(rel).name,False):return None
        if not _permit(p,root,resolve):return None
        if rel not in sources:
            if len(sources)>=40:return None
            found=_safe_read(p,root,resolve)
            sources[rel]=None
            if found:
                length=len(found[0])
                if retained_bytes+length>8_000_000:return None
                lines=found[0].splitlines()
                if retained_lines+len(lines)>180_000:return None
                retained_bytes+=length;retained_lines+=len(lines)
                sources[rel]=(lines,found[1],found[2])
        record=sources[rel]
        if not record or record[1]!=digest:return None
        try:
            current=os.lstat(p)
            if not _source_stat(current) or _stamp(current)!=record[2]:return None
        except OSError:return None
        return record[0]
    def append(block):
        nonlocal size
        if size+len(block)+1>cap:return False
        output.append(block);size+=len(block)+1;return True
    for rel,name,kind,lo,hi,digest,qualified in candidates:
        if chunks>=limit:break
        lines=live(rel,digest)
        if not lines or not 1<=lo<=hi<=len(lines):continue
        if any(a<=lo<=b or lo<=a<=hi for a,b in seen.get(rel,[])):continue
        shown=range(lo,min(hi,lo+(11 if focused else 7))+1)
        if kind=='text':
            best=max(range(lo,min(hi,lo+27)+1),key=lambda i:sum(w in lines[i-1][:700].casefold() for w in t))
            shown=range(max(lo,best-1),min(hi,best+3)+1)
        # Small context budgets request short labels unless disambiguation or
        # relationship evidence needs the full qualified name. Source ranges are unchanged.
        display=(qualified or name) if cap>3200 or qualified_focus or wants_graph or name_counts.get(name.casefold(),0)>1 else '.'.join((qualified or name).rsplit('.',2)[-2:])
        label=f'{rel}:{shown.start}-{shown.stop-1} [{kind} {display}] rev={digest[:12]}'
        # Reserve a bounded portion for requested relationship evidence; then
        # share the remainder across snippets instead of flooding the first hit.
        reserve=min(600,cap//4) if wants_graph else 0
        free=cap-size-2-len(label)-reserve
        if free>=45 and chunks+1<limit and wants_graph:free=max(45,free//min(3,limit-chunks))
        if free<45:break
        # Share budget among results to avoid one minified line exhausting everything.
        snippets='\n'.join(f'{n}: {lines[n-1][:200]}' for n in shown)
        if len(snippets)>free:snippets=snippets[:free-1]+'…'
        if not append(label+'\n'+snippets):break
        chunks+=1;seen.setdefault(rel,[]).append((shown.start,shown.stop-1))
        selected.append((rel,name,lo,hi,digest))
    edges_seen=set()
    def test_path(path):
        parts=path.casefold().split('/')
        stem=parts[-1].rsplit('.',1)[0]
        return any(p in {'test','tests','spec','specs','__tests__'} for p in parts[:-1]) or stem.startswith('test_') or stem.endswith(('_test','.test','.spec','tests'))
    edges_limit=5 if wants_graph else 1
    for rel,name,lo,hi,digest in selected:
        if not name or len(edges_seen)>=edges_limit: continue
        # Candidates are name-based references, not compiler-verified resolution.
        # SQL prioritizes test references BEFORE applying the candidate limit;
        # otherwise lexicographically earlier ordinary callers hide tests.
        order="CASE WHEN lower(e.path) LIKE 'tests/%' OR lower(e.path) LIKE '%/tests/%' OR lower(e.path) LIKE 'test/%' OR lower(e.path) LIKE '%/test/%' OR lower(e.path) LIKE 'spec/%' OR lower(e.path) LIKE '%/spec/%' OR lower(e.path) LIKE 'specs/%' OR lower(e.path) LIKE '%/specs/%' OR lower(e.path) LIKE '!_!_tests!_!_/%' ESCAPE '!' OR lower(e.path) LIKE '%/!_!_tests!_!_/%' ESCAPE '!' OR lower(e.path) LIKE '%/test!_%' ESCAPE '!' OR lower(e.path) LIKE 'test!_%' ESCAPE '!' OR lower(e.path) LIKE '%!_test.%' ESCAPE '!' OR lower(e.path) LIKE '%.test.%' OR lower(e.path) LIKE '%.spec.%' OR lower(e.path) LIKE '%tests.%' THEN 0 ELSE 1 END,CASE WHEN e.kind='call' THEN 0 ELSE 1 END," if wants_tests else "CASE WHEN e.kind='call' THEN 0 ELSE 1 END,"
        incoming=db.execute('SELECT e.path,e.line,e.kind,f.digest FROM edges e JOIN files f ON f.path=e.path WHERE target=? COLLATE NOCASE ORDER BY '+order+' e.path,e.line LIMIT 20',(name,))
        for path,line,k,h in incoming:
            source=live(path,h)
            if not source or not 1<=line<=len(source) or (path,line,name) in edges_seen:continue
            extra=(' | '+source[line-1].strip()[:90]) if wants_graph else ''
            relation='test' if wants_tests and test_path(path) and k=='call' else k
            if append(f'{relation} candidate: {path}:{line} -> {name}'+extra):
                edges_seen.add((path,line,name))
            if len(edges_seen)>=edges_limit:break
        # From this declaration to a plausible callee definition. Only expose a
        # target if both the use and the definition can still be read now.
        outgoing=db.execute("""SELECT e.target,e.line,s.path,s.lo,f.digest
           FROM edges e JOIN spans s ON s.name=e.target COLLATE NOCASE
           JOIN files f ON f.path=s.path
           WHERE e.path=? AND e.line BETWEEN ? AND ?
             AND (e.owner=? OR e.owner LIKE ? ESCAPE '!')
           ORDER BY e.line,s.path,s.lo LIMIT 20""",
           (rel,lo,hi,name,'%.'+name.replace('!','!!').replace('_','!_').replace('%','!%')))
        for symbol,line,path,dline,h in outgoing:
            if len(edges_seen)>=edges_limit:break
            key=(path,dline,symbol)
            source,definition=live(rel,digest),live(path,h)
            if (key in edges_seen or not source or not definition or not 1<=line<=len(source)
                    or not 1<=dline<=len(definition)):continue
            if append(f'definition candidate: {rel}:{line} -> {path}:{dline} | {definition[dline-1].strip()[:100]}'):
                edges_seen.add(key)
    if not chunks:append('No current, permitted matches; try a symbol or path, or narrow the project.')
    else:
        if cap<=3200:
            if wants_graph:append('Refs are syntactic candidates; read cited lines.')
        else:append('Next: use read_file(path, offset) for the cited span; references are syntactic candidates, not resolved calls.')
    return '\n'.join(output)[:cap]


def _check_cache_object(path, *, directory=False):
    st=os.lstat(path)
    if _badstat(st) or (directory and not stat.S_ISDIR(st.st_mode)) or (
            not directory and (not stat.S_ISREG(st.st_mode) or st.st_nlink!=1)):
        raise PermissionError('unsafe index location')
    if os.name=='posix' and (st.st_uid!=os.geteuid() or stat.S_IMODE(st.st_mode)&0o077):
        raise PermissionError('index location is not owner-private')


def smart_context(*,root:str,query:str,cache_dir:str,resolve,max_chars:int=8000,limit:int=6)->str:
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
    key=hashlib.sha256(('\0'.join((_VERSION,parser_fingerprint(),os.path.normcase(root)))).encode()).hexdigest()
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
            return _packet(db,root,query,resolve,cap,limit,'')
        except (OSError,sqlite3.DatabaseError) as e:
            if db: db.close();db=None
            if isinstance(e,sqlite3.OperationalError) and ('locked' in str(e) or 'busy' in str(e)):
                raise ValueError('project index busy; retry') from e
            # No destructive recovery; do not unlink/overwrite a corrupted cache.
            db=sqlite3.connect(':memory:')
            return _packet(db,root,query,resolve,cap,limit,' | temporary index')
        finally:
            if db:db.close()
    finally:
        lock.release()
