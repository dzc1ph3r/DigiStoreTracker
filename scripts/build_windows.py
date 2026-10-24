"""Build a Windows executable on Windows without copying any user data."""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    if sys.platform != 'win32':
        raise SystemExit('Build DigiBytes.exe on Windows; PyInstaller does not cross-compile.')
    import PyInstaller.__main__
    from PIL import Image

    output = ROOT / 'dist'
    work = ROOT / 'build' / 'windows'
    work.mkdir(parents=True, exist_ok=True)
    logo = work / 'DigiBytes.ico'
    with Image.open(ROOT / 'digibytes' / 'assets' / 'icon.jpg') as image:
        image.convert('RGBA').save(logo, format='ICO', sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    args = [str(ROOT / 'packaging/windows/entrypoint.py'), '--name=DigiBytes', '--onefile', '--windowed',
            '--noconfirm', '--clean', '--paths', str(ROOT), '--distpath', str(output),
            '--workpath', str(work), '--specpath', str(work), '--icon', str(logo),
            '--collect-data', 'digibytes', '--collect-all', 'keyring',
            '--hidden-import', 'keyring.backends.Windows',
            '--exclude-module', 'PyQt5', '--exclude-module', 'PyQt6',
            '--exclude-module', 'tkinter']
    PyInstaller.__main__.run(args)
    print(output / 'DigiBytes.exe')


if __name__ == '__main__':
    main()
