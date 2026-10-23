"""Stage only the shared, UI-free Python modules into the Android application."""

from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]
MODULES = ('__init__.py', 'store.py', 'rates.py', 'sql_backup.py', 'product_csv.py',
           'i18n.py', 'supplier_translations.py', 'google_sync.py', 'platform_paths.py', 'mobile_bridge.py')


def stage(destination=None):
    target = Path(destination) if destination else ROOT / 'mobile/android/app/src/main/python/digibytes'
    target.mkdir(parents=True, exist_ok=True)
    for module in MODULES:
        shutil.copyfile(ROOT / 'digibytes' / module, target / module)
    print(f'Staged {len(MODULES)} shared Python modules for Android.')


if __name__ == '__main__':
    stage()
