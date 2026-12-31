"""Build clean cross-platform Linux and macOS release tarballs (.tar.gz)."""
from __future__ import annotations

import io
import ast
import os
import sys
import tarfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / "app"
DIST_DIR = ROOT / "dist"
_core = ast.parse((APP_DIR / "core" / "platform_config.py").read_bytes())
VERSION = next(ast.literal_eval(n.value) for n in _core.body
               if isinstance(n, ast.Assign) and any(
                   isinstance(t, ast.Name) and t.id == "VERSION" for t in n.targets))

ROOT_FILES = [
    "install.sh",
    "uninstall.sh",
    "LICENSE",
    "README.md",
    "README.ru.md",
    "CHANGELOG.md",
    "SECURITY.md",
]

EXCLUDED_DIRS = {"__pycache__", "bin", "data", "plugins", "target"}
TEXT_EXTS = {".sh", ".py", ".js", ".css", ".html", ".json", ".md", ".txt", ".yaml", ".yml", ".svg"}


def add_file(tf: tarfile.TarFile, src: Path, arcname: str, executable: bool = False) -> None:
    data = src.read_bytes()
    if src.suffix.lower() in TEXT_EXTS:
        data = data.replace(b"\r\n", b"\n")
    info = tarfile.TarInfo(name=arcname)
    info.size = len(data)
    info.mtime = int(time.time())
    info.mode = 0o755 if executable else 0o644
    info.uname = "ncodex"
    info.gname = "ncodex"
    tf.addfile(info, io.BytesIO(data))


def build_tarball(target: str) -> Path:
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    out = DIST_DIR / f"ncodex-{VERSION}-{target}.tar.gz"
    prefix = f"ncodex-{VERSION}-{target}"
    with tarfile.open(out, "w:gz", compresslevel=9) as tf:
        for rel in ROOT_FILES:
            p = ROOT / rel
            if p.is_file():
                add_file(tf, p, f"{prefix}/{rel}", executable=p.suffix == ".sh")
        docs_dir = ROOT / "docs"
        if docs_dir.is_dir():
            for p in sorted(docs_dir.rglob("*")):
                if p.is_file() and p.suffix.lower() in {".md", ".png", ".jpg", ".svg"}:
                    rel = p.relative_to(ROOT).as_posix()
                    add_file(tf, p, f"{prefix}/{rel}")
        for p in sorted(APP_DIR.rglob("*")):
            if not p.is_file():
                continue
            parts = set(p.relative_to(APP_DIR).parts[:-1])
            if parts & EXCLUDED_DIRS:
                continue
            if p.suffix.lower() in {".pyc", ".pyo", ".exe", ".dll", ".log"}:
                continue
            rel = p.relative_to(ROOT).as_posix()
            add_file(tf, p, f"{prefix}/{rel}", executable=(p.name == "ncodex.py"))
    print(f"Built {out} ({out.stat().st_size:,} bytes)")
    return out


def main() -> int:
    targets = sys.argv[1:] or ["linux", "macos"]
    for t in targets:
        build_tarball(t)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
