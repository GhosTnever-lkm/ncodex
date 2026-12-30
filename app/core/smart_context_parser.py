"""Offline, bounded source navigation; syntactic references are not resolved calls.

parse_source(path, text) takes supplied text only. Optional grammar wheels must
already be installed alongside Ncodex, never fetched at query time. Unsupported
files intentionally return no symbols so the retriever can use text chunks.
"""

from __future__ import annotations

import ast
import functools
import importlib
import importlib.util
import re
import site
import sys
import sysconfig
from pathlib import Path, PurePath

_MAX_CHARS = 256 * 1024
_MAX_SYMBOLS, _MAX_REFS, _MAX_NODES = 1600, 4000, 36000
_EXT = {
    ".py": "python",
    ".pyi": "python",
    ".cs": "csharp",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
    ".go": "go",
    ".rs": "rust",
}
_NATIVE = {
    "csharp": ("tree_sitter_c_sharp", "language"),
    "javascript": ("tree_sitter_javascript", "language"),
    "typescript": ("tree_sitter_typescript", "language_typescript"),
    "tsx": ("tree_sitter_typescript", "language_tsx"),
    "go": ("tree_sitter_go", "language"),
    "rust": ("tree_sitter_rust", "language"),
}


@functools.lru_cache(maxsize=1)
def _trusted_package_dirs():
    paths = [sysconfig.get_path("purelib"), sysconfig.get_path("platlib")]
    if site.ENABLE_USER_SITE:
        paths.append(site.getusersitepackages())
    return tuple(Path(d).resolve() for d in paths if d)


def _trusted_package(name):
    # Never execute a repository file shadowing a wheel on the import path.
    spec = importlib.util.find_spec(name)
    if not spec or not spec.origin:
        return False
    origin = Path(spec.origin).resolve()
    return any(origin.is_relative_to(d) for d in _trusted_package_dirs())


@functools.lru_cache(maxsize=len(_NATIVE))
def _load_language(lang):
    """Cache immutable grammar, never share Parser between requests."""
    entry = _NATIVE.get(lang)
    if not entry:
        return None
    try:
        if not all(_trusted_package(n) for n in ("tree_sitter", entry[0])):
            return None
        from tree_sitter import Language

        return Language(getattr(importlib.import_module(entry[0]), entry[1])())
    except (ImportError, OSError, AttributeError, TypeError, ValueError, RuntimeError):
        return None


@functools.lru_cache(maxsize=1)
def parser_fingerprint() -> str:
    """Use in cache names so native and fallback processes never mix stale graphs."""
    modes = [f"py-{sys.version_info.major}.{sys.version_info.minor}"]
    for lang in sorted(_NATIVE):
        g = _load_language(lang)
        if g is not None:
            modes.append(
                f"{lang}:{getattr(g, 'abi_version', 0)}:{getattr(g, 'semantic_version', None)}"
            )
    return "parser-1/" + "/".join(modes)


class _Output:
    def __init__(self, lang):
        self.data = {
            "language": lang,
            "backend": "unsupported",
            "truncated": False,
            "symbols": [],
            "refs": [],
        }
        self.seen = set()

    def symbol(self, parent, name, kind, start, end, confidence):
        if not name or len(name) > 200:
            return parent
        qualified = (parent + "." + name if parent else name)[-500:]
        if len(self.data["symbols"]) < _MAX_SYMBOLS:
            self.data["symbols"].append(
                {
                    "name": name,
                    "qualified": qualified,
                    "kind": kind,
                    "start": start,
                    "end": max(start, end),
                    "confidence": confidence,
                }
            )
        else:
            self.data["truncated"] = True
        return qualified

    def ref(self, owner, target, kind, line, confidence):
        if not target or len(target) > 250:
            return
        k = (owner, target, kind, line)
        if k in self.seen:
            return
        if len(self.seen) >= _MAX_REFS:
            self.data["truncated"] = True
            return
        self.seen.add(k)
        self.data["refs"].append(
            {
                "source": owner,
                "target": target,
                "kind": kind,
                "line": line,
                "confidence": confidence,
            }
        )


def _pyname(n):
    parts = []
    while isinstance(n, ast.Attribute) and len(parts) < 20:
        parts.append(n.attr)
        n = n.value
    return ".".join(reversed(parts + [n.id])) if isinstance(n, ast.Name) else ""


def _python(text, o):
    try:
        root = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, UnicodeError, OverflowError):
        o.data["backend"] = "unparsed"
        return
    o.data["backend"] = "python-ast"
    stack = [(root, "")]
    count = 0
    while stack:
        node, owner = stack.pop()
        count += 1
        if count > _MAX_NODES:
            o.data["truncated"] = True
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            k = "class" if isinstance(node, ast.ClassDef) else "function"
            first = min([node.lineno] + [d.lineno for d in node.decorator_list])
            inner = o.symbol(owner, node.name, k, first, node.end_lineno or node.lineno, "syntax")
            if k == "class":
                for b in node.bases:
                    o.ref(inner, _pyname(b), "inherits", b.lineno, "syntax")
            # Defaults, decorators and bases are expressions in the enclosing scope.
            for key, value in reversed(list(ast.iter_fields(node))):
                ns = inner if key == "body" else owner
                if isinstance(value, list):
                    stack.extend((v, ns) for v in reversed(value) if isinstance(v, ast.AST))
                elif isinstance(value, ast.AST):
                    stack.append((value, ns))
            continue
        if isinstance(node, ast.Call):
            o.ref(owner, _pyname(node.func), "call", node.lineno, "syntax")
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            prefix = ""
            if isinstance(node, ast.ImportFrom):
                prefix = "." * node.level + (node.module + "." if node.module else "")
            for a in node.names:
                o.ref(owner, prefix + a.name, "import", node.lineno, "syntax")
        stack.extend((c, owner) for c in reversed(list(ast.iter_child_nodes(node))))


_KINDS = {
    "function_declaration": "function",
    "generator_function_declaration": "function",
    "method_declaration": "method",
    "constructor_declaration": "constructor",
    "local_function_statement": "function",
    "method_definition": "method",
    "method_signature": "method",
    "function_item": "function",
    "function_signature_item": "function",
    "type_spec": "type",
    "type_alias": "type",
    "type_alias_declaration": "type",
    "class_declaration": "class",
    "abstract_class_declaration": "class",
    "record_declaration": "record",
    "struct_declaration": "struct",
    "struct_item": "struct",
    "interface_declaration": "interface",
    "trait_item": "trait",
    "enum_declaration": "enum",
    "enum_item": "enum",
    "mod_item": "module",
    "namespace_declaration": "namespace",
    "file_scoped_namespace_declaration": "namespace",
    "property_declaration": "property",
}
_IDENT_PATH = re.compile(r"@?[^\W\d]\w*(?:(?:::|\.)@?[^\W\d]\w*)*\Z", re.UNICODE)


def _ntxt(node):
    if node is None or node.end_byte - node.start_byte > 256:
        return ""
    return (node.text or b"").decode("utf-8", "replace")


def _native(text, lang, grammar, o):
    from tree_sitter import Parser

    data = text.encode("utf-8")
    parser = Parser(grammar)
    # The pinned 0.25.x native binding supports its own parser deadline.
    # A bytes source keeps Node.text available and avoids Python callback overhead.
    parser.timeout_micros = 500_000
    tree = parser.parse(data)
    if tree is None:
        o.data.update(backend="unparsed", truncated=True)
        return
    root = tree.root_node
    o.data["backend"] = "tree-sitter"
    cursor = root.walk()
    namespaces = [""]
    visited = 0
    while True:
        n = cursor.node
        visited += 1
        if visited > _MAX_NODES:
            o.data["truncated"] = True
            return
        typ, owner = n.type, namespaces[-1]
        f = n.child_by_field_name
        line = n.start_point.row + 1
        end = max(line, n.end_point.row + int(n.end_point.column > 0))
        conf = "heuristic" if n.has_error or n.is_missing else "syntax"
        name = _ntxt(f("name"))
        kind = _KINDS.get(typ)
        if (
            typ == "variable_declarator"
            and f("value") is not None
            and f("value").type in ("function_expression", "arrow_function", "generator_function")
        ):
            kind = "function"
        if lang == "go" and typ == "method_declaration":
            recv = f("receiver")
            param = recv.named_child(0) if recv and recv.named_child_count else None
            rtype = param.child_by_field_name("type") if param else None
            recname = _ntxt(rtype).lstrip("*").split("[")[0].strip()
            if _IDENT_PATH.fullmatch(recname):
                owner = recname
        if typ == "impl_item":
            itype = f("type")
            if itype and itype.type == "generic_type":
                itype = itype.child_by_field_name("type")
            itarget = _ntxt(itype)
            if _IDENT_PATH.fullmatch(itarget):
                owner = owner + "." + itarget if owner else itarget
        if kind and _IDENT_PATH.fullmatch(name):
            owner = o.symbol(owner, name, kind, line, end, conf)
        if typ in (
            "call_expression",
            "invocation_expression",
            "object_creation_expression",
            "new_expression",
        ):
            fn = f("function") or f("type") or f("constructor")
            target = _ntxt(fn)
            # An unambiguous terminal generic application is spelling, not type resolution.
            target = re.sub(r"<[^<>]{1,96}>$", "", target).replace("?.", ".")
            if _IDENT_PATH.fullmatch(target):
                o.ref(owner, target, "call", line, conf)
        elif typ in ("import_statement", "import_spec", "using_directive", "use_declaration"):
            src = f("source") or f("path") or f("argument")
            if src is None and typ == "using_directive" and n.named_child_count:
                src = n.named_child(n.named_child_count - 1)
            if src:
                o.ref(owner, _ntxt(src).strip("\"'`"), "import", line, conf)
        elif typ == "base_list":
            for base in n.named_children[:32]:
                s = _ntxt(base).split("<")[0]
                if _IDENT_PATH.fullmatch(s):
                    o.ref(owner, s, "inherits", line, conf)
        # Iterative cursor, no recursion even for malformed deeply nested files.
        if cursor.goto_first_child():
            namespaces.append(owner)
            continue
        while not cursor.goto_next_sibling():
            if not cursor.goto_parent():
                return
            namespaces.pop()


_WORD = re.compile(r"[^\W\d]\w*|\$[\w$]+", re.UNICODE)
_SPACE = re.compile(r"\s+")
_BLOCK_MARK = re.compile(r"/\*|\*/")
_STRING = "#string"
_STOP = frozenset(
    [
        "if",
        "while",
        "foreach",
        "for",
        "catch",
        "switch",
        "lock",
        "using",
        "checked",
        "unchecked",
        "fixed",
        "when",
        "return",
        "throw",
        "typeof",
        "sizeof",
        "nameof",
        "default",
        "await",
        "do",
        "try",
        "else",
        "except",
        "case",
        "base",
        "with",
        "class",
        "struct",
        "new",
        "function",
        "fn",
        "func",
        "catch",
        "this",
        "super",
        "break",
        "continue",
        "match",
    ]
)
_TYPES = {
    "class": "class",
    "struct": "struct",
    "interface": "interface",
    "enum": "enum",
    "record": "record",
    "trait": "trait",
    "namespace": "namespace",
    "mod": "module",
    "type": "type",
}


def _lex(text, lang):
    """Tokenize a bounded prefix, skipping comments/literals instead of matching inside them."""
    toks, ls, literals = [], [], {}
    i, line, size = 0, 1, len(text)
    while i < size and len(toks) < _MAX_NODES:
        start = i
        m = _SPACE.match(text, i)
        if m:
            i = m.end()
        elif text.startswith("//", i):
            i = text.find("\n", i + 2)
            if i < 0:
                i = size
        elif text.startswith("/*", i):
            # Rust allows nested block comments.
            end = i + 2
            if lang == "rust":
                depth = 1
                for delim in _BLOCK_MARK.finditer(text, end):
                    depth += 1 if delim[0] == "/*" else -1
                    if not depth:
                        i = delim.end()
                        break
                else:
                    i = size
            else:
                v = text.find("*/", end)
                i = v + 2 if v >= 0 else size
        else:
            val = None
            if lang == "rust" and text[i] in ("r", "b"):
                raw = re.match(r'b?r(#{0,64})"', text[i : i + 68])
                if raw:
                    tail = '"' + raw[1]
                    end = text.find(tail, i + raw.end())
                    i = size if end < 0 else end + len(tail)
                    val = _STRING
            if val is None and lang == "csharp":
                raw = re.match(r'(?:\$*)("{3,})', text[i : i + 128])
                if raw:
                    end = text.find(raw[1], i + raw.end())
                    i = size if end < 0 else end + len(raw[1])
                    val = _STRING
            if val is None:
                q = text[i]
                verb = lang == "csharp" and (
                    text.startswith('@"', i)
                    or text.startswith('@$"', i)
                    or text.startswith('$@"', i)
                )
                if verb:
                    q = '"'
                    i = text.find('"', i, i + 3)
                if q in ('"', "'", "`") and not (
                    lang == "rust" and q == "'" and re.match(r"'\w+(?!')\b", text[i : i + 256])
                ):
                    i += 1
                    while i < size:
                        if text[i] == q:
                            i += 1
                            if verb and i < size and text[i] == '"':
                                i += 1
                                continue
                            break
                        if not verb and text[i] == "\\" and not (q == "`" and lang == "go"):
                            i = min(size, i + 2)
                        else:
                            i += 1
                    val = _STRING
                else:
                    word = _WORD.match(text, i)
                    if word:
                        i = word.end()
                        val = word.group()[:256]
                    else:
                        val = text[i : i + 2]
                        if val in ("=>", "::", "?.", "->"):
                            i += 2
                        else:
                            val = text[i]
                            i += 1
            if val == _STRING and i - start <= 242 and text[start] in ("'", '"', "`"):
                candidate = text[start + 1 : i - 1]
                if re.fullmatch(r"[\w./@~:-]{1,240}", candidate):
                    literals[len(toks)] = candidate
            toks.append(val)
            ls.append(line)
        line += text.count("\n", start, i)
    return toks, ls, literals, i < size


def _heuristic(text, lang, o):
    t, lines, literals, cut = _lex(text, lang)
    o.data.update(backend="heuristic", truncated=cut)
    size = len(t)
    ident = lambda s: bool(_WORD.fullmatch(s))
    token = lambda i: t[i] if 0 <= i < size else ""
    pairs, stack = {}, []
    for i, x in enumerate(t):
        if x in ("(", "{", "["):
            stack.append((x, i))
        elif x in (")", "}", "]") and stack and stack[-1][0] == {")": "(", "}": "{", "]": "["}[x]:
            _, a = stack.pop()
            pairs[a] = i

    def find(i, marks, cap=96):
        for j in range(i, min(size, i + cap)):
            if t[j] in marks:
                return j
        return -1

    def term(pos):
        if pos < 0:
            return None
        if token(pos) == "{":
            return pairs.get(pos)
        if token(pos) == "=>":
            if token(pos + 1) == "{":
                return pairs.get(pos + 1)
            end = find(pos + 1, {";", "}"}, 320)
            return (end if token(end) == ";" else max(pos, end - 1)) if end >= 0 else pos
        return pos

    def paren(i):
        if token(i + 1) == "(":
            return i + 1
        if token(i + 1) == "<":
            depth = 0
            for j in range(i + 1, min(i + 45, size)):
                if token(j) == "<":
                    depth += 1
                elif token(j) == ">":
                    depth -= 1
                    if depth == 0:
                        return j + 1 if token(j + 1) == "(" else -1
                elif token(j) in (";", "{", "}"):
                    break
        return -1

    # A scope is bounded by actual matched delimiters, not by indentation.
    scopes = []
    declared = set()
    js = lang in ("javascript", "typescript", "tsx")
    for i, x in enumerate(t):
        while scopes and scopes[-1][0] < i:
            scopes.pop()
        owner = scopes[-1][1] if scopes else ""
        parent_kind = scopes[-1][2] if scopes else ""
        skip_call = False

        def add(name, kind, start, stop, anchor=None, parent=owner):
            if stop is None or not 0 <= stop < size or not name:
                return
            q = o.symbol(
                parent,
                name,
                kind,
                lines[start],
                lines[stop],
                "heuristic",
            )
            scopes.append((stop, q, kind))
            if anchor is not None:
                declared.add(anchor)

        if x in _TYPES and ident(token(i + 1)):
            j = i + 1
            if x == "record" and token(j) in ("class", "struct"):
                continue  # the immediately following class/struct records the name
            if lang == "go" and x != "type":
                continue
            name = token(j)
            if x == "namespace":
                while token(j + 1) == "." and ident(token(j + 2)):
                    j += 2
                    name += "." + token(j)
            b = find(j + 1, {"{", ";", "}"})
            if token(b) == "{" and b in pairs:
                add(name, _TYPES[x], i, pairs[b], i + 1)
            elif x == "namespace" and lang == "csharp" and token(b) == ";":
                add(name, "namespace", i, size - 1)
            continue
        if x == "impl" and lang == "rust":
            b = find(i + 1, {"{", ";", "}"})
            if b in pairs:
                ids = [j for j in range(i + 1, b) if t[j] == "for"]
                k = ids[-1] + 1 if ids else i + 1
                if token(k) == "<":
                    close = find(k + 1, {">"}, 30)
                    k = close + 1 if close >= 0 else k
                if ident(token(k)):
                    q = (owner + "." if owner else "") + t[k]
                    scopes.append((pairs[b], q, "impl"))
            continue
        if x in ("function", "fn", "func"):
            j = i + 1
            if js and token(j) == "*":
                j += 1
            prefix = owner
            if lang == "go" and token(j) == "(" and j in pairs:
                receiver = t[j + 1 : pairs[j]][:40]
                if "[" in receiver:
                    receiver = receiver[: receiver.index("[")]
                names = [s for s in receiver if ident(s)]
                prefix = names[-1] if names else owner
                j = pairs[j] + 1
            if ident(token(j)):
                p = paren(j)
                if p in pairs:
                    b = find(pairs[p] + 1, {"{", ";", "}"})
                    if token(b) in ("{", ";"):
                        add(t[j], "function", i, term(b), j, prefix)
            continue
        if js and x in ("const", "let", "var") and ident(token(i + 1)) and token(i + 2) == "=":
            j = i + 3 + (token(i + 3) == "async")
            b = pairs.get(j, j) + 1
            if token(b) == "=>":
                add(t[i + 1], "function", i, term(b), i + 1)
            continue
        if js and x in ("import", "from", "require"):
            j = i + 1 + int(token(i + 1) == "(")
            if j in literals:
                o.ref(owner, literals[j], "import", lines[i], "heuristic")
        if lang == "go" and x == "import":
            until = pairs.get(i + 1, i + 3) if token(i + 1) == "(" else i + 3
            for j in range(i + 1, min(until + 1, i + 256, size)):
                if j in literals:
                    o.ref(owner, literals[j], "import", lines[j], "heuristic")
                    if token(i + 1) != "(":
                        break
        if lang == "rust" and x == "use":
            j = i + 1
            while token(j + 1) == "::" and ident(token(j + 2)):
                j += 2
            if ident(token(i + 1)):
                o.ref(owner, "".join(t[i + 1 : j + 1]), "import", lines[i], "heuristic")
        if lang == "csharp" and x == "using" and ident(token(i + 1)):
            j = i + 1
            while token(j + 1) == "." and ident(token(j + 2)):
                j += 2
            if token(j + 1) == ";":
                o.ref(owner, "".join(t[i + 1 : j + 1]), "import", lines[i], "heuristic")
        p = paren(i)
        if p < 0 or not ident(x) or x in _STOP or i in declared:
            continue
        after = pairs.get(p, -2) + 1
        if lang == "csharp" and token(after) == "where":
            after = find(after + 1, {"{", ";", "=>", "}"}, 64)
        if js and token(after) == ":":
            after = find(after + 1, {"{", ";", "}"}, 64)
        if parent_kind in ("class", "record", "interface", "struct") and token(after) in (
            "{",
            "=>",
            ";",
        ):
            # Member declarations only. Reject initializer calls, dotted calls, etc.
            first = i
            while first > 0 and i - first < 48 and token(first - 1) not in ("{", "}", ";"):
                first -= 1
            pre = t[first:i]
            if (
                (lang == "csharp" or js)
                and not any(s in pre for s in ("=", "=>", "return", "new"))
                and token(i - 1) not in (".", "::", "?.")
            ) and (
                (js or pre or x == owner.split(".")[-1])
                and token(after) != "}"
                and term(after) is not None
            ):
                add(x, "method", first, term(after), i)
                skip_call = True
        if not skip_call:
            j = i
            while j >= 2 and (i - j) < 18 and t[j - 1] in (".", "?.", "::") and ident(t[j - 2]):
                j -= 2
            o.ref(owner, "".join(t[j : i + 1]).replace("?.", "."), "call", lines[i], "heuristic")


def parse_source(path: str, text: str) -> dict:
    """Describe text using 1-based inclusive line spans and *spelled* references.

    A 'syntax' record identifies a syntactic construct; it never promises the
    named target resolves at runtime. 'heuristic' records may be incomplete.
    No package install, repository config, network, subprocess or project import.
    """
    lang = _EXT.get(PurePath(path).suffix.lower(), "unknown")
    o = _Output(lang)
    if len(text) > _MAX_CHARS:
        o.data.update(backend="unparsed", truncated=True)
        return o.data
    if "\x00" in text or not text or lang == "unknown":
        return o.data
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if lang == "python":
        _python(text, o)
    else:
        gram = _load_language(lang)
        if gram is not None:
            try:
                _native(text, lang, gram, o)
                return o.data
            except (ImportError, TypeError, ValueError, OSError, RuntimeError, UnicodeError):
                o = _Output(lang)
        _heuristic(text, lang, o)
    return o.data
