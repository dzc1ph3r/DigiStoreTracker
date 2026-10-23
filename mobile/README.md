# DigiBytes for Android

Flutter provides the phone interface; Chaquopy runs the existing Python SQLite
accounting engine on the device. It does not require a server or a desktop PC.
Supports Android 7.0+ (API 24), 64-bit ARM phones and x86-64 emulators. Google sync
requires Google Play services. An iPhone backend and build target are not included.

Inventory, product notes, purchase guides, sales, expenses, restocking, transfers,
balance adjustments, CSV product import, CSV report export and SQL backups use the
same rules as the desktop app. English and Arabic layouts include RTL support.
USD/DZD estimates use the same online USDT reference quote. Balances are manual;
the app does not connect to financial accounts.

## Build and run

Install Flutter 3.38.2 (Dart 3.10), Python 3.13, JDK 17 and Android Studio's SDK,
command-line tools and emulator. Run `flutter doctor` and accept Android SDK
licenses with `flutter doctor --android-licenses`. Initial builds need internet
access to download Gradle, Android components and the embedded Python runtime.

From the repository root:

```sh
python3 scripts/stage-mobile-backend.py
cd mobile
flutter pub get
flutter analyze
flutter test
flutter run
# Installable development APK:
flutter build apk --debug --target-platform android-arm64,android-x64
```

On Windows use `py -3.13` instead of `python3`. Select a connected Android device or
emulator when running. The APK is `build/app/outputs/flutter-apk/app-debug.apk`.
Stage the backend again after modifying Python code. The stage script copies an
explicit list of modules and includes no desktop UI, user databases or credentials.
The **Build Android app** GitHub Actions workflow also produces this debug APK.
Its temporary runner signing key changes between runs; uninstalling a differently
signed build deletes local data, so export SQL before changing builds.

For distribution, create and retain a private Android release keystore. Set
`DIGIBYTES_KEYSTORE` (absolute path), `DIGIBYTES_KEYSTORE_PASSWORD`,
`DIGIBYTES_KEY_ALIAS` and `DIGIBYTES_KEY_PASSWORD` in your local build environment,
then run `flutter build appbundle --release --target-platform android-arm64,android-x64`.
Without those settings the release output is unsigned. Keep the same signing key
for future updates; do not commit it or its passwords.

## Fix “No Android SDK found” on Linux

Install [Android Studio](https://developer.android.com/studio), then open
**More Actions → SDK Manager**. Use `~/Android/Sdk` as the SDK location. Install
**Android SDK Platform 36** under SDK Platforms, and **Android SDK Command-line
Tools (latest)**, **Android SDK Build-Tools**, and **Android SDK Platform-Tools**
under SDK Tools. Apply the changes and wait for downloads to complete.

Point Flutter at that installation in your terminal:

```sh
export ANDROID_HOME="$HOME/Android/Sdk"
export PATH="$ANDROID_HOME/cmdline-tools/latest/bin:$ANDROID_HOME/platform-tools:$PATH"
flutter config --android-sdk "$ANDROID_HOME"
flutter doctor --android-licenses
flutter doctor -v
```

Use the actual SDK location shown in SDK Manager if different. Add the two export
lines to your shell startup file to preserve them for future terminals. An old
`/opt/android-sdk` containing only `tools/` and an empty `platforms/` directory
requires the SDK components above before it can build the app. See the official
[Flutter Android setup](https://docs.flutter.dev/platform-integration/android/setup)
and [Android environment variables](https://developer.android.com/tools/variables).

Then run the staging and APK build commands above from the repository root.

## Fix a Gradle failure showing “25.0.3”

Flutter may select Android Studio's bundled Java 25 even when `java -version`
in your terminal reports a different version. This project uses Gradle 8.14,
which supports running on Java up to 24. Use the documented JDK 17 for builds;
check Flutter's selected Java with `flutter doctor -v`.

On Garuda/Arch Linux, install JDK 17 and select it explicitly:

```sh
sudo pacman -S --needed jdk17-openjdk
export JAVA_HOME=/usr/lib/jvm/java-17-openjdk
export PATH="$JAVA_HOME/bin:$PATH"
flutter config --jdk-dir="$JAVA_HOME"
flutter doctor -v
# From mobile/:
cd android
./gradlew --stop
./gradlew --version
cd ..
flutter build apk --debug --target-platform android-arm64,android-x64
```

`./gradlew --version` should show Java 17 for the launcher and daemon JVM.
The Flutter JDK setting persists; the exports above affect the current terminal.
Use your installed JDK 17 location on other systems. See the
[Gradle Java compatibility table](https://docs.gradle.org/current/userguide/compatibility.html)
and [Flutter's Java selection guidance](https://docs.flutter.dev/release/breaking-changes/android-java-gradle-migration-guide).

## Google account authorization

Android uses Google's native account/consent UI and the Authorization API. It does
not use the desktop localhost callback, a JSON file, or a desktop client secret.

1. In the existing Google Cloud project, enable the Google Sheets and Drive APIs.
2. Build once, then run `./gradlew signingReport` inside `mobile/android`
   (`gradlew.bat signingReport` on Windows). Copy the SHA-1 for the build you will install.
3. Create an OAuth client of type **Android** with package
   `com.digibytes.digibytes_mobile` and that SHA-1 fingerprint. Register the release
   certificate separately; Play distribution uses the Play app-signing certificate.
4. Configure the consent screen for the `drive.file` scope. Testing mode still
   requires approved test users. Public access requires the project's production
   publishing and any verification Google requests.
5. Open Settings → Sign in with Google on the phone, authorize, then Sync now.

No client ID or `google-services.json` is embedded for this native authorization
flow. The Android OAuth registration must match the installed signing certificate.
Google Play services owns token caching; access tokens only pass through memory.
See [Google AuthorizationRequest](https://developers.google.com/android/reference/com/google/android/gms/auth/api/identity/AuthorizationRequest.Builder)
and [Chaquopy setup](https://chaquo.com/chaquopy/doc/current/android.html).

## Transfer data between devices

On the old device choose **Export all data (.sql)**. Copy the file to the new
device, choose **Import data (.sql)**, review the counts and confirm replacement.
A recovery SQLite file is created in app-private storage before replacement; it can
be retrieved through Android Studio's Device Explorer in a debug build. Imports
require signing in again and create a new Sheets report.

Each installation holds one local store. Switching Google accounts publishes that
same store to the chosen account; it does not create separate local workspaces.
Sheets is a report mirror: edits in Sheets are not imported, and simultaneous
device edits are not merged. Use SQL backups to move the authoritative store.
Uninstalling the app removes its private data; exported files remain where saved.

## Verification status

The shared backend and Flutter interface can be checked on Linux without an Android
SDK. Kotlin/Gradle compilation, file pickers and actual Google consent require an
Android build and device check. Before distributing, verify add/sell/expense,
balances, both import/export formats, Arabic layout and Google sync on a device.


## Supplier pricing and receiving details

USD product forms include a supplier markup field, defaulting to $4 for a new
product. Enter the supplier's unit cost, edit the markup as needed, and choose
**Apply supplier price + markup** to preview the selling price before saving.
An existing product starts with its current price minus cost as its markup
(or zero when below cost); applying a markup requires pressing the button.
The difference is a gross markup before payment or network fees, not guaranteed
net profit. DZD products retain their existing pricing form.

Settings displays the configured public Binance ID and USDT receiving address
on BNB Smart Chain (BEP20), with copy actions. These identifiers are in
`lib/merchant.dart`. Copying an address does not initiate or verify a payment,
credit an account, or place a supplier order.

## QuickDigi supplier connection (Android operator app)

Open **Settings → QuickDigi supplier → Connect QuickDigi** and enter your current
API key from the bot's private API panel. The app validates it with a read-only
balance request, then encrypts it using AES-GCM and Android Keystore. No key is
embedded in the APK, SQL backups, order journals, or source. Each phone owner
connects their own account; this is an operator interface, not a public customer
checkout containing a shared merchant key. Keep the same QuickDigi account when
rotating keys or restoring purchase history.

**Refresh supplier** loads `/balance` and every `/products` page, including empty
filtered pages with a continuation cursor. Available/reserved balances retain all
eight USDT decimals. Supplier funds are separate from the manual balances in the
main app. The default markup is $4 per unit, editable for each purchase. Catalog
stock is a snapshot of supplier availability. **Add to inventory** creates a USD
entry at a disclosed 1:1 USDT tracking proxy with opening stock zero; it does not
claim supplier stock as your own or debit any wallet.

To purchase, receive the buyer's payment using your public receiving details,
verify the full amount yourself, then choose **Review supplier purchase**. Enter
a unique payment reference (such as the transaction ID), quantity and markup,
and explicitly confirm that you checked payment. The app refreshes the supplier
quote and presents the final supplier debit and customer total for confirmation.
If the price or fingerprint changes while the form is open, submission stops:
review the purchase again and reconfirm the buyer payment at the updated price.
The supplier order total must be strictly below 15 USDT and obey current quantity
limits. Only confirming this screen initiates a paid supplier order.

Before submitting, the app atomically saves the exact request body and a unique
idempotency key. A lost response leaves an uncertain saved purchase. **Retry saved
purchase** reuses its original body and identity; it never silently updates the
price or creates a replacement purchase. Reusing a customer payment reference for
a different request is rejected. Accepted orders use **Refresh order**, including
failed/review states; these states do not prove a refund or permit repurchase.
An HTTP 202 is acceptance, not delivery. Polling is manual to keep within the
shared request budget. Quota errors pause requests; no automatic paid retries run.

When `delivery.ready` becomes true, **Private delivery** retrieves complete opaque
units. Copy buttons preserve each full string; downloads write UTF-8 bytes with
no BOM, added newline, splitting, or trimming. Delivery contents are fetched on
demand and not stored in the order journal. Exported files remain where you save
them; share the complete units privately with the buyer.

Use the supplier screen's menu to **Export supplier orders** before changing a
device or uninstalling. Import the JSON journal on the new device and enter a key
for the same QuickDigi account. Import merges without overwriting current records,
rejects conflicting identities/references, and never sends a purchase. This journal
is separate from the main store's SQL backup; export both for a complete migration.
Supplier orders do not automatically credit the manual Binance ledger or change
owned inventory. Reconcile them using the existing accounting controls.

QuickDigi deposit endpoints fund the **supplier's shared wallet**; they do not
collect payments into your Binance/BEP20 address. Its documented API has no payout
or withdrawal endpoint. Customer payments must reach your receiving details
separately. This version does not automatically verify on-chain/Binance payments,
send cryptocurrencies, create deposit instructions, or deliver to a Telegram buyer.

Contract: [QuickDigi reseller API docs](https://api.quickdigi.store/api/docs),
reviewed from the locally saved guide dated 20 October 2026. Authentication uses
`X-API-Key` over HTTPS with redirects disabled. Tests use fictional replies and
make no real purchases. Kotlin compilation and Dart tests do not replace an Android
device check; live connectivity, Keystore behavior, and a deliberately approved
purchase still need testing on your device.


### QuickDigi rejects a key (HTTP 401)

A 401 means the API endpoint was reached but did not accept the credential. In the
private `@QuickDigiBot` chat, open **API** and use **Copy API Key** to copy the
complete current secret. A public management ID (`rk_…` / `qd_rk_…`) cannot
sign in. If the one-time secret is no longer available or was revoked, regenerate
that key and connect its replacement. Keep the same supplier account for saved
purchases. The app cannot reactivate a revoked key or bypass supplier authorization.

Key entry removes surrounding quotes, a copied `X-API-Key:` label and invisible
text-direction marks while preserving the secret's case. Public IDs, incomplete
keys and embedded whitespace are rejected before a request. A failed validation
keeps the dialog open and never replaces an existing encrypted key. HTTP 401/403
messages retain a safe request ID for supplier support, without showing the secret.
If a freshly copied complete active secret still returns 401, provide that request
ID to QuickDigi support. Do not share the API key itself.
