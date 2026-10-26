# DigiBytes AI Copilot

Phases 1 and 2 provide deterministic offline tools, strict request contracts,
application-owned permissions, configured model conversations, and non-executable
price previews. HTTP uses the Python standard library; cloud key storage uses the
desktop's existing `keyring` dependency.

## What works now

`digibytes.ai.Copilot` accepts structured `ToolCall` requests and returns immutable
`ToolResult` envelopes with integer minor units, explicit currencies, periods,
calculation explanations, source tables, and UTC observation times. Natural-language
conversations are available through `digibytes.ai.chat`, using configured Ollama
or cloud adapters. Desktop chat is also available on the **AI** page.
Desktop price changes have a separate user-confirmed execution handler. Optional
supplier tools read catalogue data and prepare purchase previews; report
publication and Android AI integration remain later phases. Importing the
package starts no services, downloads no models, and contacts no endpoint.

| Tool | Inputs | Result |
| --- | --- | --- |
| `get_business_summary` | Currency; optional start/end dates | Recorded revenue, costs, expenses, fees, profit, spending and units |
| `get_inventory_status` | Currency; bounded lookback, coverage, margin threshold and result limit | Low stock, observed sales, weak margins and reorder suggestions |
| `get_product_performance` | Currency; optional period/product filter and limit | Revenue and contributions after historical cost and sale fees |
| `get_account_balances` | Currency; separate host permission | Active manually tracked balances; no platform connection |
| `get_exchange_rate` | No arguments | Cached USDT/DZD reference, source and freshness; no fetching |
| `prepare_price_change` | Product ID, currency, proposed integer price | Session-owned draft requiring host draft permission; never executes |
| `search_supplier_catalog` | Optional name query and pagination cursor | One live QuickDigi page; read-only, separately permissioned |
| `prepare_supplier_purchase` | Supplier product ID, quantity, optional margin in cents | Fresh quote and immutable purchase preview; omitted margin uses the saved per-product value or cost-based suggestion; no order |

Call `Copilot.tool_schemas()` for the current input contracts. Unknown tools,
extra arguments, unsupported types, non-integer amounts, and invalid ranges are
rejected. Disabled balance/draft tools are omitted from the advertised catalogue.
Calling them directly still enforces permissions.

## Try the offline tools

Use an existing DigiBytes ledger. Commands below do not create or migrate it.
Replace `/path/to/store.sqlite3` with its local path; desktop Settings shows the
ledger location. Run from the repository root:

```sh
python3 -m digibytes.ai --database /path/to/store.sqlite3 --list-tools

python3 -m digibytes.ai --database /path/to/store.sqlite3 \
  --tool get_business_summary \
  --arguments '{"currency":"USD","start_date":"2026-10-01","end_date":"2026-11-01"}'

python3 -m digibytes.ai --database /path/to/store.sqlite3 \
  --tool get_inventory_status \
  --arguments '{"currency":"USD","lookback_days":30,"coverage_days":7,"low_stock_only":true}'

python3 -m digibytes.ai --database /path/to/store.sqlite3 --allow-drafts \
  --tool prepare_price_change \
  --arguments '{"currency":"USD","product_id":42,"proposed_price_minor":1500}'
```

`1500` means USD 15.00 or DZD 15.00, depending on the explicitly selected product
currency. The CLI returns JSON for inspection; it has no apply/approve command.
Each CLI invocation is a separate session, so its draft is discarded on exit.
Use `--allow-balances` only when account analysis is intended.

An application can retain a Copilot instance to inspect draft lifecycle state:

```python
from digibytes.ai import Copilot, Policy, ToolCall

copilot = Copilot(ledger_path, policy=Policy(allow_drafts=True))
result = copilot.call(ToolCall("preview-1", "prepare_price_change", {
    "product_id": 42,
    "currency": "USD",
    "proposed_price_minor": 1500,
}))
preview = result.data
checked = copilot.proposals.validate(preview["proposal_id"])
copilot.proposals.reject(checked.proposal_id)
```

The proposal book has no approval or execution tool. Validation is a preview
freshness check, not authorization. Desktop decisions use a separate trusted
handler in `ai_price_actions.py`; model conversations cannot call it.

## Calculations and evidence

- Business summary and the existing store share `store.transaction_metrics`.
  Recorded profit equals revenue minus historical sold inventory cost, expenses,
  and all recorded fees. Transfer principal and balance corrections are excluded;
  inventory purchases affect spending and are not expensed twice in profit.
- USD and DZD are analyzed separately. No automatic FX conversion is applied to
  financial answers. Account balances, expected supplier margins, and recorded
  profit are distinct concepts.
- Summary/performance periods use inclusive start and exclusive end dates in UTC,
  with a maximum span of 366 days. Omitted periods mean the current UTC calendar
  month through today so far. Stored timezone offsets are normalized for filtering.
- Product contribution subtracts historical costs and sale fees only; unallocated
  expenses and transfer fees are not attributed to individual products.
- Demand estimates use completed UTC days. Reorder units are
  `max(0, ceil(observed_units * coverage_days / lookback_days) - stock)`, capped at
  1,000,000 with an explicit cap flag. Zero observed sales produces zero inferred
  demand. Product age, lost sales, stockouts, lead time and seasonality are unknown.
- Inventory gross margin uses `(price - cost) / price`, expressed in basis points;
  it is undefined at zero price. The default weak-margin threshold is 1,500 basis
  points (15%), adjustable in the tool input. This is analysis, not an automatic
  implementation of supplier resale pricing rules.
- Cached rates identify their USDT tracking-proxy nature and mark stale or future
  timestamps. Missing rates remain unavailable rather than being invented.

## Boundaries and privacy

The ledger is opened in SQLite `mode=ro` with query-only mode, an authorizer that
denies writes/attachments/private columns, and fixed parameterized queries. The
ledger tools never construct the write-capable `Store`, read the credential vault,
open supplier journals, or load OAuth files. The optional supplier adapter reads
only the saved QuickDigi key internally, never returning it to a model. No tool accepts SQL, Python code,
file paths, arbitrary URLs, or executable handlers. The ledger path is trusted
application configuration, not a model argument.

Product labels/categories are omitted by default; hosts may explicitly opt in
using `Policy(allow_labels=True)`. Notes, descriptions, purchase guides, account
names and unrelated settings are excluded from tool results. Balance analysis
requires separate permission. Model context uses an additional explicit field
projection: cloud models never receive local inventory labels/categories, and private
draft IDs/fingerprints are excluded. Known credential patterns, emails and wallet
addresses are redacted; the configured cloud key is also removed by exact value.
Pattern redaction cannot identify every secret a user might paste. Review what
you ask before granting cloud sharing.

Queries share a two-second SQLite budget and bounded row counts: up to 10,000
products and 50,000 transactions for an analysis window. Returned JSON is capped
at 64 KiB. Larger datasets fail explicitly rather than silently using partial
totals; inventory/performance result-list truncation is separately labeled.
Sessions allow 100 calls, one at a time, and retain at most 100 draft records.

Drafts are frozen, session-owned records with canonical fingerprints, current
price/cost, and a ten-minute expiry. Changing relevant product state makes a
validated preview stale; rejected/expired/stale drafts never become executable.
There is no persistence of drafts across restart in this phase.

The bounded in-memory audit records time, known tool name, outcome and safe error
code, excluding arguments, results and prompts. It is diagnostic metadata, not a
durable or tamper-evident action audit. Desktop price decisions additionally have
a durable audit described below; other write actions remain unavailable.

## Model conversations

### Desktop panel

Run `python3 -m digibytes` and open **AI** from the sidebar, or click the global
**Ask AI** button to open a floating window without leaving the current page. The
button passes that section as navigation context. The default is
**Ollama cloud**, model **`gemma4:31b-cloud`**, through the loopback endpoint.
The desktop is preauthorized to use all available analytical and preview tools,
including balances, supplier reads, and minimized cloud sharing of these categories.
There are no permission checkboxes or selectors. **Provider settings** starts
collapsed and lets you change the provider, model or endpoint. HTTPS uses the
endpoint-scoped OS credential-store key configured through the CLI below.
No model download, request, supplier lookup or credential read occurs just from
opening the page.

Requests run in a worker using a separate read-only ledger connection. Ollama
responses stream into the conversation as they arrive; other adapters use a
typewriter reveal after generation. Any interim text before tool results is
cleared when the model switches to a tool call. The
interface shows local/cloud status and separates Markdown explanations from
verified results with exact UTC periods, sources and observation times. HTML,
resource loading and link navigation are disabled; user text stays plain text.
General answers without evidence are visibly labeled as unverified guidance.
Business shortcuts automatically require fresh tool evidence for that turn.
Provider/configuration changes and **New conversation** clear history without
reintroducing permission prompts. Configuration and history remain memory-only.

Account questions read the current **Accounts** records, not live financial APIs.
Ask USD and DZD separately. Names resolve only in the local evidence view; model
context contains account IDs, currencies and amounts. Credentials, private delivery
units, descriptions and unrelated settings remain excluded regardless of the
preauthorized desktop policy. Python engine and CLI policy defaults remain
restrictive; the desktop explicitly constructs its own enabled policy and consent.
SQL restore is blocked during an AI request and resets history after replacement.
Closing detaches the UI from outstanding requests; already-sent requests cannot
be recalled.

### Reviewed price changes

Price previews and their minimized cloud context are enabled in the desktop. Use
the **Suggest USD prices with at least $4 gross margin** shortcut. The model
reads inventory and calls `prepare_price_change`; generating a proposal changes
no business records. The cloud projection omits proposal IDs and fingerprints.

The **Price proposals** tab shows the local product name, recorded cost, current
and proposed prices, current and proposed gross margins, the calculation, and a
ten-minute expiry. Margins exclude fees and use the recorded cost, not a live
supplier quote. Review each proposed price against your requested target.
**Approve price change** opens a confirmation for that exact proposal, defaulting
to Cancel. **Reject proposal** records a rejection without changing the price.

The trusted handler verifies session ownership, ledger path, operation fingerprint,
expiry and the latest product name/currency/cost/price. It acquires a SQLite write
transaction and rechecks the product state before updating only its price.
A unique `ai_price_audit:<proposal_id>` settings entry commits with the change;
duplicate decisions cannot apply twice. Failure to save either the audit or price
rolls back both. Stale, expired and rejected proposals cannot execute.

**Price decision audit** shows the latest 100 stored decisions, including amounts,
time, outcome and operation fingerprint. These application-owned settings are
included in SQL backups; they contain no prompts, credentials or model commentary.
This is a local audit, not a tamper-proof log. Pending proposals remain memory-only
and disappear when configuration changes, the conversation resets, or the app closes.
Provider settings collapse during requests to leave room for results; reopen
**Provider settings** to change them.

### Supplier margin proposals

When asked to adjust a resale margin, Copilot can search QuickDigi and prepare
`prepare_supplier_margin_change` for a specific offer. The proposal shows the
saved and requested USD margin. It expires after ten minutes and is rejected if
the saved margin changed meanwhile. **Approve margin change** asks for a final
confirmation and records the decision in the supplier journal; only then does it
update the margin for future orders. Existing orders and recorded profit are not
changed. The supplier journal export includes these decisions.

### QuickDigi catalogue and purchase previews

Connect QuickDigi through **Inventory → Browse supplier catalogue** first.
The desktop enables supplier lookup and minimized cloud sharing automatically;
there is no separate permission control.

USDT deposit choices are read from QuickDigi's `/payment-methods` response.
Only enabled methods are offered, and the selected method is checked again before
the deposit request is submitted. New methods can appear without a DigiBytes
release; payable instructions are displayed only when the returned status,
expiry, exact amount and payment details pass validation.

The catalogue recommends the greater of $4 or a price-tiered markup, rounded up
to cents: 40% below $5, 30% from $5 to under $20, 25% from $20 to under $50,
20% from $50 to under $100, and 15% at $100 or more. The percentage steps down for more expensive
products to keep resale prices competitive, while
the absolute dollar margin can still increase. A saved per-product margin
overrides the recommendation, but existing saved margins below $4 are raised to
the minimum when the supplier journal opens. The resulting resale price is shown without
sending an AI request; Copilot uses the same rule in supplier previews.

Use **Browse QuickDigi offers with Copilot**, then ask for a preview specifying
the supplier product and quantity. Search reads one page of at most 20 offers;
the optional name query filters that page only. `next_after` indicates more pages.
Empty results on a page do not establish global absence. Model context includes
at most five offers per result with explicit truncation metadata; verified results
keep the complete returned page. Public supplier names/IDs, prices and availability
may be shared under this permission; descriptions, purchase instructions, delivery
credentials, private preview identities and quote fingerprints are excluded.

Previews refresh the product quote, validate availability and the existing purchase
limits (quantity at most 100, supplier total below 15 USDT). When no margin is
provided, the preview uses the saved per-product margin or the same price-tiered
markup (minimum USD 4 per unit). The ten-minute immutable preview shows quantity,
total USDT cost, per-unit USD retail estimate, and expected gross margin. The
USDT/USD relation is a 1:1 tracking estimate; no stock is reserved and no order,
deposit, transfer, or payment verification occurs.

**Supplier previews → Review in supplier workspace** refreshes the offer again.
Changed or expired quotes are rejected. A valid quote opens the established
purchase form with quantity and margin prefilled and payment/reference empty.
The user must supply the reference and authorize the debit by confirming the
final purchase dialog in that workflow, which rechecks the quote and uses its durable
request identity. The model has no route to purchasing endpoints.

Supplier tools use only fixed GET endpoints, make no automatic retries, and allow
at most 12 reads and 50 previews per conversation. Requests run in the desktop
worker; a pending supplier HTTP read can take its transport timeout (20 seconds)
before a conversation deadline is observed. These tools require an injected
supplier adapter and are currently exposed in the desktop panel, not the chat CLI.

### Delivered-order reconciliation

From **Inventory → Browse supplier catalogue → Orders & deposits**, select an
order and choose **Reconcile delivered order**. The application refreshes the
order and validates the complete delivery count; private delivery units never
enter the AI context or reconciliation audit. Pending, refunded, failed or
incomplete orders cannot be recorded.

Select the matching USD inventory product. **Record a new stock purchase** adds
the delivered quantity, updates weighted-average inventory cost, debits the
selected active USD account and records a stock purchase at the confirmed cost.
The preview shows before/after stock and balance, uses the explicit 1:1 USDT/USD
tracking estimate, and dates the entry at recording time (UTC). Reconcile the
payment source carefully to avoid recording previously tracked spending again.

**Link an existing stock purchase** requires an exact match of product, quantity,
amount and historical cost in USD, with no recorded fee. Linking preserves the
original date and changes neither stock nor balances. Expenses, transfers and
sales cannot be used as substitutes for a matching stock purchase.

Both modes require an explicit confirmation and fresh delivery verification
before commit. Inventory/account/transaction changes invalidate the reviewed
plan. Reconciliation markers for the supplier order and ledger transaction commit
atomically with the accounting changes; they survive SQL export/restore and stop
duplicate receipts or linking one purchase to multiple orders. **Ledger status**
shows recorded orders in the supplier workspace. No supplier payment is sent and
expected margins are never recorded as received profit. These are user-operated
desktop controls, not AI execution tools.
Importing a SQL backup is blocked during an AI request and resets the conversation
after replacement. Closing the app detaches the UI from any outstanding request;
an already-sent HTTP request cannot be recalled.

`provider.py` defines immutable messages, normalized responses, a `ModelProvider`
protocol, capability metadata, and a routing helper. `providers/` implements:

- **Ollama:** native `/api/chat`, non-streaming, with thinking disabled and bounded
  output. Only literal loopback HTTP endpoints are accepted; `localhost` is
  normalized to loopback. Environment proxies are bypassed for daemon requests.
  Inference locality is separate from the connection: cloud model tags are
  classified as cloud immediately; other names are inspected through `/api/show`
  for remote-model metadata. Unknown locality fails closed. Local aliases are
  inspected again before generation; a change to cloud closes the conversation
  before its business prompt is sent.
- **Cloud:** an explicitly configured HTTPS Chat Completions-compatible endpoint
  and model. The adapter uses bearer authentication, requests `store=false`, and
  sets a completion-token budget. This is not a universal adapter for every AI
  API; the endpoint must support the documented request shape. Provider retention,
  availability, quotas, and billing remain subject to that service's policies.

Redirects and automatic HTTP retries are disabled. Raw upstream error bodies,
authorization headers and credentials are not returned. Every configured model
must first pass a small, non-business-data tool-calling probe. This checks protocol
compatibility, not financial accuracy or general model reliability.

Local-only mode cannot select cloud. Automatic mode prefers a configured local
provider that passes the probe. Selecting cloud requires both an enabled sharing
setting and explicit consent for this conversation, even before the cloud probe.
Automatic fallback to cloud can happen during initial setup only, with those
permissions. A selected provider stays pinned; failures never trigger a mid-turn
provider switch or retry. Changing policy, consent, or provider identity closes
the session before further context is sent. Already-sent requests cannot be recalled.

### Local CLI

Start your Ollama service separately and use `ollama list` to choose an installed
tool-capable model appropriate for your hardware. No particular model is bundled,
downloaded, or assumed to pass the capability probe.

```sh
python3 -m digibytes.ai.chat \
  --ollama-model YOUR_INSTALLED_MODEL \
  --question 'How much recorded profit did I make this month?'
```

This defaults to `local_only`. If Ollama is unavailable or fails its probe, the
command reports an error rather than silently sending the question to a cloud.
The current local adapter does not expose a LAN model server; a trusted remote
inference design for Android is a separate milestone.

Chat defaults to the standard DigiBytes `store.sqlite3` location. To use another
ledger, pass `--database` with its actual path from desktop Settings;
`/path/to/store.sqlite3` is a placeholder. The ledger and required schema are
checked before any model request, without creating a missing database.
`--local-model` remains an alias for `--ollama-model`.

### Ollama cloud models

Models such as `gemma4:31b-cloud` use remote inference even when accessed through
the local Ollama daemon. They require the same cloud consent and minimized
context as HTTPS cloud adapters:

```sh
python3 -m digibytes.ai.chat \
  --ollama-model gemma4:31b-cloud \
  --mode cloud_only --allow-cloud --consent-cloud \
  --question 'Summarize my USD sales this month.'
```

Ollama handles its own sign-in; no separate DigiBytes cloud API key is required
for this route. Status events report `[cloud]`. Choose downloaded local weights
to keep inference local. See [Ollama cloud documentation](https://docs.ollama.com/cloud).

### Cloud CLI and private key setup

Choose a trusted provider and replace the example endpoint and model below. Store
your own API key using the hidden terminal prompt, not an argument or JSON file:

```sh
python3 -m digibytes.ai.chat \
  --cloud-endpoint https://provider.example/v1/chat/completions --set-cloud-key

python3 -m digibytes.ai.chat --database /path/to/store.sqlite3 \
  --mode cloud_only --cloud-model YOUR_CONFIGURED_MODEL \
  --cloud-endpoint https://provider.example/v1/chat/completions \
  --allow-cloud --consent-cloud \
  --question 'Summarize my recorded USD sales this month.'
```

The key is stored in a separate, endpoint-scoped `DigiBytes.AI` OS credential-store
entry, isolated from supplier and Google credentials. Plaintext backends are
refused. `--delete-cloud-key` removes it without making a model request. A key
update does not enable cloud sharing or verify provider account access.

Use `--mode automatic` with both local and cloud configuration to prefer local.
Without cloud permissions, unavailable local inference produces an error.
Balances require `--allow-balances`; sharing them with cloud additionally requires
`--share-balances`. Draft previews require `--allow-drafts`, and cloud sharing of
their minimal pricing values additionally requires `--share-drafts`. All these
permissions apply to this invocation; there is no stored blanket cloud consent.

### Conversation results and limits

The desktop and conversation CLI accept general questions, greetings, writing
and planning requests, while the system prompt keeps business assistance as the
preferred context. A no-tool answer is clearly labeled **General answer · not
verified against your store** and returns `evidence_status=general_unverified`
with an empty `verified_results` list. No unrelated ledger query is required.
General model answers can be wrong and are never authoritative store figures.

Suggested business questions automatically require fresh evidence for that turn,
then reset to general chat for the next manually typed question. No evidence
selector is shown. CLI callers can pass `--require-evidence`; the Python
`Conversation.ask()` API defaults to strict evidence and accepts an explicit
`require_evidence=False` for general chat. Existing purchases and ledger writes
still require their final confirmation dialogs. Sync preferences use an action
button; saved supplier-account changes use a confirmation dialog, not a selector.

Status events on stderr explicitly identify local/cloud use and tool completion
without printing prompts, credentials or amounts. The JSON answer separates
`explanation` (model text, labeled `model_text_unverified=true`) from
`verified_results` (the trusted tool outputs, periods and source evidence).
The model's narrative can contain mistakes; use the verified results as the
authority for figures. In strict mode, a final answer without fresh successful
tool evidence is rejected. No model can approve or execute a draft through this interface.
In strict mode when the model omits tools, one corrective round asks for fresh read-only evidence
within the existing time and iteration budgets. The unverified narrative is
discarded. A second answer without evidence is rejected; transport failures are
never automatically retried and the provider never changes during recovery.
If attempted tool calls fail without producing evidence, the final error retains
the specific tool failure instead of replacing it with `ungrounded_answer`.

Conversations are memory-only, capped at eight questions. Each question allows
four model rounds and eight tool calls, with a 120-second conversation budget
after provider setup. Capability checks and individual requests have separate
timeouts. Responses are capped at 2 MB, request bodies at 96 KB, and history at
40 messages/64,000 content characters. The cloud request caps generated completion
tokens at 1,024; that is a resource limit, not a cost guarantee.

The model receives at most ten product rows or twenty account rows in a tool
result, with explicit truncation metadata; complete verified results remain
available to the application. Aggregate totals are not recalculated from a
truncated list. Errors and cancellations close the session; start another session
to retry. Real HTTP runs off the event loop. Injected test/host transports must be
non-blocking or asynchronous.

Protocol references: [Ollama chat](https://docs.ollama.com/api/chat),
[Ollama tool calling](https://docs.ollama.com/capabilities/tool-calling), and
[official OpenAI Chat Completions documentation](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create).

## Verification and next milestone

```sh
python3 -m unittest discover -s tests -p 'test_ai_*.py' -v
python3 -m unittest discover -s tests -v
```

Tests use temporary fictional ledgers and mocked model/HTTP responses. They cover accounting parity, historical
costs, timezone boundaries, inventory calculations, privacy, strict schemas,
read-only enforcement, unchanged ledger bytes, provider routing, immutable drafts,
expiry and stale-state checks, adapter payloads, endpoint restrictions, redaction,
credential-store isolation, consent before network calls, bounded conversations,
policy revocation, grounding, and rejection of write tools. Existing store/UI/mobile
tests remain in place. Live model quality, provider account access, and service
availability still need verification with your configured runtime and account.

Next: Android AI exposure and additional reporting capabilities
remain separate milestones. The existing Android staging allowlist does
not bundle this new AI package.
