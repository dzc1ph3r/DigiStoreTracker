"""Entry point for the audited, signed Android release build."""

from android_release import main
import subprocess
import sys

if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(str(exc) if isinstance(exc, ValueError) else 'Release build/check failed; inspect the preceding tool output.', file=sys.stderr)
        raise SystemExit(1)
