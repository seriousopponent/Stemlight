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

# -- Engraved battery levels -----------------------------------------------------
#
# Levels are laser-etched into the porcelain: on the case while the earbuds rest
# inside it, on each stem once an earbud is out. Text is laid out in the part's
# own surface coordinates and wrapped around its curvature, then lit as a groove.

# Camera-space geometry (1000 × 800 frames) for the two kinds of artwork.
# Stems: centre x, top (just under the head), bottom tip, width.
# Case: front face left/right, lid seam, bottom, status light.
PART_GEOMETRY = {
    "render": {"left": (232.7, 236, 334, 63), "right": (768.7, 240, 340, 64),
               "case": (205, 795, 478, 748, 542)},
    "vector": {"left": (250.5, 205, 324, 46), "right": (749.5, 205, 324, 46),
               "case": (232, 768, 442, 664, 489)},
}
LASER = (1.0, 0.62, 0.26)        # the hot spot and its cooling trail
LIT = (0.36, 0.95, 0.58)         # light inside the grooves while charging
LOW_GROOVE = (0.55, 0.12, 0.10)  # a groove tinted warm when the level is low
ETCH_SECONDS = 1.05
REFERENCE = 40.0
_outlines = {}


def outline(widget, markup):
    """Flattened glyph outlines for `markup`, centred, in units of the font size."""
    if markup in _outlines:
        return _outlines[markup]
    surface = cairo.RecordingSurface(cairo.CONTENT_ALPHA, None)
    cr = cairo.Context(surface)
    layout = PangoCairo.create_layout(cr)
    description = widget.get_pango_context().get_font_description().copy()
    description.set_absolute_size(REFERENCE * Pango.SCALE)
    description.set_weight(Pango.Weight.SEMIBOLD)
    layout.set_font_description(description)
    attributes = Pango.AttrList()
    attributes.insert(Pango.attr_letter_spacing_new(int(REFERENCE * .04 * Pango.SCALE)))
    attributes.insert(Pango.attr_font_features_new("tnum=1"))
    layout.set_attributes(attributes)
    layout.set_markup(markup, -1)
    ink, _ = layout.get_pixel_extents()
    cr.set_tolerance(.08)
    PangoCairo.layout_path(cr, layout)
    ox, oy = ink.x + ink.width / 2, ink.y + ink.height / 2
    shapes = []
    for kind, points in cr.copy_path_flat():
        if kind == cairo.PATH_CLOSE_PATH:
            shapes.append((kind, None))
        else:
            shapes.append((kind, ((points[0] - ox) / REFERENCE, (points[1] - oy) / REFERENCE)))
    _outlines[markup] = (shapes, ink.width / REFERENCE, ink.height / REFERENCE)
    return _outlines[markup]


class Surface:
    """A curved patch of the product: local (u, v) in camera units → screen pixels."""

    def __init__(self, transform, centre_x, centre_y, radius):
        self.scale, self.tx, self.ty = transform
        self.cx, self.cy, self.radius = centre_x, centre_y, radius

    def point(self, u, v):
        angle = max(-1.45, min(1.45, u / self.radius))
        x = self.cx + self.radius * math.sin(angle)
        return self.tx + x * self.scale, self.ty + (self.cy + v) * self.scale

    def facing(self, u):
        """How squarely the surface faces the viewer at `u` (1 centre … 0 edge)."""
        return max(0.0, math.cos(max(-1.45, min(1.45, u / self.radius))))


class Engraving:
    """One etched label on one surface, with its own etch-in and fade-out."""

    def __init__(self, owner):
        self.owner = owner
        self.markup = None
        self.previous = None
        self.etch = Tween(owner, 1, ETCH_SECONDS, ease_in_out_cubic)
        self.fade_old = Tween(owner, 0, .35, ease_out_cubic)
        self.visible = Tween(owner, 0, .32, ease_out_cubic)
        self.active = False

    def show(self, markup, active, delay=0.0):
        if not active:
            if self.active:
                self.active = False
                self.visible.to(0)
            return
        if not self.active:
            self.active = True
            self.markup = markup
            self.previous = None
            self.visible.snap(1)
            self.etch.snap(0)
            self.etch.to(1, delay=delay)
            return
        if markup != self.markup:
            # Re-etch: the old figure cools away while the laser cuts the new one.
            self.previous, self.markup = self.markup, markup
            self.fade_old.snap(1)
            self.fade_old.to(0)
            self.etch.snap(0)
            self.etch.to(1)


class PartGauge:
    """Battery state for one part."""

    def __init__(self, owner, kind, name):
        self.owner = owner
        self.kind = kind
        self.name = name
        self.known = None
        self.approximate = False
        self.charging = False
        self.glow = Tween(owner, 0, .8, ease_in_out_cubic)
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
    def low(self):
        return self.known is not None and self.known <= 20 and not self.charging

    @property
    def tick(self):
        return self.owner.tick

    def update(self, part, approximate=False, animate=True):
        self.known, self.approximate = part.level, approximate
        if part.charging != self.charging:
            self.charging = part.charging
            self.glow.to(1 if part.charging else 0, animate=animate)
        self.owner.describe()
        self.owner.refresh()

    def markup(self, side=None):
        if self.known is None:
            return None
        approx = "≈" if self.approximate else ""
        tag = f"<span size='62%' weight='bold'>{side}</span>  " if side else ""
        return f"{tag}{approx}{self.known}<span size='58%'>%</span>"


class BatteryLayer(Animated, Gtk.DrawingArea):
    """Laser-etches each battery level into the product's surface."""

    BREATH_SECONDS = 3.4

    def __init__(self, scene):
        Gtk.DrawingArea.__init__(self)
        self._init_animation()
        self.scene = scene
        scene.on_paint = self.queue_draw
        self.gauges = {kind: PartGauge(self, kind, name) for kind, name in
                       (("left", "Left earbud"), ("right", "Right earbud"), ("case", "Case"))}
        # Where each level can be engraved.
        self.slots = {name: Engraving(self) for name in
                      ("case", "case-left", "case-right", "stem-left", "stem-right")}
        self.interactive = False
        self.paths = {}
        self.rasters = {}
        self.breath_source = 0
        self.add_events(Gdk.EventMask.BUTTON_RELEASE_MASK)
        self.connect("draw", self._draw)
        self.connect("button-release-event", self._released)
        self.connect("realize", lambda *_: self._cursor())
        self.connect("map", lambda *_: self.refresh())
        self.connect("unmap", lambda *_: self._stop_breathing())
        self.describe()

    # -- state ----------------------------------------------------------------
    def refresh(self):
        """Match the engravings to where each part is and what it reports."""
        geometry = self.scene.geometry()
        seated = {kind: geometry[f"{kind}_out"] < .04 for kind in ("left", "right")}
        out = {kind: geometry[f"{kind}_out"] > .985 for kind in ("left", "right")}
        case = self.gauges["case"]
        self.slots["case"].show(case.markup(), case.known is not None, case.delay)
        for kind, side in (("left", "L"), ("right", "R")):
            gauge = self.gauges[kind]
            known = gauge.known is not None
            self.slots[f"case-{kind}"].show(gauge.markup(side), known and seated[kind], gauge.delay)
            self.slots[f"stem-{kind}"].show(gauge.markup(), known and out[kind], .1)
        breathing = any(gauge.charging for gauge in self.gauges.values()) and self.animating()
        if breathing and not self.breath_source:
            # A slow glow needs ~15 frames a second, not the display's full rate.
            self.breath_source = GLib.timeout_add(66, self._breathe)
        elif not breathing:
            self._stop_breathing()
        self.queue_draw()

    def _breathe(self):
        self.queue_draw()
        return GLib.SOURCE_CONTINUE

    def _stop_breathing(self):
        if self.breath_source:
            GLib.source_remove(self.breath_source)
            self.breath_source = 0

    def breathing(self):
        return bool(self.breath_source)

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

    # -- drawing --------------------------------------------------------------
    def _draw(self, widget, cr):
        geometry = self.scene.geometry()
        if any(abs(geometry[f"{kind}_out"] - .5) < .5 for kind in ("left", "right")) or \
                any(slot.active != self._wanted(name, geometry) for name, slot in self.slots.items()):
            self.refresh()
        source = PART_GEOMETRY["vector" if geometry["vector"] else "render"]
        case_t, left_t, right_t = geometry["transforms"]
        moment = now()
        breath = (math.sin(moment * 2 * math.pi / self.BREATH_SECONDS) + 1) / 2 if self.breathing() else .6

        # The case front: its own level in the middle, resting earbuds either side.
        x0, x1, seam, bottom, light = source["case"]
        scale = case_t[0]
        face = Surface(case_t, 500, light + 74, 560)
        size = max(34.0, 10.5 / max(scale, 1e-3))
        side_size = size * .78
        labels = [("case-left", self.gauges["left"], side_size), ("case", self.gauges["case"], size),
                  ("case-right", self.gauges["right"], side_size)]
        widths = {name: outline(self, slot.markup)[1] * text_size if (slot := self.slots[name]).markup else 0
                  for name, _, text_size in labels}
        gap = size * .9
        room = (x1 - x0) * .86
        total = widths["case"] + 2 * (max(widths["case-left"], widths["case-right"]) + gap)
        shrink = min(1.0, room / total) if total else 1.0
        positions = {"case": 0.0,
                     "case-left": -(widths["case"] / 2 + gap + widths["case-left"] / 2) * shrink,
                     "case-right": (widths["case"] / 2 + gap + widths["case-right"] / 2) * shrink}
        for name, gauge, text_size in labels:
            self._engrave(cr, self.slots[name], gauge, face, positions[name], 0, text_size * shrink,
                          breath, moment)

        # Stems: each level is etched just under the head, above the side mark.
        for kind, transform in (("left", left_t), ("right", right_t)):
            cx, top, tip, width = source[kind]
            stem = Surface(transform, cx, top + 16, width / 2)
            self._engrave(cr, self.slots[f"stem-{kind}"], self.gauges[kind], stem, 0, 0,
                          max(12.5, 9.5 / max(transform[0], 1e-3)), breath, moment)
        return False

    def _wanted(self, name, geometry):
        if name == "case":
            return self.gauges["case"].known is not None
        place, kind = name.split("-")
        if self.gauges[kind].known is None:
            return False
        out = geometry[f"{kind}_out"]
        return out < .04 if place == "case" else out > .985

    def _trace(self, cr, shapes, surface, u0, v0, size, dx=0.0, dy=0.0):
        """Lay the glyphs onto the surface; mapped paths are reused while nothing moves."""
        key = (id(shapes), round(surface.scale, 4), round(surface.tx, 2), round(surface.ty, 2),
               surface.cx, surface.cy, surface.radius, round(u0, 2), round(v0, 2), round(size, 3),
               round(dx, 2), round(dy, 2))
        path = self.paths.get(key)
        if path is None:
            cr.save()
            cr.identity_matrix()
            cr.new_path()
            self._map(cr, shapes, surface, u0, v0, size, dx, dy)
            path = cr.copy_path()
            cr.new_path()
            cr.restore()
            if len(self.paths) > 160:
                self.paths.clear()
            self.paths[key] = path
        cr.append_path(path)

    def _map(self, cr, shapes, surface, u0, v0, size, dx, dy):
        for kind, point in shapes:
            if kind == cairo.PATH_CLOSE_PATH:
                cr.close_path()
                continue
            x, y = surface.point(u0 + point[0] * size, v0 + point[1] * size)
            (cr.move_to if kind == cairo.PATH_MOVE_TO else cr.line_to)(x + dx, y + dy)

    def _cached(self, cr, markup, shapes, surface, u0, v0, size, tint):
        """A settled engraving, rasterised once: the groove, and its charging light apart."""
        key = (markup, round(surface.scale, 4), round(surface.tx, 1), round(surface.ty, 1),
               surface.cx, surface.cy, surface.radius, round(u0, 1), round(size, 2), tint,
               self.get_scale_factor())
        cached = self.rasters.get(key)
        if cached is None:
            cr.save()
            cr.new_path()
            self._trace(cr, shapes, surface, u0, v0, size)
            x0, y0, x1, y1 = cr.fill_extents()
            cr.new_path()
            cr.restore()
            margin = 6
            x, y = math.floor(x0) - margin, math.floor(y0) - margin
            width, height = math.ceil(x1) - x + margin, math.ceil(y1) - y + margin
            scale = self.get_scale_factor()
            layers = []
            for lit in (0.0, 1.0):
                image = cairo.ImageSurface(cairo.FORMAT_ARGB32, max(1, width * scale), max(1, height * scale))
                image.set_device_scale(scale, scale)
                context = cairo.Context(image)
                context.translate(-x, -y)
                if lit:
                    self._light(context, shapes, surface, u0, v0, size, 1.0)
                else:
                    self._groove(context, shapes, surface, u0, v0, size, 1.0, tint, 0.0)
                layers.append(image)
            if len(self.rasters) > 24:
                self.rasters.clear()
            cached = self.rasters[key] = (*layers, x, y)
        return cached

    def _light(self, cr, shapes, surface, u0, v0, size, amount):
        px = max(.55, min(1.1, surface.scale * size * .045))
        self._trace(cr, shapes, surface, u0, v0, size)
        cr.set_source_rgba(*LIT, .82 * amount)
        cr.fill_preserve()
        for width, alpha in ((px * 5, .07), (px * 2.8, .13)):
            cr.set_line_width(width)
            cr.set_source_rgba(*LIT, alpha * amount)
            cr.stroke_preserve()
        cr.new_path()

    def _band(self, cr, surface, u_from, u_to, v0, half):
        """A clip region between two u positions, following the surface's curve."""
        steps = 10
        for index in range(steps + 1):
            u = u_from + (u_to - u_from) * index / steps
            x, y = surface.point(u, v0 - half)
            (cr.move_to if index == 0 else cr.line_to)(x, y)
        for index in range(steps, -1, -1):
            u = u_from + (u_to - u_from) * index / steps
            cr.line_to(*surface.point(u, v0 + half))
        cr.close_path()

    def _groove(self, cr, shapes, surface, u0, v0, size, depth, tint, lit):
        """Light the letters as cut into a surface lit from above."""
        px = max(.55, min(1.1, surface.scale * size * .045))
        # Lower lip catches the light…
        self._trace(cr, shapes, surface, u0, v0, size, 0, px)
        cr.set_source_rgba(1, 1, 1, .7 * depth)
        cr.fill()
        # …the cut itself is shaded, darker under its upper wall.
        self._trace(cr, shapes, surface, u0, v0, size)
        top = surface.point(u0, v0 - size * .5)[1]
        bottom = surface.point(u0, v0 + size * .5)[1]
        groove = cairo.LinearGradient(0, top, 0, bottom)
        groove.add_color_stop_rgba(0, *tint, .70 * depth)
        groove.add_color_stop_rgba(1, *tint, .44 * depth)
        cr.set_source(groove)
        cr.fill()
        if lit > .01:
            # Charging light glows up from inside the cut.
            self._light(cr, shapes, surface, u0, v0, size, lit * depth)
        # A hairline of shadow along the upper wall.
        cr.save()
        self._trace(cr, shapes, surface, u0, v0, size)
        cr.clip()
        self._trace(cr, shapes, surface, u0, v0, size, 0, px * .9)
        cr.set_fill_rule(cairo.FILL_RULE_EVEN_ODD)
        self._trace(cr, shapes, surface, u0, v0, size)
        cr.set_source_rgba(0, 0, 0, .35 * depth)
        cr.fill()
        cr.restore()

    def _engrave(self, cr, slot, gauge, surface, u0, v0, size, breath, moment):
        visible = slot.visible.value
        if visible <= .01 or not slot.markup:
            return
        depth = visible * (.72 if gauge.approximate else 1.0)
        tint = mix(INK, LOW_GROOVE, 1.0 if gauge.low else 0.0)
        lit = gauge.glow.value * (.55 + .45 * breath)
        shapes, width, height = outline(self, slot.markup)
        half_w, half_h = width * size / 2, height * size / 2
        pad = size * .25

        if slot.previous and slot.fade_old.value > .01:
            old, _, _ = outline(self, slot.previous)
            self._groove(cr, old, surface, u0, v0, size, depth * slot.fade_old.value, tint, lit)

        progress = slot.etch.value
        if progress >= 1:
            base, glow, x, y = self._cached(cr, slot.markup, shapes, surface, u0, v0, size, tint)
            cr.set_source_surface(base, x, y)
            cr.paint_with_alpha(depth)
            if lit > .01:
                cr.set_source_surface(glow, x, y)
                cr.paint_with_alpha(depth * lit)
            return
        if progress <= 0:
            return
        front = u0 - half_w - pad + (2 * half_w + 2 * pad) * progress
        cr.save()
        self._band(cr, surface, u0 - half_w - pad, front, v0, half_h + pad)
        cr.clip()
        self._groove(cr, shapes, surface, u0, v0, size, depth, tint, lit)
        cr.restore()

        # The freshly cut stretch is still hot and cools from amber to the groove.
        heat = size * 1.1
        cr.save()
        self._band(cr, surface, max(u0 - half_w - pad, front - heat), front, v0, half_h + pad)
        cr.clip()
        start = surface.point(front - heat, v0)[0]
        end = surface.point(front, v0)[0]
        glow = cairo.LinearGradient(start, 0, end, 0)
        glow.add_color_stop_rgba(0, *LASER, 0)
        glow.add_color_stop_rgba(1, *LASER, .95 * visible)
        self._trace(cr, shapes, surface, u0, v0, size)
        cr.set_source(glow)
        cr.fill()
        cr.restore()

        # The laser head rasters up and down as it travels.
        if -half_w - pad < front - u0 < half_w + pad:
            v = v0 + half_h * .95 * math.sin(moment * 46)
            x, y = surface.point(front, v)
            facing = surface.facing(front)
            halo = cairo.RadialGradient(x, y, 0, x, y, max(5.0, size * surface.scale * .45))
            halo.add_color_stop_rgba(0, 1, .95, .85, .95 * visible * facing)
            halo.add_color_stop_rgba(.25, *LASER, .55 * visible * facing)
            halo.add_color_stop_rgba(1, *LASER, 0)
            cr.set_source(halo)
            cr.arc(x, y, max(5.0, size * surface.scale * .45), 0, 2 * math.pi)
            cr.fill()
            cr.arc(x, y, max(.9, size * surface.scale * .035), 0, 2 * math.pi)
            cr.set_source_rgba(1, 1, 1, visible)
            cr.fill()
            # Sparks fly off the cut and fade within a few frames.
            reach = size * surface.scale * .7
            for index in range(7):
                age = (moment * 6.5 + index * .143) % 1
                angle = -math.pi / 2 + (((index * 0.618) % 1) - .5) * 2.4
                distance = reach * age * (.6 + .4 * ((index * .37) % 1))
                sx = x + math.cos(angle) * distance
                sy = y + math.sin(angle) * distance + reach * .5 * age * age
                cr.arc(sx, sy, max(.5, size * surface.scale * .02) * (1 - age), 0, 2 * math.pi)
                cr.set_source_rgba(1, .8 + .2 * (1 - age), .5, .9 * (1 - age) * visible)
                cr.fill()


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
