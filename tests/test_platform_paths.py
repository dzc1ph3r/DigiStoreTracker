from pathlib import Path
import unittest

from digibytes.platform_paths import app_data_path


class PlatformPathsTests(unittest.TestCase):
    def test_windows_uses_local_appdata(self):
        self.assertEqual(app_data_path('win32', {'LOCALAPPDATA': '/user/AppData/Local'}, '/home'),
                         Path('/user/AppData/Local/DigiBytes'))

    def test_windows_fallback_without_environment(self):
        self.assertEqual(app_data_path('win32', {}, '/user'), Path('/user/AppData/Local/DigiBytes'))

    def test_linux_preserves_existing_location(self):
        self.assertEqual(app_data_path('linux', {}, '/user'), Path('/user/.local/share/digibytes'))
        self.assertEqual(app_data_path('linux', {'XDG_DATA_HOME': '/data'}, '/user'), Path('/data/digibytes'))

    def test_macos_uses_application_support(self):
        self.assertEqual(app_data_path('darwin', {}, '/user'), Path('/user/Library/Application Support/DigiBytes'))
