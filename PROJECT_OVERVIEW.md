# Project Overview

Reviewed: 25 October 2026. This overview describes the current workspace source;
it does not establish what is deployed or available on GitHub. It contains no
credential values, account identifiers, or private receiving addresses.

## Purpose

DigiBytes Store Manager is an offline inventory and bookkeeping application for
digital products. It supports Linux and Windows through a shared desktop app,
and Android through a separate mobile interface. Both use the same Python
accounting engine. The declared version is `0.2.0`; Android declares `0.2.0+1`.

Optional online integrations publish reports to Google Sheets, fetch a USDT/DZD
reference rate, and purchase products through QuickDigi. The public website
provides product, privacy, and terms pages; it is separate from the application.
The source now includes an optional hosted payment backend, but it is not
configured or deployed from this workspace. There is no iOS app.
An optional Python AI Copilot foundation now exposes offline analytical tools and
non-executable price drafts. A conversation CLI integrates configured Ollama and
cloud Chat Completions providers. The desktop assistant opens as a floating window
from every page, carries the active section as context, progressively reveals responses,
and provides a separate verified-evidence view.
The desktop enables balance reading, supplier lookup and proposal previews without
permission selectors; the Python engine and CLI retain restrictive default policies.
Desktop price proposals support explicit approval/rejection, stale-state checks,
and atomic price/audit updates. Supplier tools can prepare reviewed resale-margin
changes and purchase previews that hand off to existing confirmation workflows.
The supplier catalogue automatically recommends a resale markup of at least $4 or
15% of supplier cost, with saved product-specific margins taking precedence.
AI text renders Markdown with resource loading and navigation disabled. Android AI
can now connect to the optional VPS Copilot API using Telegram-approved per-device
tokens. VPS AI queries and approved proposals use the VPS ledger; this feature does
not sync the phone's local ledger. Supplier purchases remain unavailable to AI.
General chat is allowed with explicit unverified labels, while business shortcuts
require fresh tool evidence. Delivered supplier orders support a separate reviewed
ledger reconciliation flow with persistent duplicate protection.

## Architecture

```mermaid
flowchart TD
    Desktop[Qt desktop interface] --> Core[Shared Python accounting engine]
    Mobile[Flutter Android interface] --> Native[Kotlin method channel]
    Native --> Embedded[Chaquopy embedded Python]
    Embedded --> Core
    Core --> Ledger[Local SQLite ledger]
    Core --> Sheets[Google Sheets report publisher]
    Desktop --> DesktopSupplier[Python supplier client and SQLite journal]
    Mobile --> MobileSupplier[Dart supplier client and Kotlin JSON journal]
    DesktopSupplier --> Supplier[QuickDigi API]
    MobileSupplier --> Supplier
    Desktop --> PaymentAPI[Optional FastAPI payment backend]
    PaymentAPI --> PaymentDB[Neon Postgres]
    PaymentAPI --> RedotPay[RedotPay Connect]
    RedotPay --> PaymentAPI
    Mobile -->|HTTPS + paired device token| Proxy[Caddy TLS reverse proxy]
    Proxy --> MobileAPI[Authenticated VPS AI API]
    MobileAPI --> VPSLedger[VPS SQLite ledger]
    MobileAPI --> Ollama[Ollama service on VPS]
```

Each installation has its own data files; the diagram represents code reuse,
not a shared ledger. The hosted payment database stores provider intents; the
desktop polls it and records verified sales in its own SQLite ledger.
The optional Android VPS connection explicitly targets the VPS ledger and Ollama
service. The Caddy reverse proxy provides public HTTPS; the Python API binds only
to loopback. Telegram owner approval activates short-lived pairing codes, and
random device bearer tokens are hashed server-side and encrypted with Android
Keystore on the phone. VPS pairing does not synchronize or merge local records.

- **Accounting:** `digibytes/store.py` owns products, accounts, transactions,
  settings, validation, and transactional updates. Monetary amounts use integer
  minor units; decimal parsing avoids binary floating-point accounting errors.
- **Desktop:** `digibytes/app.py` implements the Qt workspace. Background threads
  and queues handle network work without blocking the interface. Supplier screens
  and trading logic live in separate modules.
- **Android:** Flutter calls the `digibytes/native` method channel. Kotlin manages
  authorization, file pickers, credential storage, and a serial worker;
  `mobile_bridge.py` dispatches JSON accounting commands to embedded Python.
  Android supplier HTTP requests run in Dart rather than through that bridge.
- **Persistence:** The main ledger is `store.sqlite3`. Desktop supplier operations
  use a separate `quickdigi.sqlite3`; Android supplier orders use a separate JSON
  journal. These identities survive main-ledger SQL restores.
- **Google:** Desktop authorization uses a browser, PKCE, state validation, and a
  temporary loopback callback. Android uses Google Play services authorization.
  Both publish through the Python Sheets implementation using `drive.file` scope.
- **Copilot:** `digibytes/ai/` uses a separate read-only SQLite projection and shared
  deterministic accounting metrics. A fixed tool registry enforces typed inputs,
  privacy policy, resource limits, and session-only drafts. Provider interfaces
  and routing enforce explicit cloud consent. Optional adapters run bounded model
  conversations, with minimized context and verified results separate from generated text.
- **VPS Android Copilot:** `digibytes/mobile_api.py` exposes HTTPS-proxied pairing,
  device status/revocation, AI asks, and approved draft decisions. The Telegram
  owner approves `/pairapp` codes and manages devices with `/apps` and `/unpairapp`.
  AI conversation and pending drafts are in-memory on the VPS and reset on restart.

## Technology Stack and Dependencies

Versions below come from repository configuration, rather than a claim that they
are the newest available releases.

| Area | Technologies and configured dependencies |
| --- | --- |
| Desktop runtime | Python 3.11+; PySide6/Qt 6; Python standard-library SQLite, HTTP, CSV, and JSON |
| Pinned desktop install | PySide6, Addons, Essentials, and shiboken6 `6.12.0`; keyring `25.7.0` |
| Package metadata | `setuptools>=68`; runtime constraints allow PySide6 `>=6.8,<7` and keyring `>=25.7,<26` |
| Windows packaging | PyInstaller `6.22.3`, Pillow `13.0.0`, PowerShell; builds require Windows |
| Mobile interface | Flutter `3.38.2` in CI; Dart SDK constraint `^3.10.0`; Flutter localization support |
| Android runtime bridge | Kotlin `2.2.20`, Chaquopy `17.1.0`, embedded Python `3.13` |
| VPS Android API | Python standard library `ThreadingHTTPServer`, SQLite device registry, Caddy TLS reverse proxy |
| Android build | JDK 17, Gradle `8.14`, Android Gradle Plugin `8.11.1`; SDK/NDK selection inherited from Flutter |
| Android authorization | Google Play services auth `21.5.0` |
| Verification | Python `unittest`, real Qt widgets offscreen, Flutter tests, `flutter_lints ^6.0.0`, JUnit `4.13.2` |
| Public pages | Static HTML/CSS and Python build/validation scripts |

Android targets API 24+ and includes `arm64-v8a` and `x86_64` only. Its Dart runtime
dependencies are Flutter SDK packages; supplier HTTP uses `dart:io`.

## Directory Structure

```text
digibytes/                   Shared accounting engine and Qt desktop application
  ai/                        Offline Copilot tools, policy, provider contracts, and drafts
  ai_panel.py                Desktop chat, consent, verified evidence, and reviewed price cards
  ai_price_actions.py        Trusted price decisions and durable local audit
  supplier_reconciliation.py Verified delivery mapping, stock costs, and duplicate guards
  store.py                   Ledger, inventory, balances, and business rules
  google_sync.py             Desktop OAuth and Sheets report publication
  mobile_bridge.py           JSON accounting interface for Android
  mobile_api.py              Paired VPS Copilot API and device-token registry
  product_csv.py             CSV parsing and validation
  sql_backup.py              SQL backup validation, restore, and recovery
  rates.py                   Timestamped exchange-reference fetching and caching
  quickdigi.py               Desktop supplier HTTP/authentication and key storage
  supplier_*.py              Desktop supplier UI, journal, pricing, and translations
  forms.py, theme.py, ...     Shared desktop controls, presentation, and localization
mobile/
  lib/                       Flutter UI, forms, pricing, and supplier integration
  android/app/src/main/      Kotlin bridge, vault, privacy controls, and resources
    VpsCredentialStorage.kt  HTTPS endpoint and Keystore-encrypted VPS token
  android/app/src/test/      Native file-security tests
  test/                      Flutter protocol, pricing, and widget tests
tests/                       Python accounting, UI, integration, and tooling tests
scripts/                     Launchers, packaging, release audits, and Git helpers
packaging/windows/           Windows executable entry point and build dependencies
.github/workflows/           Linux, Windows, Android debug, and signed release CI
website/digibytes-public/    Static public disclosure and product pages
docs/screenshots/            Demonstration screenshots
docs/VPS_ANDROID_AI.md       VPS API, HTTPS proxy, service, and Telegram pairing setup
examples/                    Example product CSV
dist/, build/, mobile/build/ Generated packages, source snapshots, and build output
```

`scripts/stage-mobile-backend.py` regenerates an explicitly allowed set of Python
modules under Android's generated source directory. Edit the original modules
in `digibytes/`, not their staged copies. Workspace metadata directories are not
application source.

## Main Features

- **Products:** Inventory, categories, prices, supplier costs, stock/restocking,
  descriptions, purchase guides, and validated CSV imports.
- **Bookkeeping:** Sales, payment fees, expenses, balance corrections, transfers,
  activity history, and reports in USD and DZD.
- **Accounts:** Manually tracked Binance, Bybit, PayPal, and RedotPay USD balances;
  an Algerian CCP DZD balance. Online USDT/DZD quotes provide timestamped DZD
  estimates, with cached/stale-rate handling. This does not execute exchanges.
- **Interface:** Obsidian-inspired dark theme, icons, search, and English/Arabic
  layouts with RTL and Arabic/Persian numeric input support.
- **Backups:** SQL export/import with staged validation and recovery backups;
  CSV reporting and separate supplier-journal exports.
- **Sheets:** Optional publication of reports to the user's Google spreadsheet.
- **QuickDigi:** Catalogue search, supplier balances, resale-price calculation,
  confirmed purchases, durable request identities, recovery, status reads, and
  complete private delivery units. Current clients enforce supplier order totals
  strictly below 15 USDT and returned quantity/stock limits.
- **Desktop deposits:** Requests BEP20/BSC or Binance Pay deposit instructions,
  preserves the exact payable amount, and hides expired/non-payable instructions.
  Users perform the transfer with their own wallet.
- **Automatic payments (new, optional):** `backend/app.py` creates RedotPay
  merchant checkout intents and accepts signed, replay-limited payment callbacks.
  The desktop maps verified RedotPay payments to the RedotPay account and records
  delivered supplier sales idempotently. The backend is not deployed or configured;
  Binance Pay, Bybit Pay, PayPal, Android, and CCP automation remain unsupported.
- **Android release hardening:** Dart obfuscation, R8/resource shrinking, required
  Python bytecode compilation, artifact inspection, separate crash maps, backup
  exclusions, sensitive clipboard flags, and temporary-file cleanup. Physical
  Android screenshots are allowed. Supplier and VPS device tokens use AES-GCM
  with Android Keystore.

## Development and Delivery

| Task | Command from repository root |
| --- | --- |
| Install desktop dependencies | `python3 -m pip install -r requirements.txt` |
| Run desktop app | `python3 -m digibytes` |
| Run Python/Qt tests | `python3 -m unittest discover -s tests -v` |
| Build Linux distributions | `python3 -m build` after installing the build frontend |
| Build Windows executable | `./scripts/build-windows.ps1` on Windows |
| Stage Android backend | `python3 scripts/stage-mobile-backend.py` |
| Analyze/test Flutter | Run `flutter pub get`, `flutter analyze`, and `flutter test` in `mobile/` |
| Build hardened Android APK | `python3 scripts/build-android-release.py` after private signing setup |
| Build hardened Android AAB | Same command with `--format appbundle` |

Linux, Windows, and Android development builds have CI workflows. Signed Android
releases use a separate manual workflow restricted to private repositories.
Release signing and Python 3.13 configuration are documented in
[mobile/README.md](mobile/README.md); no signing material belongs in source control.
The Linux artifact is a Python package requiring a compatible runtime, rather
than a standalone native installer.

## Current Issues and Limitations

The Android-to-VPS Copilot requires a DNS name with HTTPS, the API service and
reverse proxy deployed, the VPS ledger path configured, and owner Telegram pairing.
The phone's ledger remains separate; there is no cross-device data synchronization.
Conversation history and pending proposals are in-memory, so a VPS restart discards
them. Live model quality and connectivity are not established by mocked adapter tests. See
[AI Copilot foundation](docs/AI_COPILOT.md) for the phased contract and limitations.

1. **Release verification remains incomplete.** The hardening changes have local
   analysis, widget, native compilation/file-test, resource, and artifact-check
   coverage. A complete signed hardened APK/AAB has not been built and exercised
   end to end in this workspace. Windows packaging and live supplier/Google flows
   also need target-device verification; mocked tests do not establish live access.
2. **Sheets is a one-way report mirror.** Spreadsheet edits are overwritten, not
   imported. There is no bidirectional synchronization or concurrent-device merge.
3. **Platform features differ.** Desktop supports supplier deposit instructions;
   Android currently does not. Desktop enforces a $4 minimum supplier margin per
   unit; Android defaults to $4 but accepts lower non-negative markup. Pricing and
   supplier behavior are implemented separately and can drift.
4. **Supplier backups are not cross-platform interchangeable.** Desktop exports
   `operations` and `pricing`; Android exports `orders`. No converter is present.
   Main-ledger SQL is shared, but a full migration also needs the appropriate
   supplier journal and fresh account authorization.
5. **Financial reconciliation requires review.** Delivered supplier orders can be
   recorded as stock purchases or linked to exact existing entries, with a user
   confirmation and duplicate protection. Purchases do not automatically
   post sales or credit tracked receiving accounts. Expected
   margins are not received profits. Customer payment verification and private
   buyer delivery remain the operator's responsibility. There is no public
   Telegram sales bot, automated chain monitoring, or crypto-transfer signer.
6. **Withdrawal support is unavailable in the supplied supplier contract.** The
   integration funds and spends the supplier wallet; no documented QuickDigi
   withdrawal endpoint is implemented. Receiving-account transfers happen outside
   DigiBytes.
7. **Local security has boundaries.** Python bytecode remains recoverable. The
   ledger and journals use app-private storage without separate database
   encryption. Desktop Google tokens/configuration are local JSON files with
   restrictive file permissions, rather than an encrypted credential vault.
   Desktop supplier credentials require a working OS keyring service.
8. **Repository maintenance needs attention.** `AGENTS.md` describes an empty
   workspace and is stale. The current root is not a functioning Git checkout;
   helpers prepare repositories under `dist/github/`, which can lag current
   files or produce unrelated-history merge conflicts. Python has no configured
   formatter/linter or coverage threshold. Dependency requirements are pinned in
   places, but the Python transitive dependency graph is not fully locked.

For detailed operating instructions, see [README.md](README.md) and
[mobile/README.md](mobile/README.md).
