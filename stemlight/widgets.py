"""Custom-drawn controls for Stemlight' dark interface.

Every animation runs on the widget's frame clock only while something is
moving, snaps when the desktop asks for reduced motion, and stops when the
widget is hidden.
"""

import math

import cairo
import gi

gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango, PangoCairo  # noqa: E402

from . import fonts  # noqa: E402
from .illustration import frame_svg  # noqa: E402
from .scene import ASSETS  # noqa: E402


from .protocol import Mode

WHITE = (1, 1, 1)
GREEN = (0.34, 0.89, 0.54)
YELLOW = (0.97, 0.89, 0.36)
RED = (1.0, 0.48, 0.39)
MODE_TINTS = {
    Mode.OFF: (0.80, 0.80, 0.82),
    Mode.TRANSPARENT: (1.0, 0.75, 0.44),
    Mode.ADAPTIVE: (0.86, 0.54, 0.87),
    Mode.CANCEL: (0.47, 0.68, 0.93),
    None: (0.55, 0.55, 0.60),
}


def ease_out_cubic(t):
    return 1 - (1 - t) ** 3


def ease_in_out_cubic(t):
    return 4 * t * t * t if t < .5 else 1 - (-2 * t + 2) ** 3 / 2


def ease_out_quint(t):
    return 1 - (1 - t) ** 5


def ease_out_back(t, overshoot=1.15):
    t -= 1
    return 1 + (overshoot + 1) * t ** 3 + overshoot * t ** 2


def mix(a, b, amount):
    return tuple(x + (y - x) * amount for x, y in zip(a, b))


def now():
    return GLib.get_monotonic_time() / 1_000_000


def rounded_rect(cr, x, y, width, height, radius):
    radius = min(radius, width / 2, height / 2)
    cr.new_sub_path()
    cr.arc(x + width - radius, y + radius, radius, -math.pi / 2, 0)
    cr.arc(x + width - radius, y + height - radius, radius, 0, math.pi / 2)
    cr.arc(x + radius, y + height - radius, radius, math.pi / 2, math.pi)
    cr.arc(x + radius, y + radius, radius, math.pi, 3 * math.pi / 2)
    cr.close_path()


class Tween:
    """A number easing toward a target; owned and stepped by an Animated widget."""

    def __init__(self, owner, value=0.0, duration=.3, easing=ease_out_cubic):
        self.owner = owner
        self.value = self.origin = self.target = float(value)
        self.duration = duration
        self.easing = easing
        self.starts = 0.0
        self.length = 0.0
        self.running = False
        owner.tweens.append(self)

    def to(self, target, *, duration=None, delay=0.0, easing=None, animate=True):
        target = float(target)
        if easing is not None:
            self.easing = easing
        if not animate or not self.owner.animating():
            self.snap(target)
            return
        if target == self.target and (self.running or self.value == target):
            return
        self.origin, self.target = self.value, target
        self.starts = now() + delay
        self.length = self.duration if duration is None else duration
        self.running = True
        self.owner.wake()

    def snap(self, value=None):
        self.value = self.origin = self.target = self.target if value is None else float(value)
        self.running = False
        self.owner.queue_draw()

    def step(self, moment):
        if not self.running:
            return False
        progress = 1 if self.length <= 0 else (moment - self.starts) / self.length
        if progress < 0:
            return True
        if progress >= 1:
            self.value = self.target
            self.running = False
            return False
        self.value = self.origin + (self.target - self.origin) * self.easing(progress)
        return True


class Animated:
    """Mixin for Gtk widgets: one tick callback drives all of the widget's tweens."""

    def _init_animation(self):
        self.tweens = []
        self.tick = None
        self.connect("unmap", lambda *_: self.settle())
        # Looping effects resume when the widget is shown again.
        self.connect("map", lambda *_: self.wake() if self.continuous() else None)
        self.get_settings().connect("notify::gtk-enable-animations", self._motion_preference)

    def _motion_preference(self, *_):
        if not self.animating():
            self.settle()
        elif self.continuous():
            self.wake()

    def animating(self):
        return self.get_mapped() and self.get_settings().get_property("gtk-enable-animations")

    def continuous(self):
        """Override to keep frames coming for looping effects (bounded by the caller)."""
        return False

    def wake(self):
        if self.tick is None and self.animating():
            self.tick = self.add_tick_callback(self._frame)
        self.queue_draw()

    def _frame(self, widget, clock):
        moment = now()
        moving = False
        for tween in self.tweens:
            moving |= tween.step(moment)
        self.queue_draw()
        if moving or self.continuous():
            return GLib.SOURCE_CONTINUE
        self.tick = None
        return GLib.SOURCE_REMOVE

    def settle(self):
        if self.tick is not None:
            self.remove_tick_callback(self.tick)
            self.tick = None
        for tween in self.tweens:
            tween.snap()


def text_layout(widget, cr, text, size, weight=Pango.Weight.NORMAL, features=None):
    layout = PangoCairo.create_layout(cr)
    description = widget.get_pango_context().get_font_description().copy()
    if fonts.register():
        description.set_family(fonts.FAMILY)
    description.set_absolute_size(size * Pango.SCALE)
    description.set_weight(weight)
    layout.set_font_description(description)
    attributes = Pango.AttrList()
    if features:
        attributes.insert(Pango.attr_font_features_new(features))
    if size >= 18:
        # Display sizes read tighter, as Inter's own optical spacing intends.
        attributes.insert(Pango.attr_letter_spacing_new(int(-size * .025 * Pango.SCALE)))
    layout.set_attributes(attributes)
    layout.set_text(text, -1)
    return layout


def draw_text(widget, cr, text, size, x, y, color, alpha=1.0, weight=Pango.Weight.NORMAL,
              align=0.5, features=None):
    layout = text_layout(widget, cr, text, size, weight, features)
    width, height = layout.get_pixel_size()
    cr.set_source_rgba(*color, alpha)
    cr.move_to(x - width * align, y - height / 2)
    PangoCairo.show_layout(cr, layout)
    cr.new_path()
    return width


def draw_bolt(cr, x, y, scale):
    cr.save()
    cr.translate(x, y)
    cr.scale(scale, scale)
    cr.move_to(1.2, -6)
    cr.line_to(-3.6, 0.8)
    cr.line_to(-0.2, 0.8)
    cr.line_to(-1.2, 6)
    cr.line_to(3.6, -0.8)
    cr.line_to(0.2, -0.8)
    cr.close_path()
    cr.restore()


THUMBNAIL_SOURCES = {"left": ("focus-left-40", ("focus-left", 40)),
                     "right": ("focus-right-40", ("focus-right", 40)),
                     "case": ("case-00", ("case", 0))}
THUMBNAIL_HEIGHTS = {"left": 34, "right": 34, "case": 25}
_thumbnails = {}


def _visible_bounds(pixbuf):
    """Crop transparent margins so every part sits on the same baseline."""
    width, height = pixbuf.get_width(), pixbuf.get_height()
    stride, channels, pixels = pixbuf.get_rowstride(), pixbuf.get_n_channels(), pixbuf.get_pixels()
    left, top, right, bottom = width, height, -1, -1
    for y in range(height):
        row = y * stride
        for x in range(width):
            if pixels[row + x * channels + 3] > 40:
                left, right = min(left, x), max(right, x)
                top, bottom = min(top, y), max(bottom, y)
    if right < 0:
        return pixbuf
    return pixbuf.new_subpixbuf(left, top, right - left + 1, bottom - top + 1)


def part_thumbnail(kind, height):
    """The earbud or closed case from the product art, `height` device pixels tall."""
    key = (kind, height)
    if key in _thumbnails:
        return _thumbnails[key]
    render, (group, number) = THUMBNAIL_SOURCES[kind]
    path = ASSETS / "product" / f"{render}.png"
    work = height * 3  # crop at a modest size, then scale down cleanly
    try:
        if path.is_file():
            source = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), -1, work * 2, True)
        else:
            loader = GdkPixbuf.PixbufLoader.new_with_type("svg")
            loader.set_size(work * 2 * 5 // 4 if kind == "case" else work * 2 * 3 // 4, work * 2)
            loader.write(frame_svg(group, number).encode())
            loader.close()
            source = loader.get_pixbuf()
        cropped = _visible_bounds(source)
        scale = height / cropped.get_height()
        thumbnail = cropped.scale_simple(max(1, round(cropped.get_width() * scale)), height,
                                         GdkPixbuf.InterpType.HYPER)
    except GLib.Error:
        thumbnail = None
    _thumbnails[key] = thumbnail
    return thumbnail


def draw_part_glyph(cr, kind, x, y):
    """Small line drawings of an earbud or the case, centred on (x, y)."""
    cr.save()
    cr.new_path()
    cr.translate(x, y)
    cr.set_line_width(1.4)
    cr.set_line_cap(1)  # round
    cr.set_line_join(1)
    if kind == "case":
        rounded_rect(cr, -8, -5.5, 16, 11, 4)
        cr.stroke()
        cr.move_to(-8, -1.5)
        cr.line_to(8, -1.5)
        cr.stroke()
    else:
        if kind == "right":
            cr.scale(-1, 1)
        cr.arc(1, -2.5, 4.2, 0, 2 * math.pi)
        cr.stroke()
        rounded_rect(cr, -0.2, 1.2, 3.2, 7.5, 1.6)
        cr.stroke()
    cr.restore()


class BatteryRing(Animated, Gtk.DrawingArea):
    """A ring that fills to the battery level and counts the number up with it."""

    SIZE = 84

    def __init__(self, kind, name, on_activate=None):
        Gtk.DrawingArea.__init__(self)
        self._init_animation()
        self.kind = kind
        self.name = name
        self.on_activate = on_activate
        self.set_size_request(self.SIZE + 8, self.SIZE + 48)
        self.level = Tween(self, 0, .9, ease_out_cubic)
        self.presence = Tween(self, 0, .45, ease_out_cubic)  # 0 unknown → 1 known
        self.bolt = Tween(self, 0, .38, ease_out_back)
        self.burst = Tween(self, 1, 1.1, ease_out_cubic)  # 0 → 1: the plug-in ripple
        self.charge_started = 0.0
        self.hover = Tween(self, 0, .16)
        self.color_from = self.color_to = GREEN
        self.color_mix = Tween(self, 1, .5)
        self.known = None
        self.approximate = False
        self.charging = False
        self.delay = 0.0
        self.add_events(Gdk.EventMask.BUTTON_RELEASE_MASK | Gdk.EventMask.ENTER_NOTIFY_MASK
                        | Gdk.EventMask.LEAVE_NOTIFY_MASK)
        self.connect("draw", self._draw)
        self.connect("button-release-event", self._released)
        self.connect("enter-notify-event", lambda *_: self.hover.to(1 if self.on_activate else 0))
        self.connect("leave-notify-event", lambda *_: self.hover.to(0))
        self._describe()

    @staticmethod
    def color_for(level, charging):
        if charging or level is None or level > 20:
            return GREEN
        return YELLOW if level > 10 else RED

    @property
    def text(self):
        if self.known is None:
            return "—"
        return f"{'≈' if self.approximate else ''}{self.known}%"

    def update(self, part, approximate=False, animate=True):
        level, charging = part.level, part.charging
        first = self.known is None and level is not None
        if level != self.known or approximate != self.approximate:
            self.known, self.approximate = level, approximate
            if level is None:
                self.presence.to(0, animate=animate)
            else:
                if first:
                    # Sweep in from empty when a value first arrives.
                    if self.presence.value < .01:
                        self.level.snap(0)
                    self.presence.to(1, animate=animate, delay=self.delay)
                self.level.to(level, animate=animate, delay=self.delay if first else 0,
                              duration=1.1 if first else .7)
        color = self.color_for(level, charging)
        if color != self.color_to:
            self.color_from = mix(self.color_from, self.color_to, self.color_mix.value)
            self.color_to = color
            self.color_mix.snap(0)
            self.color_mix.to(1, animate=animate)
        if charging != self.charging:
            self.charging = charging
            self.bolt.to(1 if charging else 0, animate=animate,
                         easing=ease_out_back if charging else ease_out_cubic)
            if charging and animate and self.animating():
                self.charge_started = now()
                self.burst.snap(0)
                self.burst.to(1)
        self._describe()
        self.queue_draw()

    def _describe(self):
        state = "unknown" if self.known is None else self.text + (", charging" if self.charging else "")
        self.get_accessible().set_name(f"{self.name} battery {state}")
        self.set_tooltip_text(f"{self.name} · {state}")

    FLOW_PERIOD = 2.6

    def continuous(self):
        # The energy flow loops only while charging is visible on screen.
        return self.charging and self.known is not None and self.animating()

    def _draw_charging(self, cr, cx, cy, radius, fraction, color, presence):
        """Energy flowing along the filled arc, a breathing tip and the plug-in ripple."""
        moment = now() - self.charge_started
        looping = self.continuous()
        start = -math.pi / 2
        end = start + fraction * 2 * math.pi
        appear = self.bolt.value * presence

        burst = self.burst.value
        if burst < 1:
            cr.set_line_width(2.5 * (1 - burst) + .5)
            cr.arc(cx, cy, radius + 3 + 13 * burst, 0, 2 * math.pi)
            cr.set_source_rgba(*color, .45 * (1 - burst) ** 1.5)
            cr.stroke()

        if fraction > .06 and looping:
            phase = (moment % self.FLOW_PERIOD) / self.FLOW_PERIOD
            travel = ease_in_out_cubic(min(1, phase / .82))
            fade = 1 - max(0, (phase - .82) / .18)
            head = start + (end - start) * travel
            tail = min(.9, 1.4 * fraction) * math.pi
            steps = 18
            cr.set_line_cap(1)
            for index in range(steps):
                a = index / steps
                b = (index + 1) / steps
                segment_start = max(start, head - tail * (1 - a))
                segment_end = max(start, head - tail * (1 - b))
                if segment_end <= segment_start:
                    continue
                strength = b ** 2.2 * fade * appear
                cr.set_line_width(2.2 + 2.8 * b)
                cr.arc(cx, cy, radius, segment_start, segment_end)
                cr.set_source_rgba(*mix(color, WHITE, .75 * b), strength)
                cr.stroke()
            glow = cairo.RadialGradient(cx + radius * math.cos(head), cy + radius * math.sin(head), 0,
                                        cx + radius * math.cos(head), cy + radius * math.sin(head), 9)
            glow.add_color_stop_rgba(0, *mix(color, WHITE, .7), .7 * fade * appear)
            glow.add_color_stop_rgba(1, *color, 0)
            cr.set_source(glow)
            cr.arc(cx + radius * math.cos(head), cy + radius * math.sin(head), 9, 0, 2 * math.pi)
            cr.fill()

        if fraction > .002:
            breath = (math.sin(moment * 2 * math.pi / 1.8) + 1) / 2 if looping else .5
            tip_x, tip_y = cx + radius * math.cos(end), cy + radius * math.sin(end)
            halo = cairo.RadialGradient(tip_x, tip_y, 0, tip_x, tip_y, 6 + 4 * breath)
            halo.add_color_stop_rgba(0, *color, (.35 + .3 * breath) * appear)
            halo.add_color_stop_rgba(1, *color, 0)
            cr.set_source(halo)
            cr.arc(tip_x, tip_y, 10, 0, 2 * math.pi)
            cr.fill()
            cr.arc(tip_x, tip_y, 1.6 + .5 * breath, 0, 2 * math.pi)
            cr.set_source_rgba(*mix(color, WHITE, .7), (.7 + .3 * breath) * appear)
            cr.fill()
        return looping

    def set_interactive(self, callback):
        self.on_activate = callback
        window = self.get_window()
        if window:
            cursor = Gdk.Cursor.new_from_name(self.get_display(), "pointer") if callback else None
            window.set_cursor(cursor)

    def _released(self, widget, event):
        if self.on_activate and event.button == 1:
            self.on_activate()
            return True
        return False

    def _draw(self, widget, cr):
        width = self.get_allocated_width()
        radius = self.SIZE / 2 - 5
        cx, cy = width / 2, radius + 6
        presence = self.presence.value
        color = mix(self.color_from, self.color_to, self.color_mix.value)

        if self.hover.value > 0:
            cr.arc(cx, cy, radius + 3, 0, 2 * math.pi)
            cr.set_source_rgba(1, 1, 1, .05 * self.hover.value)
            cr.fill()

        cr.set_line_width(5)
        cr.set_line_cap(1)
        cr.arc(cx, cy, radius, 0, 2 * math.pi)
        cr.set_source_rgba(1, 1, 1, .08)
        cr.stroke()

        fraction = max(0.0, min(1.0, self.level.value / 100)) * presence
        if fraction > .002:
            start = -math.pi / 2
            end = start + fraction * 2 * math.pi
            # Soft glow under the arc.
            cr.set_line_width(11)
            cr.arc(cx, cy, radius, start, end)
            cr.set_source_rgba(*color, .10 * presence)
            cr.stroke()
            cr.set_line_width(5)
            cr.arc(cx, cy, radius, start, end)
            cr.set_source_rgba(*color, .35 + .65 * presence)
            cr.stroke()
        if self.bolt.value > .01 or self.burst.value < 1:
            self._draw_charging(cr, cx, cy, radius, fraction, color, presence)

        bolt = self.bolt.value
        number_y = cy - 4 * bolt
        if presence > .01:
            shown = round(self.level.value)
            label = f"{'≈' if self.approximate else ''}{shown}"
            w = draw_text(self, cr, label, 22, cx - 4, number_y, WHITE, presence,
                          Pango.Weight.SEMIBOLD, features="tnum=1")
            draw_text(self, cr, "%", 11, cx - 4 + w / 2 - .5, number_y + 3, WHITE, .55 * presence,
                      Pango.Weight.MEDIUM, align=0)
        if presence < .99:
            draw_text(self, cr, "—", 20, cx, cy, WHITE, .35 * (1 - presence), Pango.Weight.MEDIUM)
        if bolt > .01:
            breath = ((math.sin((now() - self.charge_started) * 2 * math.pi / 1.8) + 1) / 2
                      if self.continuous() else .5)
            draw_bolt(cr, cx, cy + 15, max(0, bolt))
            cr.set_source_rgba(*mix(GREEN, WHITE, .25 * breath), min(1, bolt) * (.8 + .2 * breath))
            cr.fill()

        self._draw_thumbnail(cr, cx, cy + radius + 14)
        return False

    def _draw_thumbnail(self, cr, cx, top):
        scale = self.get_scale_factor()
        height = THUMBNAIL_HEIGHTS[self.kind]
        thumbnail = part_thumbnail(self.kind, height * scale)
        if thumbnail is None:
            cr.set_source_rgba(1, 1, 1, .6)
            draw_part_glyph(cr, self.kind, cx, top + height / 2)
            return
        width = thumbnail.get_width() / scale
        # Parts share a baseline; hovering lifts the part slightly.
        y = top + (34 - height) - 2 * self.hover.value
        cr.save()
        cr.translate(cx - width / 2, y)
        cr.scale(1 / scale, 1 / scale)
        Gdk.cairo_set_source_pixbuf(cr, thumbnail, 0, 0)
        cr.paint_with_alpha(.82 + .18 * self.hover.value)
        cr.restore()


def draw_mode_icon(cr, mode, cx, cy, width=30, height=14):
    """Waveform glyphs: flat, open bars, adaptive swell, cancelled noise."""
    left, half = cx - width / 2, height / 2
    cr.set_line_width(1.7)
    cr.set_line_cap(1)
    cr.set_line_join(1)
    if mode == Mode.OFF:
        cr.move_to(left, cy)
        cr.line_to(left + width, cy)
        cr.stroke()
        cr.arc(cx, cy, 2.6, 0, 2 * math.pi)
        cr.fill()
    elif mode == Mode.TRANSPARENT:
        heights = (.25, .6, 1, .7, .45, .95, .55, .3)
        step = width / (len(heights) - 1)
        for index, amount in enumerate(heights):
            x = left + index * step
            cr.move_to(x, cy - half * amount)
            cr.line_to(x, cy + half * amount)
        cr.stroke()
    elif mode == Mode.ADAPTIVE:
        cr.move_to(left, cy)
        for index in range(1, 61):
            t = index / 60
            envelope = math.sin(math.pi * t)
            cr.line_to(left + width * t, cy - half * envelope * math.sin(t * math.pi * 4))
        cr.stroke()
    else:
        points = (0, .35, -.9, 1, -.8, .55, -.3, 0, 0)
        step = width / (len(points) - 1)
        cr.move_to(left, cy)
        for index, amount in enumerate(points[1:], 1):
            cr.line_to(left + index * step, cy - half * amount * .9)
        cr.stroke()


class ModeSelector(Animated, Gtk.DrawingArea):
    """Segmented listening-mode control with a sliding, draggable pill.

    A drag or click sends one request on release; keyboard steps settle for
    110 ms before sending, so only the final choice reaches the earbuds.
    """

    HEIGHT = 70

    def __init__(self, on_mode, names, short_names):
        Gtk.DrawingArea.__init__(self)
        self._init_animation()
        self.on_mode = on_mode
        self.names, self.short_names = names, short_names
        self.modes = ()
        self.confirmed = None
        self.pending = None
        self.enabled = True
        self.dragging = False
        self.pressed_at = None
        self.pointer_target = None
        self.desired_index = None
        self.commit_source = 0
        self.initialised = False
        self.position = Tween(self, 0, .46, ease_out_quint)
        self.press = Tween(self, 0, .12)
        self.dim = Tween(self, 0, .25)
        self.shake = Tween(self, 1, .5, lambda t: t)
        self.pulse_until = 0.0
        self.hover_index = None
        self.hovers = []
        self.set_can_focus(True)
        self.set_size_request(300, self.HEIGHT)
        self.set_hexpand(True)
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK
                        | Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.LEAVE_NOTIFY_MASK
                        | Gdk.EventMask.KEY_PRESS_MASK | Gdk.EventMask.SCROLL_MASK)
        self.connect("draw", self._draw)
        self.connect("button-press-event", self._press)
        self.connect("motion-notify-event", self._motion)
        self.connect("button-release-event", self._release)
        self.connect("grab-broken-event", self._release)
        self.connect("leave-notify-event", self._leave)
        self.connect("key-press-event", self._key)
        self.connect("focus-in-event", lambda *_: self.queue_draw())
        self.connect("focus-out-event", lambda *_: self.queue_draw())
        self.connect("unmap", lambda _: self.cancel())
        self.get_accessible().set_name("Listening mode")

    # -- state --------------------------------------------------------------
    @property
    def target_value(self):
        return self.position.target

    def get_value(self):
        return self.position.value

    def set_value(self, value):
        """Move the pill as a keyboard or programmatic step would."""
        if not self.modes:
            return
        value = max(0, min(len(self.modes) - 1, value))
        if self.dragging:
            self.pointer_target = value
            self.position.snap(value)
            return
        self.desired_index = round(value)
        self.position.to(value)
        self._schedule_commit(110)

    def continuous(self):
        return self.pending is not None and now() < self.pulse_until

    def sync(self, modes, confirmed, pending, enabled):
        changed = modes != self.modes
        if changed or not enabled:
            self.cancel()
        if changed:
            self.modes = modes
            self.hovers = [Tween(self, 0, .16) for _ in modes]
        if pending is not None and pending != self.pending:
            self.pulse_until = now() + 6
            self.wake()
        self.confirmed, self.pending = confirmed, pending
        position = pending or confirmed
        if not self.dragging and not self.commit_source and self.desired_index is None:
            index = modes.index(position) if position in modes else 0
            self.position.to(index, animate=self.initialised and not changed and enabled)
        self.initialised = True
        if enabled != self.enabled:
            self.enabled = enabled
            self.dim.to(0 if enabled else 1, animate=self.initialised)
        self.set_sensitive(enabled)
        self.get_accessible().set_description(self.names.get(position, "Waiting for mode information"))
        self.queue_draw()

    def failed(self):
        """Shake the pill once to say the earbuds did not confirm."""
        self.shake.snap(0)
        self.shake.to(1)

    def cancel(self):
        self.dragging = False
        self.pointer_target = None
        self.desired_index = None
        self.press.to(0)
        if self.has_grab():
            self.grab_remove()
        self._cancel_commit()
        if self.position.running:
            self.position.snap(self.position.target)

    def select(self, mode):
        if self.get_sensitive() and mode in self.modes:
            self._cancel_commit()
            self.dragging = False
            self.pointer_target = None
            if self.has_grab():
                self.grab_remove()
            self.desired_index = self.modes.index(mode)
            self._commit()

    def _schedule_commit(self, delay):
        self._cancel_commit()
        self.commit_source = GLib.timeout_add(delay, self._commit)

    def _cancel_commit(self):
        if self.commit_source:
            GLib.source_remove(self.commit_source)
            self.commit_source = 0

    def _commit(self):
        self.commit_source = 0
        if self.get_sensitive() and self.modes:
            index = self.desired_index if self.desired_index is not None else round(self.position.value)
            self.desired_index = None
            self.position.to(index)
            self.on_mode(self.modes[index])
        return GLib.SOURCE_REMOVE

    # -- geometry -------------------------------------------------------------
    def _segment(self):
        return (self.get_allocated_width() - 8) / max(1, len(self.modes))

    def _index_at(self, x):
        segment = self._segment()
        return max(0, min(len(self.modes) - 1, (x - 4 - segment / 2) / segment))

    # -- input --------------------------------------------------------------
    def _press(self, widget, event):
        if event.button != 1 or not self.modes:
            return False
        self.grab_focus()
        self._cancel_commit()
        self.desired_index = None
        self.dragging = True
        self.press.to(1)
        if hasattr(event, "x"):
            self.grab_add()
            self.pressed_at = event.x
            self.pointer_target = self._index_at(event.x)
            # A click glides to its segment; a drag then follows the pointer.
            self.position.to(round(self.pointer_target), duration=.42, easing=ease_out_quint)
        return True

    def _motion(self, widget, event):
        if not self.modes:
            return False
        if self.dragging:
            if self.pressed_at is not None and abs(event.x - self.pressed_at) < 4:
                return True
            self.pressed_at = None
            self.pointer_target = self._index_at(event.x)
            self.position.snap(self.pointer_target)
            return True
        hover = round(self._index_at(event.x))
        if hover != self.hover_index:
            self.hover_index = hover
            for index, tween in enumerate(self.hovers):
                tween.to(1 if index == hover else 0)
        return False

    def _leave(self, widget, event):
        self.hover_index = None
        for tween in self.hovers:
            tween.to(0)
        return False

    def _release(self, widget, event):
        if not self.dragging:
            return False
        self.dragging = False
        self.press.to(0)
        if self.has_grab():
            self.grab_remove()
        target = self.pointer_target if self.pointer_target is not None else self.position.value
        self.desired_index = round(target)
        self.pointer_target = None
        self.pressed_at = None
        self.position.to(self.desired_index, easing=ease_out_quint)
        self._schedule_commit(0)
        return True

    def _key(self, widget, event):
        if not self.modes or not self.get_sensitive():
            return False
        base = self.desired_index if self.desired_index is not None else round(self.position.target)
        targets = {Gdk.KEY_Left: base - 1, Gdk.KEY_Right: base + 1, Gdk.KEY_Up: base - 1,
                   Gdk.KEY_Down: base + 1, Gdk.KEY_Home: 0, Gdk.KEY_End: len(self.modes) - 1}
        if event.keyval in (Gdk.KEY_space, Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self._schedule_commit(0)
            return True
        if event.keyval not in targets:
            return False
        self.set_value(max(0, min(len(self.modes) - 1, targets[event.keyval])))
        return True

    # -- drawing ------------------------------------------------------------
    def _draw(self, widget, cr):
        if not self.modes:
            return False
        width, height = self.get_allocated_width(), self.get_allocated_height()
        alpha = 1 - .62 * self.dim.value
        cr.push_group()

        rounded_rect(cr, 0, 0, width, height, 18)
        cr.set_source_rgba(1, 1, 1, .055)
        cr.fill()

        segment = self._segment()
        for index, tween in enumerate(self.hovers):
            if tween.value > .01 and not self.dragging:
                rounded_rect(cr, 4 + index * segment, 4, segment, height - 8, 14)
                cr.set_source_rgba(1, 1, 1, .045 * tween.value)
                cr.fill()

        position = self.position.value
        low = max(0, min(len(self.modes) - 1, math.floor(position)))
        high = min(len(self.modes) - 1, low + 1)
        between = position - low
        tint = mix(MODE_TINTS[self.modes[low]], MODE_TINTS[self.modes[high]], between)

        shake = self.shake.value
        offset = math.sin(shake * math.pi * 6) * (1 - shake) * 7 if shake < 1 else 0
        squeeze = 1 - .015 * self.press.value
        pill_w, pill_h = segment * squeeze, (height - 8) * squeeze
        px = 4 + position * segment + (segment - pill_w) / 2 + offset
        py = 4 + (height - 8 - pill_h) / 2
        pulse = 0.0
        if self.pending is not None:
            pulse = (math.sin(now() * 5.5) + 1) / 2 if self.continuous() else .5
        rounded_rect(cr, px, py, pill_w, pill_h, 14)
        cr.set_source_rgba(*tint, .20 - .06 * pulse)
        cr.fill_preserve()
        cr.set_source_rgba(*tint, .38 + .25 * pulse if self.pending is not None else .30)
        cr.set_line_width(1)
        cr.stroke()

        if self.has_focus() and self.has_visible_focus():
            rounded_rect(cr, px - 3, py - 3, pill_w + 6, pill_h + 6, 17)
            cr.set_source_rgba(*tint, .7)
            cr.set_line_width(2)
            cr.stroke()

        for index, mode in enumerate(self.modes):
            cx = 4 + index * segment + segment / 2
            emphasis = max(0.0, 1 - abs(index - position))
            color = mix(WHITE, MODE_TINTS[mode], emphasis)
            cr.set_source_rgba(*color, .55 + .45 * emphasis)
            draw_mode_icon(cr, mode, cx, height / 2 - 9)
            name = self.names[mode]
            if text_layout(self, cr, name, 11.5).get_pixel_size()[0] > segment - 12:
                name = self.short_names[mode]
            draw_text(self, cr, name, 11.5, cx, height / 2 + 14, color, .6 + .4 * emphasis,
                      Pango.Weight.SEMIBOLD if emphasis > .5 else Pango.Weight.MEDIUM)

        cr.pop_group_to_source()
        cr.paint_with_alpha(alpha)
        return False


class Glow(Animated, Gtk.DrawingArea):
    """The stage light: a soft halo whose colour follows the listening mode."""

    def __init__(self):
        Gtk.DrawingArea.__init__(self)
        self._init_animation()
        self.color_from = self.color_to = MODE_TINTS[None]
        self.amount = Tween(self, 1, .9, ease_in_out_cubic)
        self.strength = Tween(self, .55, .9, ease_in_out_cubic)
        self.cache = None
        self.cache_key = None
        self.connect("draw", self._draw)

    def set_mode(self, mode, connected=True, animate=True):
        color = MODE_TINTS.get(mode, MODE_TINTS[None])
        if color != self.color_to:
            self.color_from = mix(self.color_from, self.color_to, self.amount.value)
            self.color_to = color
            self.amount.snap(0)
            self.amount.to(1, animate=animate)
        self.strength.to(1 if connected else .45, animate=animate)

    def _draw(self, widget, cr):
        width, height = self.get_allocated_width(), self.get_allocated_height()
        color = tuple(round(value, 3) for value in mix(self.color_from, self.color_to, self.amount.value))
        strength = round(self.strength.value, 3)
        key = (width, height, color, strength)
        if self.cache_key != key:
            # The product animates above this widget; repaint the gradient
            # only when the halo itself changes, not on every product frame.
            self.cache_key = key
            self.cache = cr.get_target().create_similar(cairo.CONTENT_COLOR_ALPHA, max(1, width), max(1, height))
            self._paint_halo(cairo.Context(self.cache), width, height, color, strength)
        cr.set_source_surface(self.cache, 0, 0)
        cr.paint()
        return False

    @staticmethod
    def _paint_halo(cr, width, height, color, strength):
        cx, cy = width / 2, height * .47
        # Fade out inside the stage so no edge shows against the controls.
        radius = min(width * .62, height * .53)
        cr.translate(cx, cy)
        cr.scale(max(1.0, width / max(1, height) * .9), 1)
        gradient = cairo.RadialGradient(0, 0, 0, 0, 0, radius)
        gradient.add_color_stop_rgba(0, *color, .26 * strength)
        gradient.add_color_stop_rgba(.4, *color, .10 * strength)
        gradient.add_color_stop_rgba(.75, *color, .025 * strength)
        gradient.add_color_stop_rgba(1, *color, 0)
        cr.set_source(gradient)
        cr.paint()
