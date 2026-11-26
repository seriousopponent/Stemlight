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
    description.set_absolute_size(size * Pango.SCALE)
    description.set_weight(weight)
    layout.set_font_description(description)
    if features:
        attributes = Pango.AttrList()
        attributes.insert(Pango.attr_font_features_new(features))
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


INK = (0.15, 0.15, 0.17)
# Level colours deep enough to read on white porcelain.
LIQUID = {GREEN: (0.16, 0.74, 0.40), YELLOW: (0.93, 0.70, 0.05), RED: (0.93, 0.27, 0.22)}

# Camera-space geometry (1000 × 800 frames) for the two kinds of artwork.
# Stems: centre x, top (just under the head), bottom tip, width.
# Case: front face left/right, lid seam, bottom, status light.
PART_GEOMETRY = {
    "render": {"left": (232.7, 236, 334, 63), "right": (768.7, 240, 340, 64),
               "case": (205, 795, 478, 748, 542)},
    "vector": {"left": (250.5, 205, 324, 46), "right": (749.5, 205, 324, 46),
               "case": (232, 768, 442, 664, 489)},
}
# Frames the stems are painted onto: (art, number, camera crop x, y, width, height).
MASKS = {"left": ("focus-left", 40, 158, 38, 230, 310), "right": ("focus-right", 40, 594, 46, 232, 306),
         "case": ("case", 0, 0, 0, 1000, 800)}


class PartGauge:
    """Battery state for one part; its tweens are stepped by the BatteryLayer."""

    def __init__(self, owner, kind, name):
        self.owner = owner
        self.kind = kind
        self.name = name
        self.level = Tween(owner, 0, .9, ease_out_cubic)
        self.presence = Tween(owner, 0, .45, ease_out_cubic)
        self.bolt = Tween(owner, 0, .38, ease_out_back)
        self.burst = Tween(owner, 1, 1.4, ease_out_cubic)  # 0 → 1: the plug-in slosh
        self.color_from = self.color_to = GREEN
        self.color_mix = Tween(owner, 1, .5)
        self.known = None
        self.approximate = False
        self.charging = False
        self.charge_started = 0.0
        self.delay = 0.0
        self.on_activate = None

    color_for = staticmethod(lambda level, charging: GREEN if charging or level is None or level > 20
                             else YELLOW if level > 10 else RED)

    @property
    def text(self):
        if self.known is None:
            return "—"
        return f"{'≈' if self.approximate else ''}{self.known}%"

    @property
    def tick(self):
        return self.owner.tick

    def update(self, part, approximate=False, animate=True):
        level, charging = part.level, part.charging
        first = self.known is None and level is not None
        if level != self.known or approximate != self.approximate:
            self.known, self.approximate = level, approximate
            if level is None:
                self.presence.to(0, animate=animate)
            else:
                if first:
                    if self.presence.value < .01:
                        self.level.snap(0)  # the liquid rises from empty
                    self.presence.to(1, animate=animate, delay=self.delay)
                self.level.to(level, animate=animate, delay=self.delay if first else 0,
                              duration=1.3 if first else .8)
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
            if charging and animate and self.owner.animating():
                self.charge_started = now()
                self.burst.snap(0)
                self.burst.to(1)
        self.owner.describe()
        self.owner.queue_draw()

    def liquid(self):
        return mix(LIQUID[self.color_from], LIQUID[self.color_to], self.color_mix.value)

    def charging_loop(self):
        return self.charging and self.known is not None and self.owner.animating()


class BatteryLayer(Animated, Gtk.DrawingArea):
    """Paints each battery level onto the product itself.

    A pod out of the case fills its stem like a tube of light; the case fills
    its front face. Pods resting in the case print their level on the case,
    and the reading moves to the stem as the pod lifts out.
    """

    FLOW = 2.2

    def __init__(self, scene):
        Gtk.DrawingArea.__init__(self)
        self._init_animation()
        self.scene = scene
        scene.on_paint = self.queue_draw
        self.gauges = {kind: PartGauge(self, kind, name) for kind, name in
                       (("left", "Left earbud"), ("right", "Right earbud"), ("case", "Case"))}
        self.masks = {}
        self.interactive = False
        self.add_events(Gdk.EventMask.BUTTON_RELEASE_MASK | Gdk.EventMask.POINTER_MOTION_MASK)
        self.connect("draw", self._draw)
        self.connect("button-release-event", self._released)
        self.connect("realize", lambda *_: self._cursor())
        self.describe()

    # -- state ----------------------------------------------------------------
    def continuous(self):
        return any(gauge.charging_loop() for gauge in self.gauges.values())

    def describe(self):
        summary = ", ".join(f"{gauge.name} {gauge.text}" for gauge in self.gauges.values())
        self.get_accessible().set_name("Battery: " + summary)
        self.set_tooltip_text(None if self.interactive else summary.replace(", ", "\n"))

    def set_interactive(self, interactive):
        self.interactive = interactive
        self._cursor()
        self.describe()

    def _cursor(self):
        window = self.get_window()
        if window:
            window.set_cursor(Gdk.Cursor.new_from_name(self.get_display(), "pointer")
                              if self.interactive else None)

    # -- input: in Preview, click a pod to return it, a case side to take one out
    def _released(self, widget, event):
        if not self.interactive or event.button != 1:
            return False
        geometry = self.scene.geometry()
        source = PART_GEOMETRY["vector" if geometry["vector"] else "render"]
        case, left, right = geometry["transforms"]
        for kind, transform in (("left", left), ("right", right)):
            if geometry[f"{kind}_out"] > .9:
                cx, top, bottom, width = source[kind]
                scale, tx, ty = transform
                if (abs(event.x - (tx + cx * scale)) < width * scale
                        and ty + (top - 120) * scale <= event.y <= ty + bottom * scale):
                    return self._activate(kind)
        x0, x1, _, bottom, _ = source["case"]
        scale, tx, ty = case
        if tx + x0 * scale <= event.x <= tx + x1 * scale and ty + 300 * scale <= event.y <= ty + bottom * scale:
            third = (event.x - tx - x0 * scale) / ((x1 - x0) * scale)
            if third < .3 and geometry["left_out"] < .1:
                return self._activate("left")
            if third > .7 and geometry["right_out"] < .1:
                return self._activate("right")
            return self._activate("case")
        return False

    def _activate(self, kind):
        callback = self.gauges[kind].on_activate
        if callback:
            callback()
        return True

    # -- drawing ----------------------------------------------------------------
    def _source_mask(self, kind):
        art, number, *_ = MASKS[kind]
        path = self.scene.art_path(art, number)
        key = str(path)
        if key not in self.masks:
            try:
                pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(key, -1, 900 if kind == "case" else 620, True)
                self.masks[key] = Gdk.cairo_surface_create_from_pixbuf(pixbuf, 1, None)
            except GLib.Error:
                self.masks[key] = None
        return self.masks[key]

    def _mask_pattern(self, kind, transform):
        """The part's own silhouette at its drawn size, so light never spills past its edges.

        Masks are resampled once per size (in 2 % steps) rather than on every frame.
        """
        source = self._source_mask(kind)
        if source is None:
            return None
        _, _, crop_x, crop_y, crop_w, crop_h = MASKS[kind]
        scale, tx, ty = transform
        device = self.get_scale_factor()
        step = round(math.log(max(scale, 1e-3)) / math.log(1.02))
        quantised = 1.02 ** step
        key = (kind, id(source), step, device)
        if key not in self.masks:
            width = max(1, math.ceil(crop_w * quantised * device))
            height = max(1, math.ceil(crop_h * quantised * device))
            surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
            context = cairo.Context(surface)
            context.scale(width / source.get_width(), height / source.get_height())
            context.set_source_surface(source, 0, 0)
            context.get_source().set_filter(cairo.FILTER_GOOD)
            context.paint()
            if len(self.masks) > 48:
                self.masks = {k: v for k, v in self.masks.items() if isinstance(k, str)}
            self.masks[key] = surface
        surface = self.masks[key]
        pattern = cairo.SurfacePattern(surface)
        kx = surface.get_width() / (crop_w * scale)
        ky = surface.get_height() / (crop_h * scale)
        pattern.set_matrix(cairo.Matrix(kx, 0, 0, ky, -(tx + crop_x * scale) * kx, -(ty + crop_y * scale) * ky))
        pattern.set_filter(cairo.FILTER_BILINEAR)
        return pattern

    def _fill(self, cr, gauge, kind, transform, rect, strength, alpha):
        """Liquid light up to the level inside `rect` (screen pixels), clipped to the part."""
        left, top, right, bottom = rect
        fraction = max(0.0, min(1.0, gauge.level.value / 100)) * gauge.presence.value
        if fraction <= .002 or alpha <= .01:
            return
        pattern = self._mask_pattern(kind, transform)
        surface_y = bottom - (bottom - top) * fraction
        moment = now() - gauge.charge_started
        looping = gauge.charging_loop()
        slosh = 1 - gauge.burst.value
        amplitude = (1.3 if looping else 0) + 5 * slosh ** 1.5
        width = right - left

        def wave(x):
            if not amplitude:
                return surface_y
            phase = (x - left) / max(1, width) * math.pi * 2
            return surface_y + amplitude * math.sin(phase + moment * 3.2) * (.6 + .4 * math.cos(moment * 1.7))

        color = gauge.liquid()
        cr.save()
        cr.rectangle(left, top - 8, width, bottom - top + 12)
        cr.clip()
        cr.push_group()
        steps = 24
        cr.move_to(left, bottom + 4)
        for index in range(steps + 1):
            x = left + width * index / steps
            cr.line_to(x, wave(x))
        cr.line_to(right, bottom + 4)
        cr.close_path()
        gradient = cairo.LinearGradient(0, surface_y, 0, bottom)
        gradient.add_color_stop_rgba(0, *color, strength * .75)
        gradient.add_color_stop_rgba(1, *color, strength)
        cr.set_source(gradient)
        cr.fill()
        # The meniscus: a brighter line where the light meets the surface.
        breath = (math.sin(moment * 2 * math.pi / 1.8) + 1) / 2 if looping else .4
        cr.set_line_width(1.6)
        cr.move_to(left, wave(left))
        for index in range(1, steps + 1):
            x = left + width * index / steps
            cr.line_to(x, wave(x))
        cr.set_source_rgba(*mix(color, WHITE, .35), (.55 + .35 * breath) * min(1, strength * 2.4))
        cr.stroke()
        if looping:
            # Bubbles rise through the light while charging.
            for index in range(6):
                phase = ((moment / self.FLOW) + index * .37) % 1
                x = left + width * (.18 + .64 * ((index * .618) % 1))
                y = bottom - (bottom - surface_y) * phase
                if y < wave(x) + 2:
                    continue
                radius = min(4.0, max(1.0, width * .03)) * (1 + .4 * ((index * .41) % 1))
                cr.arc(x + math.sin(moment * 2 + index) * width * .04, y, radius, 0, 2 * math.pi)
                cr.set_source_rgba(1, 1, 1, .55 * (1 - phase) * min(1, strength * 2.4))
                cr.fill()
        cr.pop_group_to_source()
        if pattern is not None:
            cr.save()
            cr.push_group()
            cr.mask(pattern)
            cr.pop_group_to_source()
            cr.paint_with_alpha(alpha)
            cr.restore()
        else:
            cr.paint_with_alpha(alpha)
        cr.restore()

    def _print(self, cr, gauge, x, y, size, alpha, bolt_side=True):
        """Ink on porcelain: the level printed onto the part."""
        if alpha <= .01:
            return
        presence = gauge.presence.value
        if presence > .01:
            label = f"{'≈' if gauge.approximate else ''}{round(gauge.level.value)}"
            width = draw_text(self, cr, label, size, x, y, INK, .82 * alpha * presence,
                              Pango.Weight.BOLD, features="tnum=1")
            draw_text(self, cr, "%", size * .55, x + width / 2 + 1, y + size * .12, INK, .5 * alpha * presence,
                      Pango.Weight.BOLD, align=0)
        if presence < .99:
            draw_text(self, cr, "—", size, x, y, INK, .3 * alpha * (1 - presence), Pango.Weight.BOLD)
        bolt = gauge.bolt.value
        if bolt > .01 and bolt_side:
            breath = ((math.sin((now() - gauge.charge_started) * 2 * math.pi / 1.8) + 1) / 2
                      if gauge.charging_loop() else .5)
            draw_bolt(cr, x - size * 1.25, y, max(0, bolt) * size / 13)
            cr.set_source_rgba(*mix(LIQUID[GREEN], INK, .15 * (1 - breath)), alpha * min(1, bolt))
            cr.fill()

    def _draw(self, widget, cr):
        geometry = self.scene.geometry()
        source = PART_GEOMETRY["vector" if geometry["vector"] else "render"]
        case_t, left_t, right_t = geometry["transforms"]

        # The case: light fills the front face; resting pods are printed beside it.
        x0, x1, seam, bottom, light = source["case"]
        scale, tx, ty = case_t
        sx = lambda value: tx + value * scale  # noqa: E731
        sy = lambda value: ty + value * scale  # noqa: E731
        gauge = self.gauges["case"]
        self._fill(cr, gauge, "case", case_t, (sx(x0), sy(seam + 10), sx(x1), sy(bottom)), .26, 1)
        text_y = sy(light + 62)
        self._print(cr, gauge, sx(500), text_y, max(9.5, 34 * scale), 1)
        for kind, slot in (("left", 340), ("right", 660)):
            resting = 1 - min(1, geometry[f"{kind}_out"] / .5)
            self._print(cr, self.gauges[kind], sx(slot), text_y, max(8.5, 25 * scale), resting)

        # Pods out of the case: the stem becomes a tube of light.
        for kind, transform in (("left", left_t), ("right", right_t)):
            out = min(1, max(0, (geometry[f"{kind}_out"] - .72) / .28)) ** 1.5
            if out <= .01:
                continue
            cx, top, tip, width = source[kind]
            scale, tx, ty = transform
            half = width * scale / 2
            centre = tx + cx * scale
            # The whole stem is the tube; the printed level sits near its top.
            self._fill(cr, self.gauges[kind], kind, transform,
                       (centre - half, ty + (top + 4) * scale, centre + half, ty + tip * scale), .46, out)
            self._print(cr, self.gauges[kind], centre, ty + (top + 20) * scale,
                        max(9, 15 * scale), out, bolt_side=False)
            gauge = self.gauges[kind]
            if gauge.bolt.value > .01:
                draw_bolt(cr, centre, ty + (tip - 28) * scale, gauge.bolt.value * scale * .9)
                cr.set_source_rgba(1, 1, 1, .85 * out * min(1, gauge.bolt.value))
                cr.fill()
        return False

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
        self.position = Tween(self, 0, .42, ease_out_back)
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
            self.position.to(round(self.pointer_target), duration=.32, easing=ease_out_cubic)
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
        self.position.to(self.desired_index, easing=ease_out_back)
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
        squeeze = 1 - .035 * self.press.value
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
