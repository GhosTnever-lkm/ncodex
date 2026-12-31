"""Bounded project metadata, never a general document/asset index."""
from __future__ import annotations

import fnmatch
from pathlib import PurePosixPath
import re
from core.context_redaction import secret_literal

_CONFIG_NAMES = {"cargo.toml","pyproject.toml","package.json","manifest.json"}
_CONFIG_EXT = {".csproj",".asmdef",".asmref",".meta",".prefab",".unity",".shader"}
_GUID = re.compile(r"\bguid:\s*([a-fA-F0-9]{32})\b")
_TOML_KEY = re.compile(r'^\s*([A-Za-z0-9_.-]+)\s*=\s*(.+)$')
_JSON_PROP = re.compile(r'"([A-Za-z0-9_.@/-]{1,160})"\s*:\s*("[^"\r\n]{1,200}"|\[|\{|true|false|[0-9]+)')
_SAFE_VALUE = re.compile(r'^[A-Za-z0-9_.@/+~^*<>=,! -]{1,160}$')
# Explicitly refuse arbitrary build props, environment variables and URLs. Keys
# in general project config may contain secrets despite innocuous extensions.
_TOML_KEYS = {"name","version","edition","rust-version","requires-python","dependencies","optional-dependencies","workspace","members","codegen-units","opt-level","lto","panic","strip","build-backend","description"}
_XML_KEYS = {"TargetFramework","TargetFrameworks","AssemblyName","RootNamespace","LangVersion","PackageReference","ProjectReference","Reference"}
_JSON_KEYS = {"name","version","references","includePlatforms","excludePlatforms","dependencies","autoReferenced","allowUnsafeCode","overrideReferences","precompiledReferences","rootNamespace","reference"}


def metadata_file(path):
    p=PurePosixPath(path.replace("\\","/"))
    return p.name.casefold() in _CONFIG_NAMES or p.suffix.casefold() in _CONFIG_EXT


def _clean(value):
    value=value.strip().strip('"\'')
    return value if _SAFE_VALUE.fullmatch(value) and not secret_literal(value) else ""


def structure(path, text):
    """Only recognized non-secret build/Unity fields. (line,key,target,kind).
    A GUID reference is a serialized association, not proof of execution.
    """
    p=PurePosixPath(path.replace("\\","/"))
    ext=p.suffix.casefold()
    results=[]; truncated=False
    section=""; refs=False; dependency_section=False
    def emit(i,key,target,kind="config"):
        nonlocal truncated
        if len(results)>=1800:
            truncated=True;return
        if key and len(key)<=160 and not secret_literal(key):
            results.append((i,key,target,kind))
    for i,line in enumerate(text.splitlines(),1):
        # Expressions and source comments are not configuration metadata.
        if len(line)>4000:
            truncated=True;continue
        if ext==".meta":
            m=re.fullmatch(r'\s*guid:\s*([a-fA-F0-9]{32})\s*',line)
            if m: emit(i,m[1].lower(),"","guid_definition")
        elif ext in {".prefab",".unity"}:
            m=_GUID.search(line)
            if m and re.match(r'^\s*(m_Script|m_SourcePrefab|m_CorrespondingSourceObject|m_OriginalSource)s*:',line):emit(i,m[1].lower(),"","guid_reference")
        elif ext==".shader":
            m=re.match(r'^\s*Shader\s+"([\w ./-]{1,150})"',line)
            if m:emit(i,m[1],"","shader")
            m=re.match(r'^\s*#include\s+"([\w ./-]{1,150})"',line)
            if m:emit(i,m[1],"","dependency")
        elif ext==".toml":
            if re.match(r'^\s*\[{1,2}[A-Za-z0-9_.-]+\]{1,2}\s*$',line):
                section=line.strip('[] ')
            m=_TOML_KEY.match(line)
            if not m:continue
            k,v=m.groups()
            dependency_section=bool(re.search(r'(?:^|\.)(?:dev-|build-)?dependencies$',section))
            if k.lower() in {"password","passwd","credentials","token","secret","api_key","auth","access_key"}:continue
            if k in _TOML_KEYS and k!="description":
                emit(i,k,"","config")
                val=_clean(v)
                if val:emit(i,val,"","config_value")
            elif dependency_section:
                emit(i,k,"","dependency")
        elif ext==".csproj":
            for m in re.finditer(r'<([A-Za-z]+)\b(?:\s+[^>]*?)?>([^<>]{0,150})</\1\s*>',line):
                if m[1] in _XML_KEYS:
                    emit(i,m[1],"","config")
                    v=_clean(m[2])
                    if v:emit(i,v,"","config_value")
            for m in re.finditer(r'<(PackageReference|ProjectReference|Reference)\s+Include="([A-Za-z0-9_.@/+\\ -]{1,160})"',line):
                emit(i,m[2].replace("\\","/"),m[1],"dependency")
        elif ext in {".asmdef",".asmref",".json"}:
            # Unity/JS package field extraction, including single-line JSON.
            if '"references"' in line:refs=True
            if '"dependencies"' in line:dependency_section=True
            if refs:
                for m in re.finditer(r'"([A-Za-z0-9_.-]{1,160}|GUID:[a-fA-F0-9]{32})"',line):
                    if m[1]!='references':
                        target=m[1][5:].lower() if m[1].startswith('GUID:') else m[1]
                        emit(i,target,"","dependency")
                if ']' in line:refs=False
            for m in _JSON_PROP.finditer(line):
                key,val=m.groups()
                if key in _JSON_KEYS:
                    emit(i,key,"","config")
                    v=_clean(val.strip('"'))
                    if val.startswith('"') and v:emit(i,v,"","config_value")
                elif dependency_section and re.fullmatch(r'[@A-Za-z0-9_.\-/]{1,160}',key):
                    if not re.search(r'(?:secret|password|token|credential)',key,re.I):emit(i,key,"","dependency")
            if dependency_section and '}' in line:dependency_section=False
    return results,truncated


def ignore_rules(text, base=""):
    """Conservative gitignore subset: positive patterns only. Negations aren't
    permission grants; keep denied and report narrowed coverage. Git config and
    external ignore sources are intentionally not read."""
    rules=[]
    for raw in text.splitlines()[:2000]:
        s=raw.strip()
        if not s or s.startswith(("#","!")) or len(s)>512:continue
        anchored=s.startswith("/")
        s=s.strip("/")
        if not s or ".." in s.split("/"):continue
        rules.append((base,s,anchored or "/" in s))
    return rules


def ignored(rel,rules):
    for base,pat,anchored in rules:
        prefix=base+"/" if base else ""
        if not rel.startswith(prefix):continue
        part=rel[len(prefix):]
        if anchored:
            if fnmatch.fnmatchcase(part,pat) or any(fnmatch.fnmatchcase("/".join(part.split("/")[:i]),pat) for i in range(1,len(part.split("/")))):return True
        elif any(fnmatch.fnmatchcase(x,pat) for x in part.split("/")):
            return True
    return False
