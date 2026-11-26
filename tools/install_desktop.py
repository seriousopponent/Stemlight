"""Install the launcher for this checkout in the current user's application menu."""
import argparse
import os
import shlex
import shutil
import subprocess
from pathlib import Path

APP_ID = "io.github.seriousopponent.Stemlight"
# Entries from earlier releases, removed so the menu shows one Stemlight.
LEGACY = (("io.github.seriousopponent.LinuxPods", "freepods"),)


def exec_path(path):
    # Desktop entries unescape strings before parsing the Exec field.
    value = str(path).replace('%', '%%')
    for char in ('\\', '"', '`', '$'):
        value = value.replace(char, '\\' + char)
    return '"' + value.replace('\\', '\\\\') + '"'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--desktop', action='store_true', help='Also add a shortcut to the desktop')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    data = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local/share')
    for legacy_id, legacy_launcher in LEGACY:
        for stale in (data / 'applications' / (legacy_id + '.desktop'),
                      data / 'icons/hicolor/scalable/apps' / (legacy_id + '.svg'),
                      Path.home() / '.local/bin' / legacy_launcher):
            stale.unlink(missing_ok=True)
    launcher = Path.home() / '.local/bin/stemlight'
    launcher.parent.mkdir(parents=True, exist_ok=True)
    launcher.write_text('#!/bin/sh\nexec ' + shlex.quote(str(root / 'run.sh')) + ' "$@"\n')
    launcher.chmod(0o755)
    icon = data / 'icons/hicolor/scalable/apps' / (APP_ID + '.svg')
    icon.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(root / 'stemlight/assets/icons/stemlight.svg', icon)
    app = data / 'applications' / (APP_ID + '.desktop')
    app.parent.mkdir(parents=True, exist_ok=True)
    app.write_text(f"""[Desktop Entry]
Type=Application
Name=Stemlight
Comment=AirPods battery, listening modes and automatic switching
Exec={exec_path(launcher)}
Icon={APP_ID}
Terminal=false
StartupNotify=true
Categories=AudioVideo;Audio;
Keywords=AirPods;Bluetooth;Headphones;ANC;
Actions=Preview;Quit;

[Desktop Action Preview]
Name=Animation preview
Exec={exec_path(launcher)} --demo

[Desktop Action Quit]
Name=Quit
Exec={exec_path(launcher)} --quit
""")
    if args.desktop:
        path = Path.home() / 'Desktop'
        if shutil.which('xdg-user-dir'):
            result = subprocess.run(['xdg-user-dir', 'DESKTOP'], text=True, capture_output=True)
            if result.returncode == 0 and result.stdout.strip():
                path = Path(result.stdout.strip())
        path.mkdir(parents=True, exist_ok=True)
        for legacy_id, _ in LEGACY:
            (path / (legacy_id + '.desktop')).unlink(missing_ok=True)
        shortcut = path / app.name
        shutil.copyfile(app, shortcut)
        shortcut.chmod(0o755)


if __name__ == '__main__':
    main()
