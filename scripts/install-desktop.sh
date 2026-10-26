#!/usr/bin/env bash
set -eu
project_dir="$(cd -- "$(dirname -- "$0")/.." && pwd)"
desktop_dir="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$desktop_dir"
python3 - "$project_dir" "$desktop_dir" <<'PY'
from pathlib import Path
import sys

project = Path(sys.argv[1])
# Desktop entry quoting is distinct from shell quoting.
def quoted(value):
    text = str(value).replace('\\', '\\\\').replace('"', '\\"').replace('`', '\\`').replace('$', '\\$').replace('%', '%%')
    return '"' + text + '"'

launcher = project / 'scripts' / 'launch.sh'
target = Path(sys.argv[2]) / 'digibytes.desktop'
target.write_text('[Desktop Entry]\nType=Application\nName=DigiBytes\n'
                  'Comment=Inventory, sales, and finances in USD and DZD\n'
                  f'Exec=bash {quoted(launcher)}\n'
                  f'Icon={project / "digibytes/assets/icon.jpg"}\n'
                  'Terminal=false\nCategories=Office;Finance;\n')
print(f'Installed launcher: {target}')
PY
