"""Opt-in MCP catalogue compaction and fresh-read receipts.

No source text is persisted or cached here. A receipt only suppresses an EXACT
repeat of a newly executed, authorized read in the same wire session. Omitting
the receipt obtains the full current result. Session changes/restarts, changed
arguments/content/structured status, and live messages all force a full reply.
"""
from __future__ import annotations

import copy
import hashlib
import hmac
import json
import re
import secrets

_RECEIPT_KEY = secrets.token_bytes(32)
_RECEIPT_RE = re.compile(r"nr1\.[0-9a-f]{64}\Z")
_SID_RE = re.compile(r"[0-9a-f]{32}\Z")
_SAFE_READS = frozenset({"read_file", "list_dir", "find_files", "search_text",
                        "file_outline", "smart_context", "job_output"})
_NONVALIDATING_SCHEMA_KEYS = frozenset({"description", "title", "$comment", "examples"})
_SCHEMA_MAP_KEYS = frozenset({"properties", "patternProperties", "$defs", "definitions", "dependentSchemas"})
_SCHEMA_SINGLE_KEYS = frozenset({"additionalProperties", "additionalItems", "unevaluatedProperties",
    "unevaluatedItems", "contains", "propertyNames", "not", "if", "then", "else", "items"})
_SCHEMA_ARRAY_KEYS = frozenset({"allOf", "anyOf", "oneOf", "prefixItems"})


def _compact_schema(node):
    if isinstance(node, list):
        return [_compact_schema(item) for item in node]
    if not isinstance(node, dict):
        return copy.deepcopy(node)
    out = {}
    for k, v in node.items():
        if k in _NONVALIDATING_SCHEMA_KEYS:
            continue
        if k in _SCHEMA_MAP_KEYS and isinstance(v, dict):
            # Property names are data. A real argument called "description"
            # must survive; prune annotations only inside its schema node.
            out[k] = {name: _compact_schema(schema) for name, schema in v.items()}
        elif k in _SCHEMA_SINGLE_KEYS or k in _SCHEMA_ARRAY_KEYS:
            out[k] = _compact_schema(v)
        elif k == "dependencies" and isinstance(v, dict):
            out[k] = {name: (_compact_schema(dep) if isinstance(dep, dict) else copy.deepcopy(dep))
                      for name, dep in v.items()}
        else:
            # Keep required, enum, const, default and validation keywords
            # byte-for-byte semantically intact, including arbitrary values.
            out[k] = copy.deepcopy(v)
    return out


def _short_description(text, limit=108):
    s = " ".join(str(text or "").split())
    if len(s) <= limit:
        return s
    first = re.split(r"(?<=[.!?])\s+", s, maxsplit=1)[0]
    if len(first) <= limit:
        return first
    prefix = s[:limit - 1]
    if " " in prefix and prefix.rfind(" ") >= limit // 2:
        prefix = prefix[:prefix.rfind(" ")]
    return prefix.rstrip(" ,;:") + "…"


def catalogue(tools, params=None, *, compact_default=False):
    """MCP-compatible tools/list with valid inputSchema; default is unchanged.

    Compact profile is explicitly selected in Ncodex or opted into via
    params._meta.ncodex_compact=true. Setting false requests full schemas.
    Clients that never choose either keep the complete legacy catalogue.
    """
    meta = params.get("_meta") if isinstance(params, dict) else None
    mode = meta.get("ncodex_compact") if isinstance(meta, dict) else None
    use_compact = mode if type(mode) is bool else bool(compact_default)
    if not use_compact:
        return {"tools": tools}
    output = []
    for tool in tools:
        t = copy.deepcopy(tool)
        if t.get("name") not in {"ncodex_help", "workspace_info"}:
            if "description" in t:
                t["description"] = _short_description(t["description"])
            if "inputSchema" in t:
                t["inputSchema"] = _compact_schema(t["inputSchema"])
            if "outputSchema" in t:
                t["outputSchema"] = _compact_schema(t["outputSchema"])
            if isinstance(t.get("annotations"), dict):
                t["annotations"].pop("title", None)
        output.append(t)
    return {"tools": output, "_meta": {
        "ncodex_compact": True,
        "ncodex_full_schema": "ncodex_help(topic='tool', tool='<active tool name>')",
        "ncodex_note": "Only annotations shortened; input/validation contract unchanged."
    }}


def full_schema(tools, name):
    """Return the full definition of one currently available tool, no widening."""
    if isinstance(name, str):
        for t in tools:
            if t.get("name") == name:
                return copy.deepcopy({k: v for k, v in t.items() if not k.startswith("_")})
    return None


def _receipt(name, args, owner, content, status):
    encoded = json.dumps([name, args, owner, content, status], ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    return "nr1." + hmac.new(_RECEIPT_KEY, encoded, hashlib.sha256).hexdigest()


def maybe_compact(name, args, ctx, response, meta=None):
    """Optionally return a digest receipt or an unchanged marker after actual read.

    No replay/caching of source bytes. A caller without the previous receipt,
    or with an old receipt for any different content, sees a full fresh result.
    The dispatcher must mark no_result_dedup for user/agent notices or an
    uninitialized/invalid wire identity.
    """
    if not isinstance(meta, dict) or meta.get("ncodex_dedup") is not True:
        return response
    if name not in _SAFE_READS or not isinstance(args, dict) or not isinstance(ctx, dict):
        return response
    if ctx.get("internal") or ctx.get("no_result_dedup") or ctx.get("bad_sid_header"):
        return response
    sid = ctx.get("sid")
    if not isinstance(sid, str) or not _SID_RE.fullmatch(sid):
        return response
    if not isinstance(response, dict) or response.get("isError") or response.get("error"):
        return response
    if response.get("_meta"):
        return response
    content = response.get("content")
    if not isinstance(content, list) or not content:
        return response
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "text" or not isinstance(block.get("text"), str):
            return response
        upper = block["text"].upper()
        if ("URGENT LIVE MESSAGE" in upper or "[SWARM]" in upper or
                "REVOKED MESSAGE" in upper or "REPLY REQUIRED" in upper):
            return response
    status = response.get("structuredContent")
    if status is None:
        status = {}
    if not isinstance(status, dict) or status.get("ok", True) is not True:
        return response
    if status.get("outcome_unknown") or status.get("output_clipped"):
        return response
    # Neither receipts nor private identity are logged here. The content is
    # already present in a response delivered after normal tool authorization.
    try:
        receipt = _receipt(name, args, sid, content, status)
    except (TypeError, ValueError, UnicodeError):
        return response
    previous = meta.get("ncodex_previous_receipt")
    same = (isinstance(previous, str) and _RECEIPT_RE.fullmatch(previous)
            and hmac.compare_digest(previous, receipt))
    res = dict(response)
    res["structuredContent"] = dict(status)
    res["structuredContent"].update(result_receipt=receipt, unchanged=bool(same))
    if same:
        res["content"] = [{"type": "text", "text":
            "Unchanged: freshly verified same result. Omit the previous receipt for full current output."}]
    return res
