# Code Signing Policy

This document describes the code signing policy for **Ncodex** ([`GhosTnever-lkm/ncodex`](https://github.com/GhosTnever-lkm/ncodex)), prepared for free open-source code signing through the **SignPath Foundation**.

## 1. Free Code Signing Statement

Once approved, free code signing for Windows release binaries will be provided by **SignPath.io**, with a certificate issued by the **SignPath Foundation**.

## 2. Project Eligibility & Principles

- **Open-source license**: Released exclusively under the OSI-approved [MIT License](../LICENSE) with no proprietary or dual-licensed components.
- **No malware or unwanted software**: Ncodex contains zero adware, trackers, or telemetry. Source code and build scripts are completely public.
- **Clear documentation**: Architecture, capabilities, `/mcp` authentication, ACL boundaries, and command safety policies are documented in [README.md](../README.md) and [SECURITY.md](../SECURITY.md).

## 3. Roles & Team

- **Author / Approver / Maintainer**: [`@GhosTnever-lkm`](https://github.com/GhosTnever-lkm)
- **Reviewers**: Community contributors via public Pull Requests (every PR must pass cross-platform unit tests and Clean-VM E2E CI before merge).

## 4. Trusted Build System & Signed Artifacts

To prevent unauthorized signing or tampering:
- All Windows release binaries are built strictly from tagged commits (`v*`) on GitHub-hosted runners via [`.github/workflows/release.yml`](../.github/workflows/release.yml).
- Unsigned artifacts are uploaded via `actions/upload-artifact@v4` inside the `build-windows` job and passed by `artifact-id` directly to `signpath/github-action-submit-signing-request`.
- Manual developer uploads for release signing are prohibited.
- Scope of signed binaries:
  - `Ncodex-Setup-*-x64.exe` (Inno Setup single-file installer)
  - Embedded release binaries compiled from this repository: `ncodex-app.exe` and `ncodex-overlay.exe`

## 5. Privacy Policy

Ncodex does **not** collect, transmit, or sell any personal data or telemetry. All connections happen strictly between endpoints explicitly configured by the user (local panel on `127.0.0.1`, user-selected tunnel, and user-selected AI MCP client).

## 6. Security Reporting & Key Incidents

Please report any vulnerability or signing-pipeline concern privately via GitHub Security Advisories (**Security → Report a vulnerability**), as detailed in [SECURITY.md](../SECURITY.md).
