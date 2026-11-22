"""Optional, explicit BlueZ DeviceID setup for Apple multipoint compatibility."""
import configparser
import os
import re
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

CONFIG = Path('/etc/bluetooth/main.conf')
DEVICE_ID = 'bluetooth:004C:0000:0000'


def multipoint_configured(path=None):
    path = CONFIG if path is None else path
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read(path)
        value = parser.get('General', 'DeviceID', fallback='').strip().lower()
        return value.startswith('bluetooth:004c:')
    except (OSError, configparser.Error):
        return False


def configured_text(text):
    lines = text.splitlines(keepends=True)
    start = next((i for i, line in enumerate(lines) if line.strip() == '[General]'), None)
    if start is None:
        return text.rstrip() + '\n\n[General]\nDeviceID = ' + DEVICE_ID + '\n'
    end = next((i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith('[')), len(lines))
    matches = [i for i in range(start + 1, end) if re.match(r'\s*DeviceID\s*=', lines[i], re.I)]
    if matches:
        lines[matches[0]] = 'DeviceID = ' + DEVICE_ID + '\n'
        for index in reversed(matches[1:]):
            del lines[index]
    else:
        if not lines[start].endswith('\n'):
            lines[start] += '\n'
        lines.insert(start + 1, 'DeviceID = ' + DEVICE_ID + '\n')
    return ''.join(lines)


def atomic_write(path, text, mode):
    fd, temporary = tempfile.mkstemp(prefix='.airpods-panel-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def enable():
    if os.geteuid() != 0:
        raise PermissionError('Administrator privileges are required.')
    if multipoint_configured():
        return
    original = CONFIG.read_text()
    mode = stat.S_IMODE(CONFIG.stat().st_mode)
    backup = CONFIG.with_name('main.conf.airpods-panel.bak')
    if not backup.exists():
        shutil.copy2(CONFIG, backup)
    atomic_write(CONFIG, configured_text(original), mode)
    try:
        subprocess.run(['/usr/bin/systemctl', 'restart', 'bluetooth.service'], check=True, timeout=30)
    except (subprocess.SubprocessError, OSError):
        atomic_write(CONFIG, original, mode)
        subprocess.run(['/usr/bin/systemctl', 'restart', 'bluetooth.service'], timeout=30, check=False)
        raise


if __name__ == '__main__':
    enable()
