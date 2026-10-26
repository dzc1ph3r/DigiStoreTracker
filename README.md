# DigiBytes Store Manager

A native Linux and Windows desktop app for digital product inventory, prices, sales, expenses,
and manually tracked Binance, Bybit, PayPal, RedotPay, and Algerian CCP balances. Works offline;
optionally publishes reports to Google Sheets.

## Run on Linux

Requires Python 3.11+ and PySide6 (Qt). Create a virtual environment and install the
pinned desktop dependencies:

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
python3 -m digibytes
```

On Debian/Ubuntu, `sudo apt install python3-venv libxcb-cursor0` supplies virtual
environment support and an X11 runtime library Qt may need. Tkinter is no longer
required. The launcher automatically uses `.venv/bin/python` when available.

Optional application menu launcher (run this from a permanent checkout location):

```bash
bash scripts/install-desktop.sh
```

Alternatively, `python3 -m pip install .` installs the `digibytes` command.

## Windows app

On Windows 10/11, install Python 3.13 (64-bit, including the `py` launcher).
From PowerShell in the repository root:

```powershell
./scripts/build-windows.ps1
```

The script creates its own environment, installs pinned dependencies, runs tests,
and builds `dist/DigiBytes.exe`. Copy that executable to a Windows computer;
Python is not needed to run it. The executable uses the existing Qt interface and
`icon.jpg`. The **Build Windows app** GitHub Actions workflow provides the same
artifact when manually run or when a `v*` tag is pushed. Windows builds must run
on Windows ([PyInstaller platform support](https://pyinstaller.org/en/stable/)).

Windows stores data in `%LOCALAPPDATA%\DigiBytes`; Linux keeps its existing
`~/.local/share/digibytes` location (or `$XDG_DATA_HOME/digibytes`). Use SQL
export/import to move your store between platforms. Builds include no personal
data or OAuth credentials. Google sync still needs the desktop OAuth registration
configured below on each installation; a public binary alone does not configure it.

## Android app

The `mobile/` Flutter app uses the same Python accounting engine locally, with a
phone layout, English/Arabic, USD/DZD, Google authorization, CSV import and SQL
backups. See [Android build and Google setup](mobile/README.md) for prerequisites,
APK commands, release signing and device migration. Android is the first mobile
target; iPhone support is not implemented.

## AI Copilot

The optional `digibytes.ai` package provides offline sales/inventory analysis,
strict read-only tool contracts, privacy controls, and expiring price-change
previews. It uses the same accounting calculations as the store, opens the ledger
read-only, and cannot execute proposals. The desktop has a separate trusted handler
for explicitly confirmed price changes with stale-state checks and atomic audit
records. The optional conversation CLI supports
configured Ollama and HTTPS cloud models with capability checks, minimized
context, and application-owned sharing policies. The desktop **AI** page provides English
and Arabic chat, suggested questions, background requests, and separate verified
results with UTC reporting boundaries. Android also has an AI screen using the
shared Python tools and native encrypted key storage.

Android can pair with the authenticated VPS Copilot API. It reads and applies
approved actions to the VPS ledger; this does not sync the phone ledger. See
[VPS Android AI setup](docs/VPS_ANDROID_AI.md) for HTTPS, Telegram pairing, and
device revocation.

The desktop defaults to **Ollama cloud** with **`gemma4:31b-cloud`** through
`http://127.0.0.1:11434`. Balance analysis, supplier lookup, price/purchase
previews, and minimized cloud sharing are enabled automatically, without
permission checkboxes or selectors. Provider settings start collapsed. API keys,
private deliveries, account names and unrelated ledger fields remain excluded
from model context. Balances reflect **Accounts** records, not live platform APIs.

Use the $4 gross-margin shortcut, review **Price proposals**, then approve or
reject each card. Approval still requires an exact confirmation. **Price decision
audit** records completed decisions. Supplier previews open the existing purchase
workflow, where a unique reference and final confirmation authorize the purchase.
The **Ask AI** button opens a floating window over the current page and passes
that section as context. It can prepare product-price and supplier-margin proposals; margin
changes apply only to future supplier orders after review and confirmation.
General questions work normally; business shortcuts automatically require fresh
tool evidence. The CLI retains
its explicit sharing flags and `--require-evidence` option. Ollama explanations
stream while they are generated; other adapters use a typewriter reveal. AI text
renders Markdown headings, lists and tables, with verified evidence separate.

Delivered orders can be matched to the local ledger from **Inventory → Browse
supplier catalogue → Orders & deposits → Reconcile delivered order**. Review a
new stock purchase against a USD account, or link an exact existing stock
purchase without changing stock/balances again. Confirmed entries include actual
supplier cost using the explicit 1:1 USDT/USD tracking estimate. Expected margins
remain separate from recorded profit. No supplier payment is sent by reconciliation.

```bash
python3 -m digibytes.ai --database /path/to/store.sqlite3 \
  --tool get_business_summary --arguments '{"currency":"USD"}'

python3 -m digibytes.ai.chat \
  --ollama-model YOUR_INSTALLED_MODEL --question 'Which products need restocking?'
```

See [AI Copilot](docs/AI_COPILOT.md) for cloud key setup, tools, privacy controls,
calculations, model limitations, examples, and the remaining milestones.

### Private Telegram control

The desktop Copilot can also be reached through a Telegram bot while the local
controller is running. Create a bot with [@BotFather](https://t.me/BotFather),
then start the controller from the repository root. Enter the token without
echoing it or adding it to shell history:

```bash
read -r -s -p 'Telegram bot token: ' DIGIBYTES_TELEGRAM_BOT_TOKEN
export DIGIBYTES_TELEGRAM_BOT_TOKEN
printf '\n'
python3 -m digibytes.telegram_control --allow-cloud
```

The controller uses DigiBytes' default database and Ollama model
(`gemma4:31b-cloud`). `--allow-cloud` explicitly permits business context to
be sent to Ollama Cloud. For offline use, start Ollama with downloaded weights,
pass a local model such as `--model qwen3:4b`, and omit the flag. Copy the
one-time pairing code printed in the terminal and send
`/pair CODE` to the bot in a private chat. Groups and unpaired chats are ignored.
Ask business questions normally. To apply a prepared ledger action, review the
draft and send `/approve DRAFT_ID`; `/reject DRAFT_ID` declines it. Approval
uses DigiBytes' existing stale-state, duplicate-decision, and audit checks.
Copilot replies render Markdown headings, emphasis, links, lists, and code blocks
in Telegram, with model text escaped before formatting.
Successful pairing shows a desktop notification. Attempts from a different
Telegram chat are blocked and alert the paired chat. Telegram exposes chat/user
identity rather than physical-device identity, so multiple devices using the
same Telegram account appear as one chat. Access is restricted to the paired
owner and users the owner adds with `/allow @username`; use `/users` and
`/revoke @username` to manage access. The user must first open the bot and send
`/start` so Telegram shares their username with the controller. Group chats are
ignored, and numeric Telegram user IDs remain accepted as a fallback. Approved
non-owner chats are reseller accounts and cannot use the owner Copilot.

The bot token stays in the environment and must never be committed. The
controller polls Telegram and must remain running; it can use the same local
database when the DigiBytes window is closed. `/disconnect` revokes the paired
chat for this local database. The optional reseller flow below can place
QuickDigi orders after a reseller spends prepaid credit.

### Telegram reseller catalogue and prepaid orders

The reseller bot uses the BEP20 receiving wallet already configured for the
desktop supplier workspace. To override it, set the public receiving address
in the environment. The saved Binance and Bybit IDs and BEP20 addresses appear
in Telegram by default. Override them with environment variables if they change.
The existing QuickDigi API key must already be connected in DigiBytes' OS
credential store.

```bash
# Optional: override the saved wallet address.
# export DIGIBYTES_RESELLER_RECEIVING_ADDRESS='0xYourBscAddress'
# Optional: override saved Bybit deposit destinations.
# export DIGIBYTES_BYBIT_ID='YOUR_BYBIT_UID'
# export DIGIBYTES_BYBIT_BEP20_ADDRESS='0xYourBybitBscAddress'
# Optional: use a trusted BSC mainnet HTTPS JSON-RPC provider.
# export DIGIBYTES_BSC_RPC_URL='https://your-bsc-rpc.example'
python3 -m digibytes.telegram_control --allow-cloud
```

Allow a reseller with `/allow @username`; they open the bot and send `/start`
once. Their private menu supports `/catalog`, `/depositmethods`, `/deposit 5`,
`/deposit bybit 5`, `/deposit binance_id 5`, `/deposit bybit_id 5`, `/balance`,
`/buy PRODUCT_ID [quantity]`, and `/orders`. `/deposit` creates a unique amount
of at least $5 USDT. The bot watches BSC transfer logs and credits only the
exact requested amount sent to the configured wallet using Binance-Peg BSC-USD
(contract `0x55d398326f99059ff775485246999027b3197955`), after 15 confirmations.
The seller does not need to send a transaction hash; `/confirmdeposit HASH` is
available as a manual status check. Other tokens and networks are not credited.
Binance/Bybit ID transfers use unique cent amounts and require an owner claim
and manual verification: the reseller sends `/claimdeposit REQUEST_ID`, the
owner reviews `/resellerdeposits`, and approves with
`/approve_reseller_deposit REQUEST_ID` only after confirming the transfer in the
exchange account. `/reject_reseller_deposit REQUEST_ID` declines an unverified
claim. Exchange IDs do not expose a public transaction feed the bot can verify.

The catalogue shows only current reseller prices: the live QuickDigi supplier
quote plus the product's saved margin, or DigiBytes' tiered recommendation
(never below $4). Purchases recheck the supplier quote, enforce QuickDigi's
existing order limits, debit the reseller wallet, and submit through the
durable idempotency journal. Delivery is sent privately when QuickDigi marks it
ready. QuickDigi's existing per-order supplier-cost limit (under 15 USDT) still
applies. The Telegram controller must remain running for deposit scanning and
automatic delivery notifications. Reseller balances are held in a separate
`reseller.sqlite3` ledger; they do not silently alter the app's tracked account
balances. Pending or ambiguous supplier outcomes remain held for owner review;
they are never retried as a new purchase.

The paired owner can switch views with **Reseller mode** and return with
**Admin mode**. Reseller menus provide product buttons with category icons,
product details and purchase guides, language selection, deposit options,
available reseller credit, product types, and a main-menu button. That available
credit is the bot's reseller wallet balance, not a live exchange balance.

The deposit wallet and provider endpoint are financial configuration. Protect
the machine running the controller, back up `reseller.sqlite3` with the other
local data, and never put bot/API credentials into chat messages or Git.

## QuickDigi supplier on Windows and Linux

Open **Inventory → QuickDigi supplier → Browse supplier catalogue**, then
**Connect QuickDigi**. In the private
@QuickDigiBot API panel, use **Copy API Key** and paste the complete secret into
the masked field. Copied `X-API-Key:` labels, matching quotes, and invisible text
direction marks are cleaned automatically. Public key IDs and incomplete keys
are rejected before sending a request.

The desktop app validates the key using read-only `GET /balance` before saving
it. A failed check preserves the previous saved credential. Available and reserved
balances are shown in USDT with eight decimals. **Check saved connection** reads
the saved key; **Disconnect QuickDigi** removes it from this device.

Credentials use Windows Credential Manager or a Linux Secret Service/KWallet
backend through `keyring`. On Linux, run an unlocked desktop keyring service
(for example GNOME Keyring with Secret Service enabled). Plaintext credential
backends are refused. API keys are never stored in the inventory database or
included in SQL/CSV exports; enter them again when moving devices.

HTTP 401 means the supplier rejected the credential: copy an active full secret
or regenerate it if lost/revoked. HTTP 403 requires checking API permissions and
account status. Errors include a sanitized request ID for supplier support.

### Catalogue, resale margins and buying

Use **Refresh supplier** to load the paginated catalogue and wallet. Search by
name or description. The product list and full description scroll independently;
drag the divider between them to resize the panes. The app automatically suggests
price-tiered markups, rounded up to cents, with a $4 minimum per unit: 40% below
$5, 30% from $5 to under $20, 25% from $20 to under $50, 20% from $50 to under
$100, and 15% at $100 or more. Higher-cost products get a lower percentage
to keep resale pricing competitive, while their dollar margin can still grow.
Saved product-specific margins take precedence, and are kept at or above $4.
A $2.50 supplier price suggests a $4.00 margin and a $6.50 resale price; a $30 price suggests $7.50 margin and
$37.50 resale. This is a 1:1
USDT/USD tracking estimate before fees, not a guaranteed exchange rate.
**Add to inventory** creates a USD product with zero owned stock; it never treats
the supplier's stock as yours or overwrites an existing inventory product.
Use **Import full catalogue to inventory** to add every product in the loaded
catalogue at once. It applies the same suggested or saved margins, copies supplier
descriptions and purchase guides, sets owned stock to zero, and skips same-name
USD products already in inventory. The single-product button remains available
when you only want the selected offer.

Choose **Review purchase**, enter quantity and a unique customer payment or stock
purchase reference, review the debit/resale totals, authorize the supplier debit,
and confirm. The app checks a fresh quote and purchasing readiness before sending
the supplier cost without your resale markup. A changed price or fingerprint
requires a fresh review. Current automatic purchases must total **strictly below
15 USDT**, within the returned quantity and stock limits. Acceptance is not delivery.

**Orders & deposits** shows saved operations. **Refresh operation** reads an
accepted operation; **Recover saved request** replays the exact original body
and idempotency key after an uncertain outcome. Original requests are durably
committed to a separate SQLite journal before sending. Pending, failed or review
states do not prove a refund or authorize a replacement purchase. Delivery uses
complete opaque units: copy or export a unit as exact UTF-8, then share it privately.
Delivery secrets are not saved to the journal. On desktop, reconcile a delivered
order to inventory, then choose **Record customer sale**. Select the USD account,
enter the payment reference and fee, review the net credit, and confirm that the
customer actually paid. DigiBytes credits that account, reduces stock, and records
revenue, cost of goods sold, and fees in one transaction. Each supplier order can
be recorded once. Choose the receiving account named for the platform that got
the payment (such as Binance, Bybit, PayPal, or RedotPay); the sale transaction is
linked to that account's ID. On Android, use **Record sale to account** on a delivered order;
it records the direct supplier fulfillment and credits the chosen account without
changing local stock. These manual flows do not send transfers.

### Automatic payment recording

The optional hosted payment backend currently supports RedotPay merchant checkout.
After a desktop supplier order is delivered and reconciled, choose **Create RedotPay
payment link**. The service creates a checkout for the exact saved sale total. A
valid signed RedotPay notification must match the merchant, order, currency, and
amount before DigiBytes credits the RedotPay account and records the sale once.
The sale fee is calculated from the provider's settled amount using the app's
1:1 USD/USDT tracking proxy. Configure the deployed API URL and client token in
**Settings → Automatic customer payments**; the token stays in the OS credential
store, while RedotPay merchant keys stay in backend deployment secrets.

The service is not live until you deploy `backend/`, provision Neon Postgres, and
configure your RedotPay Connect merchant keys and callback. Binance Pay, Bybit Pay,
and PayPal are not implemented in the payment backend yet. Android automatic
recording and CCP remain unsupported; keep using the manual account workflow for
those payment channels. See [backend setup](backend/README.md).

### USDT deposits and profits

In **Wallet & deposits**, choose **Deposit USDT** to read current provider methods
and limits. The selector includes every enabled method returned by QuickDigi,
including new methods as the provider enables them. The app rechecks availability
when submitting, and the server validates the selected method and amount. A deposit request creates instructions only;
send the **exact returned amount** to the returned receiver/network using your
wallet. The app hides expired or non-payable instructions. **Read active deposit**
also reads requests made through Telegram. Refresh status and wallet after
verification; creating instructions does not credit funds, and monitoring delays
are not a reason to send again. Unknown deposit requests must be recovered before
creating another. Deposits fund the supplier wallet, not your receiving account.

The supplied QuickDigi API documents **no withdrawal endpoint**. Your markup is
collected with customer payments in your Binance or BEP20 receiving account,
whose copyable details appear on this tab. Withdraw/transfer using that service's
own app. DigiBytes does not sign transfers, verify customer payments automatically,
or represent expected margins as received profits.

For device migration, export **both the main SQL data and the supplier journal**
using **Export supplier journal**. The separate `quickdigi.sqlite3` journal stays
intact across main SQL restores. Import merges validated identities without
submitting purchases or replacing current records. Only import a journal from
the same QuickDigi account, and reconnect with a key for that account; API key
rotation also requires confirming the same account. Never erase uncertain orders
to retry with a new identity. Journal backups exclude API keys and delivery units.

Rebuild Windows with the command above; Linux users should reinstall
`requirements.txt` before restarting. Tests use mocked API responses; live
supplier acceptance, payment monitoring and Windows credential dialogs require
verification on the target device. No paid requests are run by the test suite.

## Interface & Arabic support

The Obsidian-inspired Qt interface uses charcoal backgrounds, a darker sidebar,
violet accents, subdued borders, and matching dark forms, menus, and tables. It includes line icons, balance
cards, spending bars, account cards, stock alerts, and recent activity. Tables sort
by clicking their headings; prices sort numerically. Inventory search includes
product notes and purchase instructions. Select a row to preview those details,
double-click to edit, or use the edit/restock actions. Sales, expenses, and activity
have text and platform filters; activity also has a transaction-type filter.

Choose **العربية** or **English** in the top bar. Your language preference is saved.
Arabic uses native text shaping, right-to-left navigation, mirrored forms and table
columns, translated labels, and translated business validation messages. Arabic and
Persian digits and Arabic separators are accepted, such as `١٬٢٣٤٫٥٦`. Product names
and notes retain their original text when switching language. Brand names, currency
codes, and report column names remain stable in both languages. Qt's own Arabic
translations are loaded when installed; OS-native file dialogs follow the system's
available translations.

Demo previews: [English](docs/screenshots/overview-en.png) ·
[العربية](docs/screenshots/overview-ar.png) · [Accounts](docs/screenshots/accounts-en.png).
These screenshots use temporary sample balances and a demonstration rate, not a live quote.

Forms provide scrollable content, keyboard navigation, multiline product notes,
inline validation, and live sale/restock totals. Sync runs in the background with
progress feedback. Unavailable edit actions stay disabled until a product is selected.

| Shortcut | Action |
| --- | --- |
| `Ctrl+N` | Add a product |
| `Ctrl+F` | Focus the current search field |
| `Ctrl+R` | Sync to Google Sheets |
| `Ctrl+1` | Return to the overview |
| `Esc` | Cancel a form |

**بالعربية:** اختر **العربية** من الشريط العلوي لتفعيل الواجهة من اليمين إلى اليسار.
يمكنك إدخال أسماء المنتجات والملاحظات والأرقام العربية، وتبقى بياناتك محفوظة عند
تغيير اللغة. حسابات USD وDZD مستقلة، وتبقى المزامنة مع Google Sheets من التطبيق
إلى جدول البيانات.

## First use

1. In **Accounts → Edit balance**, enter the opening balance of each account.
2. Select **USD** or **DZD** in the top bar. Inventory, sales, expenses, and the
   dashboard filter by that currency; Accounts shows both.
3. Add digital products with a price, unit cost, and opening stock. Opening stock
   represents existing inventory and does not debit an account.
   In the **Product details** tab, use **Product information** for descriptions,
   requirements, or delivery notes, and **How to purchase** for supplier links or
   ordering instructions. Both fields support multiple lines and can be updated
   using **Edit selected**. Inventory search includes these fields, and both are
   included in Google Sheets and CSV inventory reports. Existing databases upgrade
   automatically with empty values for these optional fields.
Use **Remove selected** on desktop or **Remove product** on Android to delete an
unused product after confirmation. A product with transaction history cannot be
deleted because that would break accounting records; remaining stock is shown in
the confirmation before removal.
4. Use **Restock selected** for new purchases; this increases stock and debits the
   selected account. Unit cost uses a weighted average, rounded to two decimals.
5. Record sales to reduce stock and credit proceeds minus payment fees. Add operating
   expenses to debit the paying account.
6. Use **Transfer / exchange** for moving funds. For USD ↔ DZD, enter the actual
   destination amount received; no live exchange rate is assumed.

## Import products from CSV

Choose **Inventory → Import CSV**, select your file, review the preview and default
currency, then choose **Import products**. Nothing is written before confirmation.
Use this five-column format; column order does not matter:

```csv
product name,supplier's price,reseller price,product description,purchase guide
Game key,5.00,12.50,Global PC activation,Order from your supplier
```

An [example CSV](examples/products.csv) is included. Supplier price maps to unit
cost; reseller price maps to sale price. Product description and purchase guide map
to the existing multiline product-information and how-to-purchase fields.

Choose **Inventory → Export products** to save the current inventory as a UTF-8
CSV. The export includes all currencies, stock, categories, descriptions, and
purchase guides, and can be reviewed and imported on another DigiBytes device.

Save files as **UTF-8** (a BOM is accepted). Comma, semicolon, and tab delimiters are
recognized; quote descriptions containing delimiters or line breaks. Arabic text,
Arabic headers and digits, and semicolon CSVs with decimal-comma prices are supported.
Prices must be nonnegative with at most two decimals.

**Stock defaults to zero.** Optional `stock`, `category`, and `currency` columns are
accepted; a row's `currency` overrides the preview's default. Imported stock represents
inventory already owned and does not debit an account. Use Restock for new purchases.

Existing products and repeated names in the same currency are skipped, ignoring
letter case; the first new occurrence wins. Existing prices, stock, and notes remain
unchanged. Invalid rows block the whole import: fix the source file and choose
**Reload CSV**. Files are limited to 5 MB and 10,000 products. Confirmed imports commit
as one transaction, so a database failure rolls back the entire batch. Inventory CSV
exports can also be reimported using their existing column names.

USD and DZD have independent ledgers and product listings. Binance, Bybit, PayPal,
and RedotPay are USD-only wallets; CCP is the actual DZD account. If you create
the same product in both currencies, each listing has its own stock. Sales and stock
purchases require an account in the product's currency. Platform balances are manual
bookkeeping balances; the app does not call exchange or payment platform APIs.

## Parallel-market DZD estimates & CCP

**CCP** is a DZD-only account added automatically to existing databases. Enter its
opening balance from Accounts, then use it for DZD sales, expenses, purchases, or
transfers. Transfers from a USD account still require the actual DZD amount received.

Click a balance amount on an account card, or choose **Edit balance**, to correct it.
The current amount is prefilled, and selecting another account updates that value.
Saving records the difference as a balance adjustment with a reason; it does not
change sales revenue, expenses, or profit. Converted DZD equivalents update from
the edited USD balances and remain calculated estimates.

Overview and Accounts show a parallel-market reference rate and DZD estimates for
the USD balances on **Binance, Bybit, PayPal, and RedotPay**. Each wallet shows its
USD balance with a converted DZD estimate underneath, rather than a separate DZD
balance. The app fetches the `USDT` `buy`
quote from [Square Live DZ's public rates API](https://squarealgerie.com/api/rates),
using its documented dealer-buyback interpretation. This is a third-party reference
quote, not an executable exchange offer. USD is treated as a 1:1 USDT proxy for this
estimate. PayPal's actual cash-out rate can differ.

The rate refreshes in the background at startup and every five minutes; **Refresh
rate** requests another update. Each quote shows the source's update time and the
fetch time in UTC. Source quotes older than 30 minutes are explicitly marked stale.
Failed refreshes retain the last cached quote and show the error; missing rates
display “unavailable.” The app never substitutes an official bank FX rate.

**Estimated total in DZD** includes all four converted USD balances plus the actual
CCP balance. Native account balances, financial totals, and transaction history remain
in their original currencies; valuation never creates a conversion transaction.
Google Sheets and CSV account reports include the DZD estimates, rate, source URL,
source timestamp, and freshness status. Rate data is cached locally with the database.

Existing platform DZD accounts are archived automatically, retaining their IDs,
balances, and transaction history. They are removed from wallet cards, account
choices, and current balance totals. Settings lists these read-only legacy balances;
account exports identify them as `Archived`. Historical transactions remain visible.
No archived balance is silently converted to USD or moved into CCP.

Amounts are stored as integer cents/centimes, with two-decimal input validation.
Stock changes, balance changes, and transaction entries commit together in SQLite.
Negative balances and selling beyond available stock are rejected. Recorded sale
costs remain unchanged when product prices or costs are edited. All transaction
timestamps are UTC. This version records transactions at the current time and does
not provide refunds, transaction deletion, or realized exchange gain calculations.

**Net profit** = sales revenue − sold inventory cost − operating expenses − all fees.
**Total spent** = stock purchases + operating expenses + all fees. Opening balances
and transfers do not count as revenue or spending. Purchase costs enter profit only
as units sell. Each currency's totals are shown separately.

## Google Sheets setup

Public homepage, privacy policy, and terms are prepared in
[`website/digibytes-public`](website/digibytes-public/README.md). See
[publication status and Google Branding handoff](website/digibytes-public/PUBLISHING.md)
for the remaining hosting and domain-verification steps. These pages have not yet
been published; no Google Cloud branding changes have been made automatically.

1. In **Settings**, choose **Sign in with Google**. Your normal web browser opens
   Google's sign-in and consent page; select your account, grant access, and return
   to DigiBytes. The local callback completes authorization automatically.
2. Choose **Sync now**. The app creates a dedicated spreadsheet containing
   **Overview**, **Inventory**, **Accounts**, and **Transactions**, including both
   currencies. Choose **Open spreadsheet** to view it.

While waiting, you can use **Open sign-in page**, **Copy sign-in link**, or **Cancel
sign-in**. A browser-launch failure keeps the flow available through the copyable
link. Sign-in expires after three minutes if authorization is not completed. The
browser callback shows a dark completion page in the app's selected language; the
app confirms the connection after exchanging the authorization code successfully.

Account authentication is browser-only. There is no JSON file chooser or credential
import step. Google requires the **application** to be registered before it can
request account access. An unconfigured development checkout reports that app
registration is missing rather than asking the user for a file.

**App maintainer setup:** create a project in
[Google Cloud Console](https://console.cloud.google.com/), enable the Google Sheets
API, configure the OAuth consent/audience settings, and register an OAuth client of
type **Desktop app**. Add test users if the consent screen is in testing. Configure
the client ID and client secret once through the installation's launch environment:

```bash
export DIGIBYTES_GOOGLE_CLIENT_ID='your-desktop-client-id.apps.googleusercontent.com'
export DIGIBYTES_GOOGLE_CLIENT_SECRET='your-desktop-client-secret'
python3 -m digibytes
```

These configure the app's registered Desktop OAuth client, not the user's Google
account credentials. Configuration is cached in the app's private local data directory
on first launch; existing app configuration remains supported. The environment variables must be exported by the launching process;
the app does not automatically load `.env` files. Google requires a registered OAuth
client for this flow; no working credentials are bundled in this repository.

Sync is an **app-to-Sheets report mirror**. Edits in Sheets are overwritten on the
next publication and are not imported. Unrelated spreadsheet tabs are untouched.
The first successful connection creates a new report; the app does not attach to
arbitrary existing spreadsheets. You can create another report from Settings while
preserving the old spreadsheet. Optional automatic sync runs every minute while
the app is open. Manual sync also works independently of automatic sync.

OAuth uses the system browser, a loopback callback with PKCE, and the `drive.file`
scope, granting access to files created by the app. Tokens and app configuration
are stored locally with owner-only permissions. Disconnect removes the local token;
you can revoke the grant in your Google Account. Google testing-mode authorization
may require reconnecting after expiration. Network errors leave local data intact.

See Google's [desktop OAuth guide](https://developers.google.com/identity/protocols/oauth2/native-app)
and [Sheets API setup guide](https://developers.google.com/workspace/sheets/api/quickstart/python).
Real Google sign-in requires a configured OAuth client; credentials are not bundled.

## Data, backups, and exports

On Linux data lives in `${XDG_DATA_HOME:-~/.local/share}/digibytes/store.sqlite3`;
on Windows it lives in `%LOCALAPPDATA%\DigiBytes\store.sqlite3`.
Settings offers SQLite backups; Activity and Settings offer CSV exports for all
currencies. Exports use a new timestamped folder. Spreadsheet formula-like text is
escaped in CSV exports and written as literal strings to Google Sheets.

To restore, close the app, preserve the current database, then replace
`store.sqlite3` with your backup. OAuth credentials are separate from the database.
Use `python3 -m digibytes --database /path/to/copy.sqlite3` to inspect a backup
without replacing the main database. Data is private local storage, not encrypted;
use your operating system's disk encryption if needed.

### Move to another device with SQL

1. On the old device, choose **Settings → Local data & backups → Export all data (.sql)**.
2. Copy that `.sql` file to the new device and install DigiBytes there.
3. Choose **Settings → Import data (.sql)**, select the file, review the counts, and
   confirm **Replace and import**.

The SQL backup contains the complete store database: product names and descriptions,
purchase guides, prices, costs, stock, all active and archived balances, transactions,
notes, preferences, and cached rate information. Arabic and multiline text are
preserved. This is a SQLite SQL dump exported by DigiBytes, not a MySQL backup or a
CSV report. Files must use UTF-8 and imports are limited to 50 MB.

Import replaces the current store; it does not merge records. The app validates the
file before confirmation and checks it has not changed before restoring. Existing
data is backed up automatically to a timestamped `.sqlite3` file in the database's
`backups/` directory. The success message shows the recovery path. Invalid imports
leave the current store unchanged. To recover the previous state, close the app and
restore that `.sqlite3` backup using the replacement procedure above.

Google sign-in tokens and app OAuth configuration are separate from the store
database and are not exported. Restoring SQL clears the spreadsheet link and last
sync status, disables automatic sync, and requires browser sign-in again before
publishing reports. The old Google spreadsheet is not deleted. Keep the SQL file
private: it contains your business data in readable text.

## Development & checks

```bash
python3 -m unittest discover -s tests -v
python3 -m compileall -q digibytes
python3 scripts/smoke-ui.py  # Qt offscreen; no display server required
python3 -m pip wheel --no-deps --no-build-isolation --wheel-dir dist .
```

To capture both languages using temporary demo data:

```bash
DIGIBYTES_SCREENSHOT_DIR=/tmp/digibytes-previews python3 scripts/smoke-ui.py
```

The wheel command requires `setuptools>=68` in the active environment. Alternatively,
`python3 -m pip install build` followed by `python3 -m build` creates a source archive
and wheel in `dist/`.

`digibytes/store.py` holds business rules and SQLite persistence;
`digibytes/app.py` holds the Qt screens; `forms.py`, `theme.py`, and `icons.py` provide
shared controls and styling; `i18n.py` holds Arabic translations;
`product_csv.py` validates product CSV files and `import_dialog.py` provides their preview;
`sql_backup.py` handles portable SQL export, staged validation, and atomic restore;
`rates.py` fetches and validates timestamped reference quotes;
`digibytes/google_sync.py` implements
OAuth and Sheets publication. Tests cover transaction rollback, multi-currency
accounting, exact amounts, inventory costs, backup persistence, and mocked Google
requests. Real Qt widget tests exercise both languages, language persistence, RTL
layouts, Arabic text and numbers, table sorting, searches, background sync,
CCP transactions, rate validation, stale caches, exact DZD valuations, browser OAuth
callbacks, CSV validation, duplicate handling, atomic product imports, balance edits,
SQL migration, recovery backups, and rejection of unsafe SQL statements.
Network tests use mocks and do not contact Google. No coverage threshold,
Python formatter or linter is configured; use four-space Python indentation and
descriptive snake_case names. The mobile UI uses `dart format` and `flutter analyze`
with `flutter_lints`. `digibytes/mobile_bridge.py` exposes the shared accounting
engine to `mobile/lib/`; Android platform integration lives in `mobile/android/`.
Windows packaging lives in `packaging/windows/` and `scripts/build_windows.py`.


## Private GitHub repository

All three app targets share this repository. Pushes to `main`, `v*` tags, or manual
Actions runs build the Windows executable, Android development APK, and Linux
Python wheel/source package. The Linux package still requires Python and Qt;
the Android artifact uses a development signing key. Download successful builds
from the run's **Artifacts** section. OAuth registration remains separate.

To create or use a private repository from a network-enabled terminal:

```bash
gh auth login --web
bash scripts/push-private-github.sh
# Optional destination:
# bash scripts/push-private-github.sh OWNER/PRIVATE_REPOSITORY
```

The script defaults to your authenticated account's `DigiStoreTracker` repository.
It creates a private repository if missing, refuses an existing public repository,
and pushes without force. It prepares a clean committed checkout under
`dist/github/` because some workspaces expose read-only Git metadata. Existing
remote history is preserved: the script fetches and merges remote `main` before
pushing, including independently initialized source snapshots. If changes
conflict, it stops without pushing and leaves the merge available for review.
Resolve the listed files in the prepared checkout, stage them and commit the
merge, then rerun the script. It never force-pushes. To prepare the checkout and
a portable Git bundle without internet:

```bash
python3 scripts/prepare-github.py
```

Preparation includes application source, build files, tests, demo screenshots,
and public support pages. It excludes local databases, backups, credentials,
keystores, personal Google Console screenshots, generated files, and workspace
metadata. The helper scans for common credential formats before committing.
