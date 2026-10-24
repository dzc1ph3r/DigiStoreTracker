"""Create a clean, committed source snapshot without changing workspace Git metadata."""

from datetime import datetime
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
INCLUDE = ('AGENTS.md', 'README.md', 'PROJECT_OVERVIEW.md', '.gitignore', '.gitattributes', '.github', 'pyproject.toml',
           'requirements.txt', 'icon.jpg', 'digibytes', 'mobile', 'packaging',
           'scripts', 'tests', 'examples', 'docs', 'website')
SKIP_DIRS = {'.git', '.agents', '.codex', '.aws', '.openai', '.vercel', '.idea',
             '.dart_tool', '.gradle', '.cxx', 'build', 'dist', '__pycache__',
             'node_modules', '.sites-runtime', '.venv', '.venv-windows'}
SKIP_NAMES = {'local.properties', 'key.properties', 'google-client.json',
              'google-token.json', 'token.json', '.flutter-plugins-dependencies',
              'error.jpg', 'quickdigi-api-docs.html'}
SECRET = re.compile(rb'GOCSPX-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|'
                    rb'github_pat_[A-Za-z0-9_]{40,}|qd_rk_[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}|'
                    rb'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----')


def allowed(relative):
    if any(part in SKIP_DIRS or part.endswith('.egg-info') for part in relative.parts):
        return False
    name = relative.name
    if name in SKIP_NAMES or name.startswith(('.env', 'client_secret')):
        return False
    if re.fullmatch(r'ss\d+\.png', name):
        return False
    if (name.startswith(('quickdigi-orders', 'quickdigi-journal', 'delivery-'))
            or name.endswith(('.key', '.pem'))):
        return False
    if name.endswith(('.pyc', '.pyo', '.sql', '.db', '.sqlite', '.jks', '.keystore', '.zip', '.log', '.iml')):
        return False
    if any(suffix in name for suffix in ('.sqlite3', '.db-', '.sqlite-')):
        return False
    if relative.parts[:6] == ('mobile', 'android', 'app', 'src', 'main', 'python'):
        return False
    if relative.parts[:3] in (('mobile', 'android', 'app'),) and any(part in ('debug', 'profile', 'release') for part in relative.parts[3:4]):
        return False
    return True


def run(*args, cwd):
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip())
    return result.stdout.strip()


def prepare():
    destination = ROOT / 'dist' / 'github' / ('DigiStoreTracker-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    destination.mkdir(parents=True)
    count = 0
    for entry in INCLUDE:
        source = ROOT / entry
        paths = source.rglob('*') if source.is_dir() else [source]
        for path in paths:
            relative = path.relative_to(ROOT)
            if path.is_symlink() or not path.is_file() or not allowed(relative):
                continue
            if SECRET.search(path.read_bytes()):
                raise ValueError(f'Credential-like content detected in {relative}; upload preparation stopped.')
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
            count += 1
    run('git', 'init', '--initial-branch=main', cwd=destination)
    run('git', 'add', '--all', cwd=destination)
    run('git', 'diff', '--cached', '--check', cwd=destination)
    run('git', 'commit', '-m', 'Add DigiBytes apps for Linux, Windows, and Android', cwd=destination)
    bundle = destination.with_suffix('.bundle')
    run('git', 'bundle', 'create', str(bundle), '--all', cwd=destination)
    print(destination)
    print(f'Prepared {count} source files; portable Git bundle: {bundle}', file=sys.stderr)


if __name__ == '__main__':
    prepare()
