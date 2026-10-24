"""Release artifact checks use tiny synthetic archives, never signing secrets."""

import importlib.util
from io import BytesIO
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile


spec = importlib.util.spec_from_file_location('android_release', Path(__file__).resolve().parents[1] / 'scripts/android_release.py')
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class AndroidReleaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def artifact(self, members=None, extras=None):
        buffer = BytesIO()
        with ZipFile(buffer, 'w') as archive:
            for name in members or ['digibytes/mobile_bridge.pyc']:
                archive.writestr(name, b'fixture')
        path = self.root / 'release.apk'
        with ZipFile(path, 'w') as archive:
            archive.writestr('assets/chaquopy/app.imy', buffer.getvalue())
            for name in extras or []:
                archive.writestr(name, b'fixture')
        return path

    def manifest(self):
        return '\n'.join([
            'A: android:debuggable(0x1)=false', 'A: android:allowBackup(0x2)=false',
            'A: android:usesCleartextTraffic(0x3)=false',
            'A: android:networkSecurityConfig(0x4)=@0x7f000001',
            'A: android:fullBackupContent(0x5)=@0x7f000002',
            'A: android:dataExtractionRules(0x6)=@0x7f000003',
        ])

    def test_bytecode_archive_passes_and_readable_source_is_rejected(self):
        release.inspect_archive(self.artifact())
        for name in ('digibytes/mobile_bridge.py', 'unexpected.py'):
            with self.assertRaises(ValueError):
                release.inspect_archive(self.artifact(['digibytes/mobile_bridge.pyc', name]))

    def test_missing_bridge_and_private_build_files_are_rejected(self):
        with self.assertRaises(ValueError):
            release.inspect_archive(self.artifact(['other.pyc']))
        for name in ('assets/.env', 'assets/signing.jks', 'assets/app.android-arm64.symbols',
                     'assets/mapping.txt', 'assets/google-client.json', 'assets/digibytes/store.sqlite3'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                release.inspect_archive(self.artifact(extras=[name]))

    def test_merged_manifest_rejects_debug_backup_and_cleartext_overrides(self):
        release.inspect_apk_manifest(self.manifest())
        for field in ('debuggable', 'allowBackup', 'usesCleartextTraffic'):
            changed = self.manifest().splitlines()
            changed = ['='.join(line.rsplit('=', 1)[:1]) + '=true' if ':'+field+'(' in line else line for line in changed]
            with self.assertRaises(ValueError):
                release.inspect_apk_manifest('\n'.join(changed))
        with self.assertRaises(ValueError):
            release.inspect_apk_manifest(self.manifest().replace('dataExtractionRules', 'removedRules'))

    def test_debug_signing_certificate_is_rejected(self):
        with patch.object(release.subprocess, 'run', side_effect=[
                subprocess.CompletedProcess([], 0, self.manifest()),
                subprocess.CompletedProcess([], 0, 'Signer #1 certificate DN: CN=Android Debug, O=Android')]):
            with self.assertRaises(ValueError):
                release.audit_apk(self.artifact(), self.root)

    def test_bundle_verification_rejects_unsigned_and_debug_signed_artifacts(self):
        with patch.object(release.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, 'jar is unsigned.')):
            with self.assertRaises(ValueError):
                release.audit_bundle(self.artifact())
        with patch.object(release.subprocess, 'run', side_effect=[
                subprocess.CompletedProcess([], 0, 'jar verified.'),
                subprocess.CompletedProcess([], 0, 'Owner: CN=Android Debug, O=Android')]):
            with self.assertRaises(ValueError):
                release.audit_bundle(self.artifact())

    def test_build_command_always_obfuscates_and_separates_maps(self):
        command = release.build_command('apk', self.root)
        self.assertIn('--release', command)
        self.assertIn('--obfuscate', command)
        self.assertIn('--split-debug-info=' + str(self.root), command)
        self.assertTrue(any('save-obfuscation-map=' in argument for argument in command))

    def test_missing_signing_settings_fail_without_exposing_values(self):
        with self.assertRaises(ValueError) as caught:
            release.release_environment({'DIGIBYTES_KEYSTORE_PASSWORD': 'test-value-not-for-logs'})
        self.assertNotIn('test-value-not-for-logs', str(caught.exception))

    def test_backend_staging_removes_stale_source_and_local_files(self):
        stage_spec = importlib.util.spec_from_file_location('stage_backend', release.ROOT / 'scripts/stage-mobile-backend.py')
        stage = importlib.util.module_from_spec(stage_spec)
        stage_spec.loader.exec_module(stage)
        target = self.root / 'digibytes'
        target.mkdir()
        (target / 'old_secret.py').write_text('fixture')
        (target / '__pycache__').mkdir()
        stage.stage(target)
        self.assertEqual({p.name for p in target.iterdir()}, set(stage.MODULES))


if __name__ == '__main__':
    unittest.main()
