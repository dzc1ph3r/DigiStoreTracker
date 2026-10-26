"""Build and inspect Android releases without embedding signing secrets."""

import argparse
from datetime import datetime, timezone
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import uuid
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
SIGNING_VARIABLES = ('DIGIBYTES_KEYSTORE', 'DIGIBYTES_KEYSTORE_PASSWORD',
                     'DIGIBYTES_KEY_ALIAS', 'DIGIBYTES_KEY_PASSWORD')


def release_environment(environ):
    result = dict(environ)
    missing = [key for key in SIGNING_VARIABLES if not result.get(key, '').strip()]
    if missing:
        raise ValueError('Set release signing variables: ' + ', '.join(missing))
    keystore = Path(result['DIGIBYTES_KEYSTORE']).expanduser().resolve()
    if not keystore.is_file():
        raise ValueError('Release keystore file not found.')
    result['DIGIBYTES_KEYSTORE'] = str(keystore)
    python = result.get('DIGIBYTES_BUILD_PYTHON') or shutil.which('python3.13')
    if not python and sys.version_info[:2] == (3, 13):
        python = sys.executable
    if not python:
        raise ValueError('Install Python 3.13, or set DIGIBYTES_BUILD_PYTHON to its executable.')
    check = subprocess.run([python, '-c', 'import sys; print("%s.%s" % sys.version_info[:2])'],
                           capture_output=True, text=True, check=True)
    if check.stdout.strip() != '3.13':
        raise ValueError('DIGIBYTES_BUILD_PYTHON must be Python 3.13 for Chaquopy bytecode compilation.')
    result['DIGIBYTES_BUILD_PYTHON'] = str(python)
    return result


def build_command(format, symbols):
    return ['flutter', 'build', format, '--release', '--obfuscate',
            '--target-platform', 'android-arm64,android-x64',
            '--split-debug-info=' + str(symbols),
            '--extra-gen-snapshot-options=--save-obfuscation-map=' + str(symbols / 'dart-obfuscation-map.json')]


def inspect_archive(path):
    """Inspect the actual APK/AAB, including nested Chaquopy source archives."""
    with ZipFile(path) as archive:
        names = archive.namelist()
        for name in names:
            lower = name.lower()
            leaf = lower.rsplit('/', 1)[-1]
            if (leaf.startswith('.env') or lower.endswith(('.jks', '.keystore', '.symbols'))
                    or leaf in ('mapping.txt', 'dart-obfuscation-map.json', 'google-client.json', 'google-token.json', 'kernel_blob.bin')
                    or (lower.endswith(('.dart', '.py', '.sql', '.sqlite3', '.db')) and 'digibytes' in lower)):
                raise ValueError('Private build data or application source found in release: ' + name)
        candidates = [name for name in names if name.endswith('/chaquopy/app.imy')]
        if len(candidates) != 1:
            raise ValueError('Expected one Chaquopy application archive.')
        with ZipFile(BytesIO(archive.read(candidates[0]))) as python:
            sources = [name for name in python.namelist() if name.endswith(('.py', '.pyw'))]
            if sources:
                raise ValueError('Readable Python source remains in the APK/AAB. Check the Python 3.13 build interpreter.')
            if 'digibytes/mobile_bridge.pyc' not in python.namelist():
                raise ValueError('Compiled accounting bridge is missing from release.')


def sdk_build_tools():
    properties = ROOT / 'mobile/android/local.properties'
    sdk = None
    if properties.exists():
        for line in properties.read_text().splitlines():
            if line.startswith('sdk.dir='):
                sdk = Path(line.split('=', 1)[1].replace('\\\\', '\\').replace('\\:', ':'))
    if sdk is None:
        sdk = Path(os.environ.get('ANDROID_HOME') or os.environ.get('ANDROID_SDK_ROOT') or '')
    candidates = [path for path in (sdk / 'build-tools').glob('*') if re.fullmatch(r'\d+\.\d+\.\d+', path.name)]
    if not candidates:
        raise ValueError('Android SDK build-tools are required to verify the signed APK.')
    return max(candidates, key=lambda path: tuple(map(int, path.name.split('.'))))


def inspect_apk_manifest(dump):
    # aapt2 reports booleans as true/false. Check merged output rather than just
    # source manifests, because dependencies and debug overlays can change it.
    if re.search(r':debuggable\([^\n]*?=(true|0xffffffff)\b', dump):
        raise ValueError('Debuggable APK rejected.')
    for name in ('allowBackup', 'usesCleartextTraffic'):
        if not re.search(':' + name + r'\([^\n]*?=false\b', dump):
            raise ValueError('Required manifest protection is missing: ' + name)
    for name in ('networkSecurityConfig', 'fullBackupContent', 'dataExtractionRules'):
        if not re.search(':' + name + r'\([^\n]*?=@0x', dump):
            raise ValueError('Required manifest rule is missing: ' + name)


def audit_apk(path, tools=None):
    inspect_archive(path)
    tools = tools or sdk_build_tools()
    aapt = tools / ('aapt2.exe' if os.name == 'nt' else 'aapt2')
    signer = tools / ('apksigner.bat' if os.name == 'nt' else 'apksigner')
    manifest = subprocess.run([str(aapt), 'dump', 'xmltree', str(path), '--file', 'AndroidManifest.xml'],
                              capture_output=True, text=True, check=True).stdout
    inspect_apk_manifest(manifest)
    certificate = subprocess.run([str(signer), 'verify', '--print-certs', str(path)],
                                 capture_output=True, text=True, check=True).stdout
    if not certificate.strip() or re.search(r'CN\s*=\s*Android Debug', certificate, re.I):
        raise ValueError('A real release signing certificate is required; debug signatures are rejected.')


def audit_bundle(path):
    inspect_archive(path)
    java = Path(os.environ['JAVA_HOME']) / 'bin' if os.environ.get('JAVA_HOME') else None
    suffix = '.exe' if os.name == 'nt' else ''
    jarsigner = str(java / ('jarsigner' + suffix)) if java else 'jarsigner'
    keytool = str(java / ('keytool' + suffix)) if java else 'keytool'
    result = subprocess.run([jarsigner, '-J-Duser.language=en', '-verify', str(path)],
                            capture_output=True, text=True, check=True)
    if 'jar verified.' not in result.stdout:
        raise ValueError('Unsigned or unverifiable app bundle rejected.')
    certificate = subprocess.run([keytool, '-J-Duser.language=en', '-printcert', '-jarfile', str(path)],
                                 capture_output=True, text=True, check=True).stdout
    if not certificate.strip() or re.search(r'CN\s*=\s*Android Debug', certificate, re.I):
        raise ValueError('Debug signing certificate rejected.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--format', choices=('apk', 'appbundle'), default='apk')
    parser.add_argument('--audit-apk', type=Path, help='Inspect an existing signed APK without building.')
    args = parser.parse_args()
    if args.audit_apk:
        audit_apk(args.audit_apk.resolve())
        print('Release APK checks passed.')
        return
    environment = release_environment(os.environ)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8]
    symbols = ROOT / 'mobile/build/private-symbols' / stamp
    symbols.mkdir(parents=True, mode=0o700)
    subprocess.run([sys.executable, str(ROOT / 'scripts/stage-mobile-backend.py')], check=True)
    mobile = ROOT / 'mobile'
    for command in (['flutter', 'pub', 'get'], ['flutter', 'analyze'], ['flutter', 'test']):
        subprocess.run(command, cwd=mobile, env=environment, check=True)
    wrapper = mobile / 'android' / ('gradlew.bat' if os.name == 'nt' else 'gradlew')
    subprocess.run([str(wrapper), 'testDebugUnitTest'], cwd=mobile / 'android', env=environment, check=True)
    subprocess.run(build_command(args.format, symbols), cwd=mobile, env=environment, check=True)
    mapping = mobile / 'build/app/outputs/mapping/release/mapping.txt'
    if not mapping.is_file() or not list(symbols.glob('*.symbols')) or not (symbols / 'dart-obfuscation-map.json').is_file():
        raise ValueError('Release symbol maps are incomplete. Do not distribute this build.')
    shutil.copy2(mapping, symbols / 'r8-mapping.txt')
    output = mobile / ('build/app/outputs/flutter-apk/app-release.apk' if args.format == 'apk'
                      else 'build/app/outputs/bundle/release/app-release.aab')
    if args.format == 'apk':
        audit_apk(output)
    else:
        # Bundle signing is performed by Gradle; verify the contained code here.
        # Installable APKs produced by Play must also be tested on a device.
        audit_bundle(output)
    (symbols / 'build.json').write_text(json.dumps({'artifact': output.name,
        'built_at': stamp, 'format': args.format}, indent=2), encoding='utf-8')
    print('Release artifact:', output)
    print('Private crash symbols (back up separately; never distribute):', symbols)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        # Do not echo commands or environment values containing signing secrets.
        print(str(exc) if isinstance(exc, ValueError) else 'Release build/check failed; inspect the preceding tool output.', file=sys.stderr)
        raise SystemExit(1)
