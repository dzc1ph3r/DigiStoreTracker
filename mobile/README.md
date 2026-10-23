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
