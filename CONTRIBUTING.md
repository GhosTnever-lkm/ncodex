# Contributing to Ncodex

Thank you for helping improve Ncodex!

## Development Setup

1. Clone the repository and make sure **Python 3.10+** and **Node.js 20+** (for JS checks) are installed.
2. On Windows, building the native desktop shell and Skydive Overlay requires **Rust** (`x86_64-pc-windows-msvc` toolchain).
3. Never commit `data/`, `plugins/`, `ui_key`, tokens, or local backup directories (they are listed in `.gitignore`).

## Running Checks

```bash
python -m unittest tests/test_i18n.py tests/test_cross_platform.py tests/test_ncodex_upgrades.py -v
node --check app/ui/i18n.js app/ui/core.js app/ui/settings.js app/ui/swarm.js app/ui/web3d.js
bash -n install.sh uninstall.sh
```

On Windows, you can also run `python -m unittest tests/test_overlay.py -v` (avoid moving the physical mouse while the dual-cursor check runs).

## Improving Translations

All 12 locales live in `app/ui/locales/*.json` (`en.json` is the canonical key source). If you improve phrasing for your language:
- Keep every `{placeholder}` variable intact.
- Save files as **UTF-8 without BOM**.
- Run `python -m unittest tests/test_i18n.py -v` to verify 100% key and placeholder parity.

## Submitting Pull Requests

- Keep PRs focused and small.
- Describe what changed, why, and how you tested it.
- Do not include real tokens, personal paths, or unredacted screenshots.
