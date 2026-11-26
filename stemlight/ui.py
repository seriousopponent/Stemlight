"""Stemlight desktop controls and hardware-independent preview."""

import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

from gi.repository import Gdk, Gio, GLib, Gtk, Pango

from . import desktop, fonts
from .battery import LowBatteryWatch
from .bluetooth import Bluetooth
from .protocol import Mode, Part, Telemetry
from .routing import AutomaticRouting
from .scene import ProductScene
from .system_setup import multipoint_configured
from .widgets import BatteryRing, Glow, ModeSelector

ICONS = Path(__file__).with_name("assets") / "icons"
MODE_NAMES = {Mode.CANCEL: "Noise Cancellation", Mode.TRANSPARENT: "Transparency",
              Mode.ADAPTIVE: "Adaptive", Mode.OFF: "Off"}
MODE_LABELS = {**MODE_NAMES, Mode.CANCEL: "ANC"}
MODE_ORDER = (Mode.OFF, Mode.TRANSPARENT, Mode.ADAPTIVE, Mode.CANCEL)
DEMO = Telemetry(Part(84, True, True), Part(78, False, False), Part(63), Mode.CANCEL, True)
CONTENT_WIDTH = 520


def label(text="", *classes):
    widget = Gtk.Label(label=text, xalign=0)
    for css in classes:
        widget.get_style_context().add_class(css)
    return widget


def box(vertical=False, spacing=0):
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL,
                   spacing=spacing)


def styled(widget, *classes):
    context = widget.get_style_context()
    for css in classes:
        context.add_class(css)
    return widget


def state_class(widget, css, enabled):
    context = widget.get_style_context()
    (context.add_class if enabled else context.remove_class)(css)


def button(text, callback, *classes):
    widget = styled(Gtk.Button(), *classes)
    title = Gtk.Label(label=text)
    widget.add(title)
    widget.get_accessible().set_name(text)
    widget.connect("clicked", callback)
    return widget, title


def set_button(widget, title, value):
    title.set_text(value)
    widget.get_accessible().set_name(value)


class Panel:
    def __init__(self, demo=False):
        self.demo = None
        self.demo_pose = [True, True, False]
        self.demo_telemetry = DEMO
        self.available = False
        self.powered = False
        self.selected = None
        self.devices = []
        self.device_keys = []
        self.control = "reset"
        self.telemetry = Telemetry()
        self.pending_mode = None
        self.mode_timeout = 0
        self.mode_attempts = 0
        self.mode_failed = False
        self.mode_message = ""
        self.action = None
        self.connection_message = ""
        self.near = None
        self.near_timeout = 0
        self.lid_known = False
        self.ble_lid = None
        self.last_pod_positions = [None, None]
        self.syncing_picker = False
        self.syncing_switches = False
        self.toast_key = None
        self.toast_dismissed = None
        self.toast_action = None
        self.low_battery = LowBatteryWatch(self._notify_low_battery)
        self.backend = Bluetooth(self._devices, self._control, self._advertisement)
        self.backend_started = False
        self.closed = False
        self.multipoint_ready = multipoint_configured()
        self.setup_process = None
        self.layout_width = 0
        self.layout_source = 0
        self._build()
        self.routing = AutomaticRouting(self.backend, self._routing_report)
        self.syncing_switches = True
        self.routing_switch.set_active(self.routing.enabled)
        self.syncing_switches = False
        self.set_demo(demo, animate=False)

    # -- construction ---------------------------------------------------------
    def _build(self):
        self.header = self._build_header()
        self.root = styled(Gtk.Overlay(), "stemlight")
        page = box(True)
        self.root.add(page)

        stage = Gtk.Overlay()
        stage.set_vexpand(True)
        self.glow = Glow()
        stage.add(self.glow)
        self.scene = ProductScene()
        self.scene.set_size_request(280, 250)
        stage.add_overlay(self.scene)
        stage.set_overlay_pass_through(self.scene, True)
        page.pack_start(stage, True, True, 0)

        self.controls = styled(box(True, 18), "controls")
        self.controls.set_halign(Gtk.Align.CENTER)
        rings = box(spacing=10)
        rings.set_homogeneous(True)
        rings.set_halign(Gtk.Align.CENTER)
        self.battery_rows = [BatteryRing("left", "Left earbud"), BatteryRing("case", "Case"),
                             BatteryRing("right", "Right earbud")]
        for delay, ring in zip((0, .08, .16), self.battery_rows):
            ring.delay = delay
            rings.pack_start(ring, False, False, 0)
        # Telemetry order stays left, right, case.
        self.left_ring, self.case_ring, self.right_ring = self.battery_rows
        self.battery_rows = [self.left_ring, self.right_ring, self.case_ring]
        self.controls.pack_start(rings, False, False, 0)
        self.mode_bar = ModeSelector(self._set_mode, MODE_NAMES, MODE_LABELS)
        self.controls.pack_start(self.mode_bar, False, False, 0)
        page.pack_start(self.controls, False, False, 0)

        self.root.add_overlay(self._build_toast())
        self.root.show_all()
        self.root.connect("size-allocate", self._schedule_layout)

    def _build_header(self):
        header = styled(Gtk.HeaderBar(), "stemlight-header")
        header.set_show_close_button(True)
        header.set_has_subtitle(True)
        self.settings_button = Gtk.MenuButton()
        self.settings_button.set_image(Gtk.Image.new_from_icon_name("open-menu-symbolic", Gtk.IconSize.BUTTON))
        self.settings_button.get_accessible().set_name("Settings")
        self.settings_button.set_tooltip_text("Settings")
        self.settings_button.set_popover(self._build_settings())
        header.pack_end(self.settings_button)
        header.show_all()
        return header

    def _switch_row(self, title, handler, accessible):
        row = styled(box(True, 2), "setting-row")
        line = box(spacing=18)
        line.pack_start(label(title, "setting-title"), True, True, 0)
        switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        switch.get_accessible().set_name(accessible)
        switch.connect("notify::active", handler)
        line.pack_end(switch, False, False, 0)
        row.pack_start(line, False, False, 0)
        hint = label("", "dim-label", "setting-hint")
        hint.set_line_wrap(True)
        hint.set_max_width_chars(34)
        hint.set_no_show_all(True)
        row.pack_start(hint, False, False, 0)
        return row, switch, hint

    def _build_settings(self):
        popover = styled(Gtk.Popover(), "settings")
        content = styled(box(True, 2), "settings-content")
        popover.add(content)

        self.picker = Gtk.ComboBoxText()
        for cell in self.picker.get_cells():
            if isinstance(cell, Gtk.CellRendererText):
                cell.set_properties(ellipsize=Pango.EllipsizeMode.END, max_width_chars=24)
        self.picker.set_no_show_all(True)
        self.picker.get_accessible().set_name("Paired AirPods")
        self.picker.connect("changed", self._select)
        content.pack_start(self.picker, False, False, 4)

        row, self.routing_switch, self.routing_hint = self._switch_row(
            "Automatic switching", self._routing_changed, "Automatic switching between devices")
        self.routing_setup, _ = button("Set up…", self._setup_routing, "suggested-action")
        self.routing_setup.set_halign(Gtk.Align.START)
        self.routing_setup.set_no_show_all(True)
        self.routing_setup.get_child().show()
        row.pack_start(self.routing_setup, False, False, 4)
        content.pack_start(row, False, False, 0)

        row, self.scan_switch, _ = self._switch_row(
            "Detect case lid", self._scan_changed, "Detect case lid over Bluetooth")
        self.scan_switch.set_active(True)
        content.pack_start(row, False, False, 0)

        row, self.background_switch, self.background_hint = self._switch_row(
            "Run in background", self._background_changed,
            "Keep running after the window closes and start at login")
        self.background_switch.set_active(desktop.runs_in_background())
        content.pack_start(row, False, False, 0)

        row, self.demo_switch, _ = self._switch_row(
            "Preview", self._demo_changed, "Preview without connecting to AirPods")
        content.pack_start(row, False, False, 0)

        content.pack_start(styled(Gtk.Separator(), "settings-separator"), False, False, 6)
        self.live_bar = actions = box(spacing=6)
        self.connect_button, self.connect_title = button("Connect", self._connect_clicked)
        self.audio_button, _ = button("Connect audio", self._connect_audio_clicked)
        self.audio_button.set_no_show_all(True)
        self.audio_button.get_child().show()
        actions.pack_start(self.connect_button, True, True, 0)
        actions.pack_start(self.audio_button, True, True, 0)
        content.pack_start(actions, False, False, 0)
        self.bluetooth_hint = label("", "dim-label", "setting-hint")
        self.bluetooth_hint.set_ellipsize(Pango.EllipsizeMode.END)
        content.pack_start(self.bluetooth_hint, False, False, 2)
        content.show_all()
        self._background_report()
        return popover

    def _build_toast(self):
        self.toast = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN,
                                  transition_duration=260)
        self.toast.set_halign(Gtk.Align.CENTER)
        self.toast.set_valign(Gtk.Align.START)
        card = styled(box(spacing=10), "toast")
        self.toast_label = label("", "toast-title")
        self.toast_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.toast_label.set_max_width_chars(36)
        card.pack_start(self.toast_label, True, True, 0)
        self.toast_button, self.toast_button_title = button("", self._toast_clicked, "suggested-action", "pill")
        self.toast_button.set_no_show_all(True)
        self.toast_button.get_child().show()
        card.pack_start(self.toast_button, False, False, 0)
        close = styled(Gtk.Button.new_from_icon_name("window-close-symbolic", Gtk.IconSize.MENU),
                       "flat", "circular")
        close.get_accessible().set_name("Dismiss")
        close.connect("clicked", self._dismiss_toast)
        card.pack_start(close, False, False, 0)
        self.toast.add(card)
        # Retry is the toast's action while a mode change is unconfirmed.
        self.mode_retry = self.toast_button
        return self.toast

    # -- layout -----------------------------------------------------------------
    def _schedule_layout(self, widget, allocation):
        if self.layout_width == allocation.width:
            return
        self.layout_width = allocation.width
        if not self.layout_source:
            self.layout_source = GLib.idle_add(self._apply_layout)

    def _apply_layout(self):
        self.layout_source = 0
        width = max(300, min(CONTENT_WIDTH, self.layout_width - 32))
        if self.controls.get_size_request().width != width:
            self.controls.set_size_request(width, -1)
        state_class(self.root, "compact", self.layout_width < 440)
        return GLib.SOURCE_REMOVE

    # -- settings -----------------------------------------------------------------
    def _routing_changed(self, widget, spec):
        if self.syncing_switches or not hasattr(self, "routing"):
            return
        self.routing.set_enabled(widget.get_active())

    def _routing_report(self, message):
        setup = bool(not self.demo and hasattr(self, 'routing') and self.routing.enabled and not self.multipoint_ready)
        self.routing_setup.set_visible(setup)
        text = ('Runs in Live mode' if self.demo else
                'Needs a one-time Bluetooth setup' if setup else
                message if hasattr(self, 'routing') and self.routing.enabled else '')
        self.routing_hint.set_text(text)
        self.routing_hint.set_visible(bool(text))
        if hasattr(self, 'routing'):
            self._render_toast()

    def _background_report(self, error=False):
        text = ("Could not update the login item" if error else
                "Starts at login · Ctrl+Q quits" if self.background_switch.get_active() else "")
        self.background_hint.set_text(text)
        self.background_hint.set_visible(bool(text))

    def _demo_changed(self, widget, spec):
        if not self.syncing_switches:
            self.set_demo(widget.get_active())

    def set_demo(self, demo, *, animate=True):
        if self.demo == demo:
            return
        self.demo = demo
        self.syncing_switches = True
        self.demo_switch.set_active(demo)
        self.syncing_switches = False
        self.routing.set_active(not demo and self.multipoint_ready)
        state_class(self.root, "preview", demo)
        self.live_bar.set_visible(not demo)
        self.bluetooth_hint.set_visible(not demo)
        for ring, channel in ((self.left_ring, 1), (self.right_ring, 2), (self.case_ring, 0)):
            ring.set_interactive((lambda channel=channel: self._motion(channel)) if demo else None)
        self._clear_near()
        self._reset_telemetry()
        self.mode_bar.cancel()
        if not demo and not self.backend_started:
            self.backend_started = True
            self.backend.start()
        self.backend.set_active(not demo)
        if demo:
            self._draw_demo(animate=animate)
        else:
            self.scene.pose(False, True, True, False, animate=False)
            self._render()

    # -- toast ---------------------------------------------------------------------
    def _toast_state(self):
        """The single most useful message for this moment, or None."""
        if self.demo:
            return None
        if self.mode_failed and self.control == 'ready' and self.pending_mode is not None:
            return ('mode', f'{MODE_LABELS[self.pending_mode]} not confirmed', 'Retry',
                    lambda: self._set_mode(self.pending_mode))
        if self.connection_message:
            return ('message', self.connection_message, None, None)
        if not self.available:
            return ('bluetooth', 'Waiting for Bluetooth', None, None)
        if not self.powered:
            return ('bluetooth', 'Bluetooth is off', 'Settings', self._open_bluetooth_settings)
        if not self.selected:
            return ('bluetooth', 'Pair your AirPods to begin', 'Settings', self._open_bluetooth_settings)
        if self.routing.enabled and not self.multipoint_ready:
            return ('setup', 'Automatic switching needs setup', 'Set up', lambda: self._setup_routing(None))
        if (self.control == 'ready' and self.powered and not self.selected.audio_connected
                and self.action is None):
            return ('audio', 'Audio is not connected', 'Connect', lambda: self._connect_audio_clicked(None))
        return None

    def _render_toast(self):
        state = self._toast_state()
        key = state[:2] if state else None
        if state and key == self.toast_dismissed:
            state = None
        if not state:
            self.toast.set_reveal_child(False)
            self.toast_action = None
            if key is None:
                self.toast_dismissed = None
            return
        _, text, action, callback = state
        self.toast_label.set_text(text)
        self.toast_label.set_tooltip_text(text)
        self.toast_action = callback
        self.toast_button.set_visible(bool(action))
        if action:
            set_button(self.toast_button, self.toast_button_title, action)
        self.toast_key = key
        self.toast.set_reveal_child(True)

    def _toast_clicked(self, widget):
        if self.toast_action:
            self.toast_action()

    def _dismiss_toast(self, widget):
        self.toast_dismissed = self.toast_key
        self.toast.set_reveal_child(False)

    def _open_bluetooth_settings(self):
        for tool in ("cosmic-settings", "gnome-control-center"):
            if (settings := shutil.which(tool)):
                subprocess.Popen([settings, "bluetooth"])
                return
        self.connection_message = "Pair your AirPods in the desktop Bluetooth settings."
        self._render()

    # -- behaviour (unchanged from the previous interface) ---------------------
    def _notify_low_battery(self, levels):
        application = Gio.Application.get_default()
        if application is None:
            return
        notification = Gio.Notification.new("AirPods battery low")
        notification.set_body(f"{levels} remaining")
        notification.set_icon(Gio.ThemedIcon.new("battery-caution-symbolic"))
        application.send_notification("low-battery", notification)

    def _background_changed(self, widget, spec):
        try:
            desktop.set_runs_in_background(widget.get_active())
        except OSError:
            self._background_report(error=True)
            return
        self._background_report()

    def _setup_routing(self, widget):
        if self.setup_process:
            return
        dialog = Gtk.MessageDialog(transient_for=self.root.get_toplevel(), modal=True,
            message_type=Gtk.MessageType.QUESTION, buttons=Gtk.ButtonsType.NONE,
            text='Set up automatic switching')
        dialog.format_secondary_text('The Bluetooth identity will be updated for Apple compatibility. Your current settings will be backed up. '
            'Bluetooth will restart and connected devices will briefly disconnect. Your administrator password is required.')
        dialog.add_buttons('Cancel', Gtk.ResponseType.CANCEL, 'Set up', Gtk.ResponseType.OK)
        answer = dialog.run()
        dialog.destroy()
        if answer != Gtk.ResponseType.OK:
            return
        script = str(Path(__file__).with_name('system_setup.py'))
        try:
            process = Gio.Subprocess.new(['pkexec', '/usr/bin/python3', script],
                Gio.SubprocessFlags.STDOUT_SILENCE | Gio.SubprocessFlags.STDERR_PIPE)
        except GLib.Error:
            self.routing_hint.set_text('Could not start setup · pkexec is required')
            return
        self.setup_process = process
        self.routing_setup.set_sensitive(False)
        self.routing_hint.set_text('Waiting for administrator approval…')
        def finished(process, result):
            try:
                process.communicate_utf8_finish(result)
                success = process.get_successful()
            except GLib.Error:
                success = False
            self.setup_process = None
            if self.closed:
                return
            self.routing_setup.set_sensitive(True)
            self.multipoint_ready = success and multipoint_configured()
            if self.multipoint_ready:
                self.routing.set_active(not self.demo)
            else:
                self.routing_hint.set_text('Setup incomplete · please try again')
        process.communicate_utf8_async(None, None, finished)

    def _draw_demo(self, *, animate=True):
        self.scene.pose(*self.demo_pose, charging=self.demo_telemetry.case.charging, animate=animate)
        self._render()

    def _motion(self, channel):
        if not self.demo:
            return
        self.demo_pose[channel] = not self.demo_pose[channel]
        if channel:
            self.demo_pose[0] = True
        self.demo_telemetry = replace(self.demo_telemetry,
                                      left=replace(self.demo_telemetry.left, in_case=self.demo_pose[1],
                                                   charging=self.demo_pose[1]),
                                      right=replace(self.demo_telemetry.right, in_case=self.demo_pose[2],
                                                    charging=self.demo_pose[2]))
        self._draw_demo()

    def _devices(self, available, powered, devices, selected):
        self.available, self.powered, self.devices = available, powered, devices
        old = self.selected
        self.selected = next((device for device in devices if device.path == selected), None)
        if (old.path if old else None) != selected:
            self.connection_message = ""
            self._clear_near()
            self._reset_telemetry()
            if not self.demo:
                self.scene.pose(False, True, True, False, animate=False)
        keys = [(device.path, device.name) for device in devices]
        self.syncing_picker = True
        if keys != self.device_keys:
            self.picker.remove_all()
            for path, name in keys:
                self.picker.append(path, name)
            self.device_keys = keys
        if selected:
            self.picker.set_active_id(selected)
        self.syncing_picker = False
        self.picker.set_visible(len(keys) > 1)
        self._render()

    def _select(self, picker):
        if not self.syncing_picker and picker.get_active_id():
            self.backend.select(picker.get_active_id())

    def _scan_changed(self, widget, spec):
        self.backend.set_lid_detection(widget.get_active())
        if not widget.get_active():
            self._clear_near()
            self.ble_lid = None
            if self.control != "ready":
                self.scene.pose(False, True, True, False)
            self._render()

    def _connect_audio_clicked(self, widget):
        if self.demo or self.action or not self.selected or self.control != "ready":
            return
        path = self.selected.path
        self.action = (path, True)
        self.connection_message = ""
        self._render()
        def finished(error):
            self.action = None
            if error and self.selected and self.selected.path == path and not self.selected.audio_connected:
                self.connection_message = "Could not connect AirPods audio."
            self._render()
        self.backend.connect_audio(path, finished)

    def _connect_clicked(self, widget):
        if self.demo or self.action:
            return
        if not self.powered or self.selected is None:
            settings = shutil.which("cosmic-settings")
            if settings:
                subprocess.Popen([settings, "bluetooth"])
            elif (settings := shutil.which("gnome-control-center")):
                subprocess.Popen([settings, "bluetooth"])
            else:
                self.connection_message = "Pair your AirPods in the desktop Bluetooth settings."
                self._render()
            return
        device = self.selected
        connect = not (device.connected or self.control == "ready")
        self.routing.hold(not connect)
        self.action = (device.path, connect)
        self.connection_message = ""
        self._render()

        def finished(error):
            self.action = None
            if self.selected and self.selected.path == device.path and error:
                name = Gio.DBusError.get_remote_error(error) or ""
                if not name.endswith(("AlreadyConnected", "NotConnected")):
                    self.connection_message = "Could not change the Bluetooth connection. Check your AirPods."
            self._render()

        self.backend.change_connection(device.path, connect, finished, manual=True)

    def _reset_telemetry(self):
        self._clear_mode_request()
        self.control = "reset"
        self.telemetry = Telemetry()
        self.lid_known = False
        self.ble_lid = None
        self.last_pod_positions[:] = [None, None]
        self.mode_message = ""

    def _control(self, kind, value):
        if self.demo:
            return
        if kind == 'mode':
            self.telemetry = replace(self.telemetry, mode=value)
            if self.pending_mode == value:
                self._clear_mode_request()
                self.mode_message = ''
            self._render()
            return
        if kind == "telemetry":
            self.telemetry = value
            self.low_battery.update(value)
            removed = False
            for index, position in enumerate((value.left.in_case, value.right.in_case)):
                if position is not None:
                    removed |= self.last_pod_positions[index] is True and position is False
                    self.last_pod_positions[index] = position
            lid = self.ble_lid
            if removed:
                self.ble_lid = None
                lid = True
            if lid is not None:
                self.lid_known = True
            self.scene.pose(lid, value.left.in_case, value.right.in_case, value.case.charging)
        elif kind == "ready":
            if self.near and self.selected and self.near[0] == self.selected.path:
                self.ble_lid = self.near[2]
                self.lid_known = True
            self._clear_near()
            self.scene.pose(lid=self.ble_lid)
            self.control = "ready"
        else:
            self._reset_telemetry()
            self.control = kind
            if not self.near:
                self.scene.pose(charging=False)
        self._render()

    def _advertisement(self, path, reading):
        if self.demo:
            return
        matched = self.selected is not None and self.selected.path == path
        if self.control == "ready":
            if matched and reading.lid_open is not None:
                self.ble_lid = reading.lid_open
                self.lid_known = True
                self.scene.pose(lid=reading.lid_open,
                    left=True if reading.telemetry.left.charging else None,
                    right=True if reading.telemetry.right.charging else None)
                self._render()
            return
        if matched:
            self.scene.pose(left=reading.telemetry.left.in_case, right=reading.telemetry.right.in_case)
        if self.near and self.near[0] != path:
            if not matched:
                return
            self._clear_near()
        if self.near is None and not reading.open_candidate and not (matched and reading.lid_open is not None):
            return
        fresh = self.near is None
        previous_lid = self.near[2] if self.near else True
        lid = previous_lid if reading.lid_open is None else reading.lid_open
        self.near = (path, reading.telemetry, lid)
        if self.near_timeout:
            GLib.source_remove(self.near_timeout)
        self.near_timeout = GLib.timeout_add_seconds(12, self._expire_near)
        self.scene.pose(lid=lid, left=True if fresh and not matched else None,
                        right=True if fresh and not matched else None,
                        charging=reading.telemetry.case.charging)
        self._render()

    def _clear_near(self):
        if self.near_timeout:
            GLib.source_remove(self.near_timeout)
            self.near_timeout = 0
        self.near = None

    def _expire_near(self):
        self.near_timeout = 0
        matched = bool(self.near and self.selected and self.near[0] == self.selected.path)
        self._clear_near()
        if matched:
            # Missing radio reports do not mean that the lid closed or that
            # an earbud returned. Keep the last observed physical pose.
            self.scene.pose(charging=False)
        else:
            self.scene.pose(False, True, True, False)
        self._render()
        return GLib.SOURCE_REMOVE

    def _set_mode(self, mode):
        if mode is None:
            return
        if self.demo:
            self.demo_telemetry = replace(self.demo_telemetry, mode=mode)
        elif (self.control == "ready" and (self.pending_mode is not None or self.telemetry.mode != mode)
              and (mode != Mode.OFF or self.telemetry.allow_off is True)):
            self._clear_mode_request()
            if self.backend.send_mode(mode):
                self.pending_mode = mode
                self.mode_attempts = 1
                self.mode_message = "Waiting for AirPods…"
                self.mode_timeout = GLib.timeout_add(1500, self._mode_expired)
            else:
                self.mode_message = "AirPods controls are unavailable."
        self._render()

    def _clear_mode_request(self):
        if self.mode_timeout:
            GLib.source_remove(self.mode_timeout)
            self.mode_timeout = 0
        self.pending_mode = None
        self.mode_attempts = 0
        self.mode_failed = False

    def _mode_expired(self):
        self.mode_timeout = 0
        if self.pending_mode is None:
            return GLib.SOURCE_REMOVE
        if self.control == 'ready' and self.mode_attempts < 3:
            self.mode_attempts += 1
            self.backend.send_mode(self.pending_mode)
            self.backend.refresh_notifications()
            self.mode_timeout = GLib.timeout_add(1500, self._mode_expired)
            self.mode_message = 'Checking the mode again…'
        else:
            self.mode_failed = True
            self.mode_message = f'{MODE_LABELS[self.pending_mode]} not confirmed'
            self.mode_bar.failed()
        self._render()
        return GLib.SOURCE_REMOVE

    # -- rendering ---------------------------------------------------------------
    def _render(self):
        if self.demo is None:
            return
        approximate = not self.demo and self.near is not None and self.control != "ready"
        telemetry = self.demo_telemetry if self.demo else self.near[1] if approximate else self.telemetry
        if self.demo:
            title, status = "AirPods Pro 3", "Preview"
            lid, left, right = self.demo_pose
            self.case_ring.set_tooltip_text("Open or close the case")
            self.left_ring.set_tooltip_text("Take out or return the left earbud")
            self.right_ring.set_tooltip_text("Take out or return the right earbud")
        elif approximate:
            title, status = "Nearby AirPods", "Nearby"
        else:
            title = self.selected.name if self.selected else "AirPods"
            status = ("Connected" if self.control == "ready" else
                      "Connecting…" if self.control in ("connecting", "reconnecting") or self.action else
                      "Bluetooth off" if self.available and not self.powered else
                      "Not connected")
        self.header.set_title(title)
        self.header.set_subtitle(status)
        state_class(self.header, "live", self.control == "ready" or approximate or bool(self.demo))
        for ring, part in zip(self.battery_rows, (telemetry.left, telemetry.right, telemetry.case)):
            ring.update(part, approximate)

        live = self.demo or self.control == "ready"
        modes = MODE_ORDER if self.demo or telemetry.allow_off is True or telemetry.mode == Mode.OFF else MODE_ORDER[1:]
        self.mode_bar.sync(modes, telemetry.mode, self.pending_mode, live)
        self.glow.set_mode(self.pending_mode or telemetry.mode, connected=bool(live))
        self._render_connection()
        self._render_toast()

    def _render_connection(self):
        if self.connection_message:
            message = self.connection_message
        elif not self.available:
            message = "Waiting for Bluetooth"
        elif not self.powered:
            message = "Bluetooth is off"
        elif self.action:
            message = "Connecting…" if self.action[1] else "Disconnecting…"
        elif not self.selected:
            message = "No paired AirPods found"
        elif self.control == "connecting":
            message = "Connecting to AirPods controls…"
        elif self.control == "reconnecting":
            message = "Connecting automatically…"
        else:
            message = self.selected.name
        self.bluetooth_hint.set_text(message)
        self.bluetooth_hint.set_tooltip_text(message)
        self.audio_button.set_visible(bool(self.powered and self.selected and self.control == "ready"
                                           and not self.selected.audio_connected))
        self.audio_button.set_sensitive(self.action is None)
        action = ("Disconnect" if self.selected.connected or self.control == "ready" else "Connect") if self.powered and self.selected else "Bluetooth Settings"
        set_button(self.connect_button, self.connect_title, action)
        self.connect_button.set_sensitive(self.action is None)
        self.scan_switch.set_sensitive(self.powered)

    def close(self):
        self.closed = True
        if self.layout_source:
            GLib.source_remove(self.layout_source)
            self.layout_source = 0
        self.routing.close()
        self.backend.close()
        self._clear_near()
        self._clear_mode_request()
        self.mode_bar.cancel()


def _theme_is_dark():
    window, probe = Gtk.OffscreenWindow(), Gtk.Label()
    window.add(probe)
    color = probe.get_style_context().get_color(Gtk.StateFlags.NORMAL)
    window.destroy()
    return (color.red + color.green + color.blue) / 3 > .5


def load_style():
    fonts.register()
    # Stemlight is a dark app; native widgets (switches, popovers) follow suit.
    settings = Gtk.Settings.get_default()
    settings.set_property("gtk-application-prefer-dark-theme", True)
    if not _theme_is_dark():
        # The desktop theme has no dark variant (or is missing): use GTK's own.
        installed = any((Path(root) / "adw-gtk3-dark").is_dir() for root in
                        (Path.home() / ".local/share/themes", Path.home() / ".themes", "/usr/share/themes"))
        settings.set_property("gtk-theme-name", "adw-gtk3-dark" if installed else "Adwaita")
    provider = Gtk.CssProvider()
    provider.load_from_path(str(Path(__file__).with_name("style.css")))
    Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), provider,
                                             Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


class Application(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=desktop.APP_ID,
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.initial_demo = False
        self.panel = None
        self.window = None
        self.held = False

    def do_startup(self):
        Gtk.Application.do_startup(self)
        try:
            desktop.migrate_login_item()
        except OSError:
            pass
        quit_action = Gio.SimpleAction.new("quit", None)
        quit_action.connect("activate", lambda *_: self.shutdown_panel())
        self.add_action(quit_action)
        self.set_accels_for_action("app.quit", ["<Control>q"])

    def do_command_line(self, command_line):
        arguments = command_line.get_arguments()
        if "--quit" in arguments:
            self.shutdown_panel()
            return 0
        demo = "--demo" in arguments
        if self.panel is not None:
            self.panel.set_demo(demo)
        self.initial_demo = demo
        if "--background" in arguments:
            # Login start: run the backend without opening a window.
            self._build_window()
            if not self.window.get_visible():
                self._hold()
            return 0
        self.activate()
        return 0

    def _build_window(self):
        if self.panel is not None:
            return
        GLib.set_application_name("Stemlight")
        load_style()
        self.panel = Panel(self.initial_demo)
        self.window = Gtk.ApplicationWindow(application=self, title="Stemlight")
        self.window.set_default_size(520, 760)
        self.window.set_size_request(360, 600)
        self.window.set_titlebar(self.panel.header)
        self.window.set_icon_from_file(str(ICONS / "stemlight.svg"))
        self.window.add(self.panel.root)
        self.window.connect("delete-event", self._delete)
        self.window.connect("destroy", self._closed)
        self.panel.root.show_all()

    def do_activate(self):
        self._build_window()
        if self.held:
            self.held = False
            self.release()
        self.window.present()

    def _hold(self):
        if not self.held:
            self.held = True
            self.hold()

    def _delete(self, window, event):
        if self.panel and desktop.runs_in_background():
            window.hide()
            self._hold()
            return True
        return False

    def shutdown_panel(self):
        if self.window is not None:
            self.window.destroy()
        if self.held:
            self.held = False
            self.release()
        self.quit()

    def _closed(self, widget):
        if self.panel is not None:
            self.panel.close()
        self.panel = None
        self.window = None
