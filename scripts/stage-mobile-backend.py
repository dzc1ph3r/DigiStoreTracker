"""Stage only the shared, UI-free Python modules into the Android application."""

from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]
MODULES = ('__init__.py', 'store.py', 'rates.py', 'sql_backup.py', 'product_csv.py',
           'binance_client.py', 'bybit_client.py',
           'i18n.py', 'supplier_translations.py', 'google_sync.py', 'platform_paths.py', 'mobile_bridge.py',
           'ai_translations.py',
           'ai_price_actions.py', 'ai_sale_actions.py', 'ai_expense_actions.py', 'ai_product_actions.py')


def stage(destination=None):
    target = Path(destination) if destination else ROOT / 'mobile/android/app/src/main/python/digibytes'
    if target.name != 'digibytes' or target.resolve() == (ROOT / 'digibytes').resolve():
        raise ValueError('Stage only into a generated digibytes package, never the source directory.')
    if target.is_symlink():
        raise ValueError('The generated backend directory must not be a symlink.')
    target.mkdir(parents=True, exist_ok=True)
    # This generated directory is disposable. Remove stale modules, caches and
    # accidental local files so they cannot be bundled into a later APK.
    for entry in target.iterdir():
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    for module in MODULES:
        shutil.copyfile(ROOT / 'digibytes' / module, target / module)
    shutil.copytree(ROOT / 'digibytes' / 'ai', target / 'ai',
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '*.pyo'))
    print(f'Staged {len(MODULES)} shared Python modules and the AI engine for Android.')


if __name__ == '__main__':
    stage()
