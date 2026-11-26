"""Start FreePods at login and keep it running after its window closes."""

import shutil
from pathlib import Path

from gi.repository import GLib

APP_ID = "io.github.seriousopponent.LinuxPods"


def autostart_file():
    return Path(GLib.get_user_config_dir()) / "autostart" / (APP_ID + ".desktop")


def launcher():
    """Prefer the installed launcher; fall back to this checkout's run.sh."""
    installed = Path.home() / ".local/bin/freepods"
    if installed.exists():
        return installed
    found = shutil.which("freepods")
    return Path(found) if found else Path(__file__).resolve().parents[1] / "run.sh"


def exec_path(path):
    # Desktop entries unescape strings before parsing the Exec field.
    value = str(path).replace("%", "%%")
    for char in ("\\", '"', "`", "$"):
        value = value.replace(char, "\\" + char)
    return '"' + value.replace("\\", "\\\\") + '"'


def runs_in_background():
    return autostart_file().exists()


def set_runs_in_background(enabled):
    path = autostart_file()
    if not enabled:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(f"""[Desktop Entry]
Type=Application
Name=FreePods
Comment=AirPods battery and automatic switching in the background
Exec={exec_path(launcher())} --background
Icon={APP_ID}
Terminal=false
NoDisplay=true
X-GNOME-Autostart-enabled=true
""")
    temporary.replace(path)
