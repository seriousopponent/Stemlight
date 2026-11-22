"""Capture deterministic UI states without connecting to Bluetooth.

GDK_BACKEND=x11 /usr/bin/python3 tools/preview.py OUTPUT_DIRECTORY
Set GDK_SCALE=2 for HiDPI verification.
"""
import sys
import time
from pathlib import Path
from dataclasses import replace
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gi
gi.require_version('Gtk', '3.0')
gi.require_version('Gdk', '3.0')
gi.require_version('GdkPixbuf', '2.0')
from gi.repository import Gtk
from airpods_panel.ui import Panel, load_style


def pump(seconds=.12):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)
        time.sleep(.003)


def capture(out, name, width, height, pose):
    panel = Panel(True)
    panel.demo_pose = list(pose)
    panel.demo_telemetry = replace(panel.demo_telemetry,
        left=replace(panel.demo_telemetry.left, in_case=pose[1], charging=pose[1]),
        right=replace(panel.demo_telemetry.right, in_case=pose[2], charging=pose[2]))
    panel._draw_demo(animate=False)
    window = Gtk.OffscreenWindow()
    window.set_size_request(width, height)
    body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    body.pack_start(panel.header, False, False, 0)
    body.pack_start(panel.root, True, True, 0)
    window.add(body)
    window.show_all()
    pump()
    window.get_pixbuf().savev(str(out / (name + '.png')), 'png', [], [])
    panel.close()
    window.destroy()


if __name__ == '__main__':
    load_style()
    out = Path(sys.argv[1]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    for name, pose in (
        ('right-out', (True, True, False)),
        ('both-out', (True, False, False)),
        ('case-closed', (False, True, True)),
        ('case-open', (True, True, True)),
        ('left-out', (True, False, True)),
        ('closed-pod-out', (False, False, True)),
    ):
        capture(out, name, 720, 850, pose)
    capture(out, 'narrow', 420, 650, (True, True, False))
    print(out)
