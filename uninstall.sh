#!/usr/bin/env bash
# Ncodex v2.0.0 uninstaller for Linux & macOS.
# Usage: ./uninstall.sh [--purge] [--yes]
set -euo pipefail

PURGE=0
AUTO_YES=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --purge) PURGE=1 ;;
    --yes|-y) AUTO_YES=1 ;;
    --help|-h)
      echo "Usage: ./uninstall.sh [--purge] [--yes]"
      echo "  --purge   Also remove configuration, logs, and history"
      exit 0
      ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

if [[ "$AUTO_YES" -eq 0 && -t 0 ]]; then
  msg="Uninstall Ncodex"
  [[ "$PURGE" -eq 1 ]] && msg+=" (INCLUDING all config and history)"
  read -r -p "${msg}? [y/N] " ans || ans="n"
  [[ "$ans" =~ ^[Yy] ]] || { echo "Cancelled."; exit 1; }
fi

OS="$(uname -s)"
if [[ "$OS" == "Darwin" ]]; then
  PLIST="${HOME}/Library/LaunchAgents/io.ncodex.agent.plist"
  if command -v launchctl >/dev/null 2>&1; then
    launchctl bootout "gui/$(id -u)/io.ncodex.agent" >/dev/null 2>&1 || true
  fi
  rm -f "${PLIST}" "${HOME}/.local/bin/ncodex"
  rm -rf "${HOME}/Library/Application Support/ncodex/app"
  if [[ "$PURGE" -eq 1 ]]; then
    rm -rf "${HOME}/Library/Application Support/ncodex" "${HOME}/Library/Logs/ncodex"
  fi
elif [[ "$OS" == "Linux" ]]; then
  if command -v systemctl >/dev/null 2>&1; then
    systemctl --user disable --now ncodex.service >/dev/null 2>&1 || true
    rm -f "${XDG_CONFIG_HOME:-${HOME}/.config}/systemd/user/ncodex.service"
    systemctl --user daemon-reload >/dev/null 2>&1 || true
  fi
  rm -f "${HOME}/.local/bin/ncodex" \
        "${HOME}/.local/share/applications/ncodex.desktop" \
        "${HOME}/.local/share/icons/hicolor/scalable/apps/ncodex.svg"
  rm -rf "${HOME}/.local/share/ncodex"
  if [[ "$PURGE" -eq 1 ]]; then
    rm -rf "${XDG_CONFIG_HOME:-${HOME}/.config}/ncodex" \
           "${XDG_STATE_HOME:-${HOME}/.local/state}/ncodex"
  fi
else
  echo "On Windows, use Apps & Features -> Ncodex -> Uninstall." >&2
  exit 1
fi

echo "==> Ncodex removed."
