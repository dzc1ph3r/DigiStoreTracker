"""Conventional writable application storage across desktop platforms."""

import os
from pathlib import Path
import sys


def app_data_path(platform=None, environ=None, home=None):
    platform = platform or sys.platform
    environ = os.environ if environ is None else environ
    home = Path.home() if home is None else Path(home)
    if platform == 'win32':
        return Path(environ.get('LOCALAPPDATA') or home / 'AppData' / 'Local') / 'DigiBytes'
    if platform == 'darwin':
        return home / 'Library' / 'Application Support' / 'DigiBytes'
    return Path(environ.get('XDG_DATA_HOME') or home / '.local' / 'share') / 'digibytes'
