"""FreePods desktop controls and hardware-independent preview."""

import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

from gi.repository import Gdk, Gio, GLib, Gtk, Pango

from . import desktop
from .battery import LowBatteryWatch
from .bluetooth import Bluetooth
from .protocol import Mode, Part, Telemetry
from .scene import Motion, ProductScene
from .routing import AutomaticRouting
from .system_setup import multipoint_configured

ICONS = Path(__file__).with_name("assets") / "icons"
MODE_NAMES = {Mode.CANCEL: "Noise cancellation", Mode.TRANSPARENT: "Transparency",
              Mode.ADAPTIVE: "Adaptive", Mode.OFF: "Off"}
MODE_LABELS = {**MODE_NAMES, Mode.CANCEL: "ANC"}
MODE_ORDER = (Mode.OFF, Mode.TRANSPARENT, Mode.ADAPTIVE, Mode.CANCEL)
MODE_ICONS = {Mode.OFF: "mode-off", Mode.TRANSPARENT: "mode-transparent",
              Mode.ADAPTIVE: "mode-adaptive", Mode.CANCEL: "mode-cancel"}
DEMO = Telemetry(Part(84, True, True), Part(78, False, False), Part(63), Mode.CANCEL, True)


def label(text="", css=None):
    widget = Gtk.Label(label=text, xalign=0)
    if css:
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


def icon(name):
    image = Gtk.Image.new_from_icon_name(name, Gtk.IconSize.MENU)
    image.set_pixel_size(16)
    return image


def asset_icon(name, size=20):
    image = Gtk.Image.new_from_gicon(Gio.FileIcon.new(Gio.File.new_for_path(str(ICONS / f"{name}.svg"))),
                                    Gtk.IconSize.MENU)
    image.set_pixel_size(size)
    return image


def button(text, callback, glyph=None):
    widget = Gtk.Button()
    content = box(spacing=7)
    content.set_halign(Gtk.Align.CENTER)
    if glyph:
        content.pack_start(icon(glyph), False, False, 0)
    title = label(text)
    content.pack_start(title, False, False, 0)
    widget.add(content)
    widget.get_accessible().set_name(text)
    widget.connect("clicked", callback)
    return widget, title


def set_button(widget, title, value):
    title.set_text(value)
    widget.get_accessible().set_name(value)


class BatteryRow:
    def __init__(self, title, glyph):
        self.widget = styled(box(spacing=8), "battery-row")
        main = box(True, 5)
        top = box(spacing=7)
        top.pack_start(asset_icon(glyph, 18), False, False, 0)
        top.pack_start(label(title, "part-name"), True, True, 0)
        self.power = asset_icon("charge", 16)
        self.power.set_no_show_all(True)
        self.power.set_tooltip_text("Charging")
        top.pack_end(self.power, False, False, 0)
        self.level = label("—", "part-level")
        self.readout = Gtk.Stack(transition_duration=180)
        self.readout.add(self.level)
        self.next_level = label("—", "part-level")
        self.readout.add(self.next_level)
        self.readout.show_all()
        self.last_value = None
        main.pack_start(top, False, False, 0)
        main.pack_start(self.readout, False, False, 0)
        self.bar = Gtk.ProgressBar()
        self.bar.get_accessible().set_name(f"{title} battery level")
        main.pack_start(self.bar, False, False, 0)
        self.widget.pack_start(main, True, True, 0)

    def show(self, part, approximate=False):
        value = part.level
        text = "—" if value is None else f"{'≈' if approximate else ''}{value}%"
        if text != self.level.get_text():
            motion = Gtk.StackTransitionType.NONE
            if value is not None and self.last_value is not None and self.readout.get_mapped():
                motion = (Gtk.StackTransitionType.SLIDE_UP if value > self.last_value
                          else Gtk.StackTransitionType.SLIDE_DOWN)
            self.readout.set_transition_type(motion)
            self.next_level.set_text(text)
            self.readout.set_visible_child(self.next_level)
            self.level, self.next_level = self.next_level, self.level
            self.readout.get_accessible().set_name(text)
        self.last_value = value
        self.bar.set_fraction(0 if value is None else value / 100)
        state_class(self.bar, "low", value is not None and value <= 20)
        self.power.set_visible(part.charging)


class ListeningBar(Gtk.Scale):
    """Continuous pointer tracking with a single mode request at release."""
    def __init__(self, on_mode):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL)
        styled(self, "listening-bar")
        self.set_draw_value(False)
        self.set_has_origin(False)
        self.set_round_digits(-1)
        self.set_hexpand(True)
        self.get_accessible().set_name("Listening mode")
        self.on_mode = on_mode
        self.modes = ()
        self.dragging = False
        self.syncing = False
        self.commit_source = 0
        self.desired_index = None
        self.glide = Motion(0, 0)
        self.glide_tick = None
        self.initialised = False
        self.pointer_target = None
        self.add_events(Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK)
        self.connect("button-press-event", self._press)
        self.connect("motion-notify-event", self._motion)
        self.connect("button-release-event", self._release)
        self.connect("grab-broken-event", self._release)
        self.connect("value-changed", self._changed)
        self.connect("change-value", self._change_value)
        self.connect("unmap", lambda _: self.cancel())
        self.get_settings().connect("notify::gtk-enable-animations", self._animation_preference)

    @property
    def target_value(self):
        return self.glide.target if self.glide_tick is not None else self.get_value()

    def sync(self, modes, confirmed, pending, enabled):
        changed = modes != self.modes
        if changed or not enabled:
            self.cancel()
        if changed:
            self.syncing = True
            self.modes = modes
            self.set_range(0, len(modes) - 1)
            self.set_increments(1, 1)
            self.clear_marks()
            for index in range(len(modes)):
                self.add_mark(index, Gtk.PositionType.BOTTOM, None)
            self.syncing = False
        position = pending or confirmed
        if not self.dragging and not self.commit_source:
            self._animate_to(modes.index(position) if position in modes else 0,
                             animate=self.initialised and not changed and enabled)
        self.initialised = True
        state_class(self, "mode-unknown", position is None)
        state_class(self, "mode-pending", pending is not None)
        self.set_sensitive(enabled)
        self.get_accessible().set_description(MODE_NAMES.get(position, "Waiting for mode information"))

    def _set_visual(self, value):
        self.syncing = True
        self.set_value(value)
        self.syncing = False

    def _stop_glide(self):
        if self.glide_tick is not None:
            self.remove_tick_callback(self.glide_tick)
            self.glide_tick = None

    def _animate_to(self, value, animate=True):
        value = max(0, min(len(self.modes) - 1, value))
        if self.glide_tick is not None and self.glide.target == value:
            return
        self._stop_glide()
        if not animate or not self.get_mapped() or not self.get_settings().get_property("gtk-enable-animations"):
            self.glide.snap(value)
            self._set_visual(value)
            return
        if abs(value - self.get_value()) < .001:
            self.glide.snap(value)
            self._set_visual(value)
            return
        self.glide.snap(self.get_value())
        self.glide.move(value, GLib.get_monotonic_time() / 1_000_000, .24)
        self.glide_tick = self.add_tick_callback(self._frame)

    def _frame(self, widget, clock):
        now = GLib.get_monotonic_time() / 1_000_000
        self._set_visual(self.glide.sample(now))
        if self.glide.done(now):
            self.glide_tick = None
            return False
        return True

    def _animation_preference(self, settings, spec):
        if not settings.get_property("gtk-enable-animations"):
            target = self.target_value
            self._stop_glide()
            self.glide.snap(target)
            self._set_visual(target)

    def cancel(self):
        self.dragging = False
        self.pointer_target = None
        self.desired_index = None
        if self.has_grab():
            self.grab_remove()
        target = self.target_value
        self._stop_glide()
        self._set_visual(target)
        self._cancel_commit()

    def _cancel_commit(self):
        if self.commit_source:
            GLib.source_remove(self.commit_source)
            self.commit_source = 0

    def _pointer_value(self, x):
        area = self.get_range_rect()
        start, end = self.get_slider_range()
        half = (end - start) / 2
        width = max(1, area.width - 2 * half)
        return max(0, min(len(self.modes) - 1, (x - area.x - half) / width * (len(self.modes) - 1)))

    def _press(self, widget, event):
        if event.button != 1:
            return False
        self._cancel_commit()
        self.desired_index = None
        self.dragging = True
        self.grab_focus()
        if hasattr(event, 'x'):
            self.grab_add()
            self.pointer_target = self._pointer_value(event.x)
            self._animate_to(self.pointer_target)
        return True

    def _motion(self, widget, event):
        if not self.dragging:
            return False
        self._stop_glide()
        self.pointer_target = self._pointer_value(event.x)
        self._set_visual(self.pointer_target)
        return True

    def _release(self, widget, event):
        if not self.dragging:
            return False
        self.dragging = False
        if self.has_grab():
            self.grab_remove()
        self.desired_index = round(self.pointer_target if self.pointer_target is not None else self.get_value())
        self.pointer_target = None
        self._cancel_commit()
        self.commit_source = GLib.idle_add(self._commit)
        return True

    def _changed(self, widget):
        if not self.syncing and not self.dragging:
            self._cancel_commit()
            self.desired_index = round(self.get_value())
            self.commit_source = GLib.timeout_add(110, self._commit)

    def _change_value(self, widget, scroll, value):
        if self.syncing or not self.modes:
            return False
        forward = (Gtk.ScrollType.STEP_FORWARD, Gtk.ScrollType.STEP_RIGHT, Gtk.ScrollType.STEP_DOWN,
                   Gtk.ScrollType.PAGE_FORWARD, Gtk.ScrollType.PAGE_RIGHT, Gtk.ScrollType.PAGE_DOWN)
        backward = (Gtk.ScrollType.STEP_BACKWARD, Gtk.ScrollType.STEP_LEFT, Gtk.ScrollType.STEP_UP,
                    Gtk.ScrollType.PAGE_BACKWARD, Gtk.ScrollType.PAGE_LEFT, Gtk.ScrollType.PAGE_UP)
        base = self.desired_index if self.desired_index is not None else round(self.target_value)
        target = base + 1 if scroll in forward else base - 1 if scroll in backward else round(value)
        self.desired_index = max(0, min(len(self.modes) - 1, target))
        self._animate_to(self.desired_index)
        self._cancel_commit()
        self.commit_source = GLib.timeout_add(110, self._commit)
        return True

    def select(self, mode):
        if self.get_sensitive() and mode in self.modes:
            self._cancel_commit()
            self._stop_glide()
            self.dragging = False
            self.pointer_target = None
            if self.has_grab():
                self.grab_remove()
            self.desired_index = self.modes.index(mode)
            self._commit()

    def _commit(self):
        self.commit_source = 0
        if self.get_sensitive() and self.modes:
            index = self.desired_index if self.desired_index is not None else round(self.get_value())
            self.desired_index = None
            self._animate_to(index)
            self.on_mode(self.modes[index])
        return GLib.SOURCE_REMOVE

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
        self.low_battery = LowBatteryWatch(self._notify_low_battery)
        self.backend = Bluetooth(self._devices, self._control, self._advertisement)
        self.backend_started = False
        self.closed = False
        self.multipoint_ready = multipoint_configured()
        self.setup_process = None
        self._build()
        self.routing = AutomaticRouting(self.backend, self._routing_report)
        self.routing_switch.set_active(self.routing.enabled)
        self.set_demo(demo, animate=False)

    def _build(self):
        self.root = styled(box(True), "freepods")
        self.header = self._build_header()
        self.scroll = Gtk.ScrolledWindow()
        self.scroll.set_policy(Gtk.PolicyType.EXTERNAL, Gtk.PolicyType.AUTOMATIC)
        self.root.pack_start(self.scroll, True, True, 0)
        self.columns = styled(box(True, 24), "workspace")
        self.scroll.add(self.columns)

        self.product_column = self._build_sleeve()
        self.product_column.set_hexpand(True)
        self.columns.pack_start(self.product_column, True, True, 0)

        self.controls = styled(box(True, 0), "controls")
        self.controls.set_valign(Gtk.Align.START)
        self.controls.set_hexpand(False)
        self.controls.pack_start(self._build_modes(), False, False, 0)
        self.controls.pack_start(self._build_batteries(), False, False, 0)
        self.controls.pack_start(self._build_routing(), False, False, 0)
        self.controls.pack_start(self._build_background(), False, False, 0)
        self.live_bar = self._build_connection()
        self.controls.pack_start(self.live_bar, False, False, 0)
        self.columns.pack_start(self.controls, False, True, 0)
        self.layout_width = 0
        self.layout_source = 0
        self.scroll.connect("size-allocate", self._schedule_layout)

    def _build_header(self):
        header = styled(Gtk.HeaderBar(), "panel-header")
        header.set_show_close_button(True)
        header.set_decoration_layout(":minimize,maximize,close")
        header.set_has_subtitle(False)
        brand = box(spacing=9)
        brand.set_tooltip_text("FreePods")
        brand.pack_start(asset_icon("freepods", 25), False, False, 0)
        brand.pack_start(label("FreePods", "brand-title"), False, False, 0)
        header.pack_start(brand)
        view = styled(box(), "view-switch")
        self.live_button, _ = button("Live", lambda _: self.set_demo(False))
        self.demo_button, _ = button("Preview", lambda _: self.set_demo(True))
        for control in (self.live_button, self.demo_button):
            view.pack_start(control, False, False, 0)
        header.set_custom_title(view)
        header.show_all()
        return header

    def _build_sleeve(self):
        sleeve = styled(Gtk.EventBox(), "sleeve")
        page = box(True)
        sleeve.add(page)
        self.product = styled(label("AirPods Pro 3"), "product-title")
        self.product.set_line_wrap(True)
        self.product.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.product.set_lines(2)
        self.product.set_ellipsize(Pango.EllipsizeMode.END)
        self.product.set_max_width_chars(18)
        page.pack_start(self.product, False, False, 0)
        self.scene = ProductScene()
        page.pack_start(self.scene, True, True, 0)

        caption = styled(box(spacing=10), "caption")
        self.status_pill = styled(box(spacing=7), "connection-status")
        dot = styled(Gtk.Box(valign=Gtk.Align.CENTER), "status-dot")
        self.status_pill.pack_start(dot, False, False, 0)
        self.status = label("", "status-text")
        self.status_pill.pack_start(self.status, False, False, 0)
        caption.pack_start(self.status_pill, False, False, 0)
        self.pose_hint = label("", "pose-text")
        self.pose_hint.set_xalign(1)
        self.pose_hint.set_ellipsize(Pango.EllipsizeMode.END)
        caption.pack_end(self.pose_hint, True, True, 0)
        page.pack_start(caption, False, False, 0)

        section = box(True)
        section.pack_start(sleeve, True, True, 0)
        self.motion_bar = styled(box(spacing=7), "motion-bar")
        self.lid_button, self.lid_title = button("Close case", lambda _: self._motion(0))
        self.left_button, self.left_title = button("Remove left", lambda _: self._motion(1))
        self.right_button, self.right_title = button("Return right", lambda _: self._motion(2))
        for control in (self.lid_button, self.left_button, self.right_button):
            self.motion_bar.pack_start(control, False, False, 0)
        section.pack_start(self.motion_bar, False, False, 0)
        self.motion_bar.show_all()
        self.motion_bar.set_no_show_all(True)
        return section

    def _build_batteries(self):
        section = styled(box(True, 10), "battery-section")
        section.pack_start(label("Battery", "section-title"), False, False, 0)
        strip = styled(box(spacing=18), "battery-strip")
        strip.set_homogeneous(True)
        self.battery_rows = [BatteryRow(title, glyph) for title, glyph in
                             (("Left bud", "left"), ("Right bud", "right"), ("Case", "case"))]
        for row in self.battery_rows:
            strip.pack_start(row.widget, True, True, 0)
        section.pack_start(strip, False, False, 0)
        return section

    def _build_modes(self):
        section = styled(box(True, 0), "mode-section")
        section.pack_start(label("Listening mode", "section-title"), False, False, 0)
        self.mode_options = styled(box(True), "mode-options")
        self.mode_buttons = {}
        self.syncing_mode_options = False
        descriptions = {Mode.OFF: "Standard playback", Mode.TRANSPARENT: "Hear your surroundings",
                        Mode.ADAPTIVE: "Adjust to ambient sound", Mode.CANCEL: "Reduce background noise"}
        for mode in MODE_ORDER:
            option = styled(Gtk.ToggleButton(), "mode-option")
            row = box(spacing=12)
            row.pack_start(asset_icon(MODE_ICONS[mode], 34), False, False, 0)
            words = box(True, 2)
            words.pack_start(label(MODE_NAMES[mode], "option-name"), False, False, 0)
            words.pack_start(label(descriptions[mode], "option-help"), False, False, 0)
            row.pack_start(words, True, True, 0)
            indicator = styled(Gtk.Box(valign=Gtk.Align.CENTER), "selection-dot")
            row.pack_end(indicator, False, False, 0)
            option.add(row)
            option.get_accessible().set_name(MODE_NAMES[mode])
            option.get_accessible().set_description(descriptions[mode])
            option.connect("clicked", self._choose_mode, mode)
            option.connect("key-press-event", self._mode_key, mode)
            option.show_all()
            option.set_no_show_all(True)
            self.mode_buttons[mode] = option
            self.mode_options.pack_start(option, False, False, 0)
        section.pack_start(self.mode_options, False, False, 0)
        self.mode_bar = ListeningBar(self._set_mode)
        section.pack_start(self.mode_bar, False, False, 0)
        feedback = box(spacing=7)
        self.mode_hint = label("", "mode-value")
        self.mode_hint.set_line_wrap(True)
        self.mode_hint.set_max_width_chars(32)
        feedback.pack_start(self.mode_hint, True, True, 0)
        self.mode_retry, _ = button("Retry", lambda _: self._set_mode(self.pending_mode))
        self.mode_retry.show_all()
        self.mode_retry.set_no_show_all(True)
        feedback.pack_end(self.mode_retry, False, False, 0)
        section.pack_start(feedback, False, False, 0)
        self.mode_feedback = feedback
        feedback.show_all()
        feedback.set_no_show_all(True)
        return section

    def _build_routing(self):
        section = styled(box(True, 5), "setting-section")
        line = box(spacing=8)
        line.pack_start(label("Automatic switching", "setting-title"), True, True, 0)
        self.routing_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.routing_switch.get_accessible().set_name("Automatic switching between devices")
        self.routing_switch.connect("notify::active", self._routing_changed)
        line.pack_end(self.routing_switch, False, False, 0)
        section.pack_start(line, False, False, 0)
        self.routing_hint = label("", "muted")
        self.routing_hint.set_line_wrap(True)
        self.routing_hint.set_max_width_chars(31)
        section.pack_start(self.routing_hint, False, False, 0)
        self.routing_setup, _ = button("Set up", self._setup_routing)
        self.routing_setup.set_halign(Gtk.Align.START)
        self.routing_setup.show_all()
        self.routing_setup.set_no_show_all(True)
        self.routing_setup.hide()
        section.pack_start(self.routing_setup, False, False, 0)
        return section

    def _build_background(self):
        section = styled(box(True, 5), "setting-section")
        line = box(spacing=8)
        line.pack_start(label("Run in background", "setting-title"), True, True, 0)
        self.background_switch = Gtk.Switch(active=desktop.runs_in_background(), valign=Gtk.Align.CENTER)
        self.background_switch.get_accessible().set_name("Keep running after the window closes and start at login")
        self.background_switch.connect("notify::active", self._background_changed)
        line.pack_end(self.background_switch, False, False, 0)
        section.pack_start(line, False, False, 0)
        self.background_hint = label("", "muted")
        self.background_hint.set_line_wrap(True)
        self.background_hint.set_max_width_chars(31)
        section.pack_start(self.background_hint, False, False, 0)
        self._background_report()
        return section

    def _background_report(self, error=False):
        text = ("Could not update the login item" if error else
                "Battery, low-battery alerts and switching stay active after you close the window. "
                "Starts at login · Ctrl+Q quits" if self.background_switch.get_active() else
                "Closing the window quits FreePods")
        self.background_hint.set_text(text)

    def _background_changed(self, widget, spec):
        try:
            desktop.set_runs_in_background(widget.get_active())
        except OSError:
            self._background_report(error=True)
            return
        self._background_report()

    def _notify_low_battery(self, levels):
        application = Gio.Application.get_default()
        if application is None:
            return
        notification = Gio.Notification.new("AirPods battery low")
        notification.set_body(f"{levels} remaining")
        notification.set_icon(Gio.ThemedIcon.new("battery-caution-symbolic"))
        application.send_notification("low-battery", notification)

    def _build_connection(self):
        section = styled(box(True, 9), "setting-section")
        heading = box(spacing=8)
        heading.pack_start(label("Detect case lid", "setting-title"), True, True, 0)
        self.scan_switch = Gtk.Switch(active=True, valign=Gtk.Align.CENTER)
        self.scan_switch.get_accessible().set_name("Detect case lid over Bluetooth")
        self.scan_switch.connect("notify::active", self._scan_changed)
        heading.pack_end(self.scan_switch, False, False, 0)
        section.pack_start(heading, False, False, 0)
        self.picker = Gtk.ComboBoxText()
        for cell in self.picker.get_cells():
            if isinstance(cell, Gtk.CellRendererText):
                cell.set_properties(ellipsize=Pango.EllipsizeMode.END, max_width_chars=20)
        self.picker.set_no_show_all(True)
        self.picker.get_accessible().set_name("Paired AirPods")
        self.picker.connect("changed", self._select)
        section.pack_start(self.picker, False, False, 0)
        self.bluetooth_hint = label("", "muted")
        self.bluetooth_hint.set_ellipsize(Pango.EllipsizeMode.END)
        section.pack_start(self.bluetooth_hint, False, False, 0)
        actions = styled(box(spacing=6), "connection-actions")
        self.connect_button, self.connect_title = button("Bluetooth settings", self._connect_clicked)
        self.audio_button, _ = button("Connect audio", self._connect_audio_clicked)
        self.audio_button.show_all()
        self.audio_button.set_no_show_all(True)
        actions.pack_start(self.connect_button, False, False, 0)
        actions.pack_start(self.audio_button, False, False, 0)
        section.pack_start(actions, False, False, 0)
        section.show_all()
        section.set_no_show_all(True)
        return section

    def _schedule_layout(self, widget, allocation):
        if self.layout_width == allocation.width:
            return
        self.layout_width = allocation.width
        if not self.layout_source:
            self.layout_source = GLib.idle_add(self._apply_layout)

    def _apply_layout(self):
        # GTK must finish the current allocation before the viewport remeasures
        # the stacked columns, especially when shrinking from a wide window.
        self.layout_source = 0
        wide = self.layout_width >= 780
        orientation = Gtk.Orientation.HORIZONTAL if wide else Gtk.Orientation.VERTICAL
        if self.columns.get_orientation() != orientation:
            self.columns.set_orientation(orientation)
        width = min(385, round(self.layout_width * .35)) if wide else -1
        if self.controls.get_size_request().width != width:
            self.controls.set_size_request(width, -1)
        state_class(self.root, "compact", not wide)
        return GLib.SOURCE_REMOVE

    def _choose_mode(self, widget, mode):
        if not self.syncing_mode_options:
            self.mode_bar.select(mode)

    def _mode_key(self, widget, event, mode):
        modes = self.mode_bar.modes
        if mode not in modes:
            return False
        index = modes.index(mode)
        targets = {Gdk.KEY_Left: index - 1, Gdk.KEY_Right: index + 1,
                   Gdk.KEY_Up: index - 1, Gdk.KEY_Down: index + 1,
                   Gdk.KEY_Home: 0, Gdk.KEY_End: len(modes) - 1}
        if event.keyval not in targets:
            return False
        target = modes[max(0, min(len(modes) - 1, targets[event.keyval]))]
        self.mode_buttons[target].grab_focus()
        if target != mode:
            self.mode_bar.select(target)
        return True

    def _routing_changed(self, widget, spec):
        if not hasattr(self, "routing"):
            return
        self.routing.set_enabled(widget.get_active())

    def _routing_report(self, message):
        setup = bool(not self.demo and hasattr(self, 'routing') and self.routing.enabled and not self.multipoint_ready)
        self.routing_setup.set_visible(setup)
        text = ('Preview only · switching runs in Live mode' if self.demo else
                'Set up switching with your Apple devices' if setup else message)
        self.routing_hint.set_text(text)
        self.routing_hint.set_tooltip_text(text)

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

    def set_demo(self, demo, *, animate=True):
        if self.demo == demo:
            return
        self.demo = demo
        self.routing.set_active(not demo and self.multipoint_ready)
        state_class(self.live_button, "selected-view", not demo)
        state_class(self.demo_button, "selected-view", demo)
        self.motion_bar.set_visible(demo)
        self.live_bar.set_visible(not demo)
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
        self._render()
        return GLib.SOURCE_REMOVE

    def _render(self):
        if self.demo is None:
            return
        approximate = not self.demo and self.near is not None and self.control != "ready"
        telemetry = self.demo_telemetry if self.demo else self.near[1] if approximate else self.telemetry
        if self.demo:
            lid, left, right = self.demo_pose
            title = "AirPods Pro 3"
            status = "Case open" if lid else "Case closed"
            hint = "Both earbuds out" if not left and not right else "Left earbud out" if not left else "Right earbud out" if not right else "Both earbuds in case"
            set_button(self.lid_button, self.lid_title, "Close case" if lid else "Open case")
            set_button(self.left_button, self.left_title, "Remove left" if left else "Return left")
            set_button(self.right_button, self.right_title, "Remove right" if right else "Return right")
        elif approximate:
            title, status = "Nearby AirPods", "BLE"
            hint = "Case open" if self.near[2] else "Case closed"
        else:
            title = self.selected.name if self.selected else "AirPods Pro 3"
            status = ("Connected" if self.control == "ready" else "Connecting" if self.control == "reconnecting" else "Bluetooth connected"
                      if self.selected and self.selected.connected else "Disconnected")
            positions = [f"{name} {'in case' if part.in_case else 'out'}"
                         for name, part in (("Left", telemetry.left), ("Right", telemetry.right))
                         if part.in_case is not None]
            if self.lid_known:
                positions.insert(0, "Case open" if self.scene.lid.target else "Case closed")
            hint = " · ".join(positions) or "Waiting for earbud position"
        self.product.set_text(title)
        self.product.set_tooltip_text(title)
        self.pose_hint.set_text(hint)
        self.pose_hint.set_tooltip_text(hint)
        self.status.set_text(status)
        state_class(self.status_pill, "status-live", self.control == "ready" or approximate)
        state_class(self.status_pill, "status-demo", self.demo)
        for row, part in zip(self.battery_rows, (telemetry.left, telemetry.right, telemetry.case)):
            row.show(part, approximate)
        modes = MODE_ORDER if self.demo or telemetry.allow_off is True or telemetry.mode == Mode.OFF else MODE_ORDER[1:]
        self.mode_bar.sync(modes, telemetry.mode, self.pending_mode,
                           self.demo or self.control == "ready")
        displayed_mode = self.pending_mode or telemetry.mode
        self.syncing_mode_options = True
        for mode, option in self.mode_buttons.items():
            option.set_visible(mode in modes)
            option.set_sensitive(self.demo or self.control == "ready")
            option.set_active(mode == displayed_mode)
            state_class(option, "mode-pending", mode == self.pending_mode)
        self.syncing_mode_options = False
        self.mode_retry.set_visible(not self.demo and self.mode_failed and self.control == 'ready')
        mode_hint = MODE_NAMES[telemetry.mode] if telemetry.mode else "Waiting for mode information"
        if not self.demo:
            if self.mode_message:
                mode_hint = self.mode_message
            elif self.control == "closed":
                mode_hint = "AirPods controls are unavailable."
            elif self.control != "ready":
                mode_hint = "Waiting for AirPods controls."
        self.mode_feedback.set_visible(not self.demo and bool(self.mode_message or self.control != "ready" or not telemetry.mode))
        self.mode_hint.set_text(mode_hint)
        self.mode_hint.set_tooltip_text(mode_hint)
        state_class(self.mode_hint, "pending", self.pending_mode is not None)
        state_class(self.mode_hint, "unknown", not self.demo and self.control != "ready")
        self._render_connection()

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
        action = ("Disconnect" if self.selected.connected or self.control == "ready" else "Connect") if self.powered and self.selected else "Bluetooth settings"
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


def load_style():
    Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", False)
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
        GLib.set_application_name("FreePods")
        load_style()
        self.panel = Panel(self.initial_demo)
        self.window = Gtk.ApplicationWindow(application=self, title="FreePods")
        self.window.set_default_size(980, 660)
        self.window.set_size_request(415, 430)
        self.window.set_titlebar(self.panel.header)
        self.window.set_icon_from_file(str(ICONS / "freepods.svg"))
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
