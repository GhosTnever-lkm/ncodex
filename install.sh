#!/usr/bin/env bash
# Ncodex v2.2.0 cross-platform installer for Linux & macOS.
# Usage: ./install.sh [--yes] [--enable] [--lang <code>] [--with-screen] [--no-setup] [--dry-run]
set -euo pipefail

VERSION="2.2.0"
APP_NAME="ncodex"
AUTO_YES=0
ENABLE_SVC=0
WITH_SCREEN=0
RUN_SETUP=1
DRY_RUN=0
UI_LANG=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --yes|-y) AUTO_YES=1 ;;
    --enable) ENABLE_SVC=1 ;;
    --with-screen) WITH_SCREEN=1 ;;
    --no-setup) RUN_SETUP=0 ;;
    --dry-run) DRY_RUN=1 ;;
    --lang)
      shift
      UI_LANG="${1:-}"
      ;;
    --help|-h)
      echo "Ncodex v${VERSION} installer (Linux & macOS)"
      echo "Options:"
      echo "  --yes, -y        Accept prompts automatically"
      echo "  --enable         Register and start background service (systemd / launchd)"
      echo "  --lang <code>    Set UI language (auto, en, ru, uk, de, fr, es, pt-BR, pl, tr, zh-CN, ja, ko)"
      echo "  --with-screen    (Linux) Also install Xvfb + openbox + tesseract for hidden agent screen"
      echo "  --no-setup       Skip interactive first-run setup wizard"
      echo "  --dry-run        Show planned actions without modifying the system"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
  shift
done

run() {
  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "[dry-run] $*"
  else
    "$@"
  fi
}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_APP="${SCRIPT_DIR}/app"
if [[ ! -f "${SRC_APP}/ncodex.py" ]]; then
  echo "Error: app/ncodex.py not found next to install.sh" >&2
  exit 1
fi

OS="$(uname -s)"
ARCH="$(uname -m)"
echo "==> Installing Ncodex v${VERSION} (${OS} / ${ARCH})"

if [[ "$OS" == "Darwin" ]]; then
  INSTALL_DIR="${HOME}/Library/Application Support/${APP_NAME}/app"
  BIN_DIR="${HOME}/.local/bin"
  CFG_DIR="${XDG_CONFIG_HOME:-${HOME}/Library/Application Support/${APP_NAME}}"
  PKG_MGR="none"
  command -v brew >/dev/null 2>&1 && PKG_MGR="brew"
elif [[ "$OS" == "Linux" ]]; then
  INSTALL_DIR="${HOME}/.local/share/${APP_NAME}"
  BIN_DIR="${HOME}/.local/bin"
  CFG_DIR="${XDG_CONFIG_HOME:-${HOME}/.config/${APP_NAME}}"
  PKG_MGR="none"
  for m in pacman apt-get dnf zypper; do
    if command -v "$m" >/dev/null 2>&1; then
      PKG_MGR="$m"
      break
    fi
  done
else
  echo "Unsupported OS: ${OS}. On Windows, run Ncodex-Setup-${VERSION}-x64.exe." >&2
  exit 1
fi

# Check Python 3.10+
PY_BIN=""
for cand in python3 python; do
  if command -v "$cand" >/dev/null 2>&1; then
    if "$cand" - <<'PY' >/dev/null 2>&1
import sys
raise SystemExit(0 if sys.version_info >= (3, 10) else 1)
PY
    then
      PY_BIN="$(command -v "$cand")"
      break
    fi
  fi
done

install_deps() {
  local want_pkgs=()
  if [[ "$OS" == "Darwin" ]]; then
    [[ -z "$PY_BIN" ]] && want_pkgs+=(python@3.12)
    command -v rg >/dev/null 2>&1 || want_pkgs+=(ripgrep)
    command -v cloudflared >/dev/null 2>&1 || want_pkgs+=(cloudflared)
    if [[ ${#want_pkgs[@]} -gt 0 && "$PKG_MGR" == "brew" ]]; then
      echo "==> Installing recommended packages via Homebrew: ${want_pkgs[*]}"
      run brew install "${want_pkgs[@]}" || true
    fi
  elif [[ "$OS" == "Linux" ]]; then
    case "$PKG_MGR" in
      pacman)
        [[ -z "$PY_BIN" ]] && want_pkgs+=(python)
        command -v git >/dev/null 2>&1 || want_pkgs+=(git)
        command -v rg >/dev/null 2>&1 || want_pkgs+=(ripgrep)
        command -v bwrap >/dev/null 2>&1 || want_pkgs+=(bubblewrap)
        command -v notify-send >/dev/null 2>&1 || want_pkgs+=(libnotify)
        command -v cloudflared >/dev/null 2>&1 || want_pkgs+=(cloudflared)
        if [[ "$WITH_SCREEN" -eq 1 ]]; then
          want_pkgs+=(xorg-server-xvfb openbox tesseract tesseract-data-eng tesseract-data-rus)
        fi
        [[ ${#want_pkgs[@]} -gt 0 ]] && run sudo pacman -S --needed --noconfirm "${want_pkgs[@]}" || true
        ;;
      apt-get)
        [[ -z "$PY_BIN" ]] && want_pkgs+=(python3)
        command -v git >/dev/null 2>&1 || want_pkgs+=(git)
        command -v rg >/dev/null 2>&1 || want_pkgs+=(ripgrep)
        command -v bwrap >/dev/null 2>&1 || want_pkgs+=(bubblewrap)
        command -v notify-send >/dev/null 2>&1 || want_pkgs+=(libnotify-bin)
        if [[ "$WITH_SCREEN" -eq 1 ]]; then
          want_pkgs+=(xvfb openbox tesseract-ocr tesseract-ocr-eng tesseract-ocr-rus)
        fi
        if [[ ${#want_pkgs[@]} -gt 0 ]]; then
          run sudo apt-get update
          run sudo apt-get install -y "${want_pkgs[@]}" || true
        fi
        ;;
      dnf)
        [[ -z "$PY_BIN" ]] && want_pkgs+=(python3)
        command -v git >/dev/null 2>&1 || want_pkgs+=(git)
        command -v rg >/dev/null 2>&1 || want_pkgs+=(ripgrep)
        command -v bwrap >/dev/null 2>&1 || want_pkgs+=(bubblewrap)
        command -v notify-send >/dev/null 2>&1 || want_pkgs+=(libnotify)
        if [[ "$WITH_SCREEN" -eq 1 ]]; then
          want_pkgs+=(xorg-x11-server-Xvfb openbox tesseract tesseract-langpack-eng tesseract-langpack-rus)
        fi
        [[ ${#want_pkgs[@]} -gt 0 ]] && run sudo dnf install -y "${want_pkgs[@]}" || true
        ;;
      zypper)
        [[ -z "$PY_BIN" ]] && want_pkgs+=(python3)
        command -v git >/dev/null 2>&1 || want_pkgs+=(git)
        command -v rg >/dev/null 2>&1 || want_pkgs+=(ripgrep)
        command -v bwrap >/dev/null 2>&1 || want_pkgs+=(bubblewrap)
        command -v notify-send >/dev/null 2>&1 || want_pkgs+=(libnotify-tools)
        if [[ "$WITH_SCREEN" -eq 1 ]]; then
          want_pkgs+=(xvfb-run openbox tesseract-ocr)
        fi
        [[ ${#want_pkgs[@]} -gt 0 ]] && run sudo zypper install -y "${want_pkgs[@]}" || true
        ;;
    esac
  fi
}

if [[ "$PKG_MGR" != "none" ]]; then
  if [[ "$AUTO_YES" -eq 1 ]]; then
    install_deps
  else
    read -r -p "Install recommended system tools (${PKG_MGR})? [Y/n] " ans || ans="n"
    if [[ -z "$ans" || "$ans" =~ ^[Yy] ]]; then
      install_deps
    fi
  fi
fi

if [[ -z "$PY_BIN" ]]; then
  PY_BIN="$(command -v python3 || command -v python || true)"
fi
if [[ -z "$PY_BIN" ]]; then
  echo "Error: Python 3.10+ is required." >&2
  exit 1
fi
echo "==> Using Python: ${PY_BIN}"

# Copy application files (never copy runtime data/secrets)
echo "==> Copying files to ${INSTALL_DIR}"
run mkdir -p "${INSTALL_DIR}" "${BIN_DIR}"
if [[ "$DRY_RUN" -eq 0 ]]; then
  # Remove old __pycache__ and copy cleanly
  rm -rf "${INSTALL_DIR:?}"/*
  cp -R "${SRC_APP}/." "${INSTALL_DIR}/"
  rm -rf "${INSTALL_DIR}/data" "${INSTALL_DIR}/plugins" "${INSTALL_DIR}/bin" "${INSTALL_DIR}"/__pycache__
  find "${INSTALL_DIR}" -name "__pycache__" -type d -exec rm -rf {} + 2>/dev/null || true
fi

# Create CLI shim
SHIM="${BIN_DIR}/ncodex"
if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "[dry-run] create shim ${SHIM}"
else
  cat > "${SHIM}" <<EOF
#!/usr/bin/env bash
exec "${PY_BIN}" "${INSTALL_DIR}/ncodex.py" "\$@"
EOF
  chmod +x "${SHIM}"
fi

# Optional Linux desktop entry + icon
if [[ "$OS" == "Linux" ]]; then
  APP_DESKTOP_DIR="${HOME}/.local/share/applications"
  ICON_DIR="${HOME}/.local/share/icons/hicolor/scalable/apps"
  run mkdir -p "${APP_DESKTOP_DIR}" "${ICON_DIR}"
  if [[ "$DRY_RUN" -eq 0 ]]; then
    [[ -f "${INSTALL_DIR}/ncodex.svg" ]] && cp "${INSTALL_DIR}/ncodex.svg" "${ICON_DIR}/ncodex.svg"
    cat > "${APP_DESKTOP_DIR}/ncodex.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=ncodex
Comment=Universal AI MCP bridge & Swarm Command Center
Exec=${SHIM} gui
Icon=ncodex
Terminal=false
Categories=Development;Utility;
EOF
  fi
fi

# Seed initial UI language if requested and config doesn't exist yet
if [[ -n "$UI_LANG" && "$DRY_RUN" -eq 0 ]]; then
  mkdir -p "${CFG_DIR}"
  if [[ ! -f "${CFG_DIR}/config.json" ]]; then
    "${PY_BIN}" - "$CFG_DIR/config.json" "$UI_LANG" <<'PY'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
p.write_text(json.dumps({"ui_lang": sys.argv[2]}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY
  fi
fi

# Remind if ~/.local/bin isn't in PATH
if [[ ":${PATH}:" != *":${BIN_DIR}:"* ]]; then
  echo "Note: add ${BIN_DIR} to your PATH (e.g. export PATH=\"\$HOME/.local/bin:\$PATH\")"
fi

if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "==> Dry-run complete."
  exit 0
fi

if [[ "$RUN_SETUP" -eq 1 && ! -f "${CFG_DIR}/config.json" && -t 0 ]]; then
  "${SHIM}" setup || true
fi

if [[ "$ENABLE_SVC" -eq 1 ]]; then
  echo "==> Enabling background service"
  "${SHIM}" enable || true
fi

echo "==> Ncodex v${VERSION} installed!"
echo "    Run 'ncodex gui' to open the panel, or 'ncodex enable' to start in background."
