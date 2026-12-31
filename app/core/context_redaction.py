"""Conservative defense-in-depth for known inline credential patterns.

No claim of universal secret detection. Keep original line positions.
"""
import re

_REDACTED="[possible credential literal redacted]"
_ASSIGN=re.compile(r"""(?ix)
\b(?:api[_-]?keys?|access[_-]?tokens?|auth[_-]?tokens?|refresh[_-]?tokens?|
passwords?|passwd|passphrase|tokens?|secret|client[_-]?secret|private[_-]?key|
secret[_-]?key|connection[_-]?string|database[_-]?url|authorization)
\b["']?\s*[:=]\s*["']""")
_BEGIN=re.compile(r"-----BEGIN(?: [A-Z0-9]+)* (?:PRIVATE KEY|OPENSSH PRIVATE KEY|SECRET KEY)-----")
_END=re.compile(r"-----END(?: [A-Z0-9]+)* (?:PRIVATE KEY|OPENSSH PRIVATE KEY|SECRET KEY)-----")
_FORMAT=re.compile(r"""(?x)
(?:\b(?:AKIA|ASIA)[A-Z0-9]{16}\b
|\b(?:gh[pousr]_[A-Za-z0-9]{24,}|github_pat_[A-Za-z0-9_]{24,})
|(?<![\w-])sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{24,}
|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}
|\b[A-Za-z][A-Za-z0-9+.-]*://[^\s/@:]{1,100}:[^\s/@]{1,150}@
|\b(?:Bearer|Basic)\s+[A-Za-z0-9+/=_-]{24,}
|["'](?:Bearer|Basic)\s+[A-Za-z0-9+/=_-]{8,})""",re.I)


def secret_literal(value):
    return bool(_ASSIGN.search(value) or _BEGIN.search(value) or _END.search(value) or _FORMAT.search(value))


def scrub_lines(lines, *, only_blocks=False):
    masked=[];inside=False
    for line in lines:
        opens=bool(_BEGIN.search(line));closes=bool(_END.search(line))
        if opens:inside=True
        masked.append(_REDACTED if inside or closes or (not only_blocks and secret_literal(line)) else line)
        if closes:inside=False
    return masked
