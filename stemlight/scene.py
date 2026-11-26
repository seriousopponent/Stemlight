"""Independent product motions using high-resolution renders of the product model."""
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from .illustration import frame_svg
from gi.repository import Gtk

ASSETS = Path(__file__).with_name("assets")

def ease(value):
    return value * value * (3 - 2 * value)


def detachment(position):
    """How far a pod has left its socket; it stays registered to the case until clear of the rim."""
    return ease(min(1, max(0, (position - .45) / .55)))


def blend(a, b, amount):
    return tuple(x + (y - x) * amount for x, y in zip(a, b))


def composition(width, height, left, right, focus):
    """Canvas transforms (scale, x, y); all source frames share a 1000 × 800 camera."""
    scale = min(width / 1000, height / 800)
    centered = (scale, (width - 1000 * scale) / 2, (height - 800 * scale) / 2)
    small = min(scale * .48, width * .22 / 600)
    aside = (small, width * .17 - 500 * small, height * .73 - 500 * small)
    case = blend(centered, aside, focus)
    layers = [case]
    for position, other, center, sign in ((left, right, (271, 192), -1),
                                          (right, left, (709, 199), 1)):
        solo = min(height * .80, width * .65, 450)
        paired = min(height * .72, width * .40, 410)
        size = (solo + (paired - solo) * other) / 282
        target = (size, width * (.61 + sign * .16 * other) - center[0] * size,
                  height * .43 - center[1] * size)
        # Keep a seated pod registered to the case until it has cleared the rim.
        layers.append(blend(case, target, detachment(position)))
    return layers


@dataclass
class Motion:
    origin: float
    target: float
    starts: float = 0
    duration: float = 0

    def sample(self, now):
        if not self.duration:
            return self.target
        progress = min(1, max(0, (now - self.starts) / self.duration))
        return self.origin + (self.target - self.origin) * ease(progress)

    def done(self, now):
        return now >= self.starts + self.duration

    def move(self, target, now, duration, delay=0):
        if self.target == target:
            return
        current = self.sample(now)
        self.origin, self.target = current, target
        self.starts = now + delay
        self.duration = duration * abs(target - current) ** 0.45

    def snap(self, value):
        self.origin = self.target = value
        self.starts = self.duration = 0


class ProductScene(Gtk.Overlay):
    def __init__(self):
        super().__init__()
        stage = Gtk.Box()
        stage.set_size_request(300, 300)
        self.add(stage)
        self.set_hexpand(True)
        self.get_accessible().set_name("AirPods case and earbud positions")
        self.lid = Motion(0, 0)
        self.left = Motion(0, 0)
        self.right = Motion(0, 0)
        self.power = Motion(0, 0)
        self.focus = Motion(0, 0)
        self.channels = (self.lid, self.left, self.right, self.power, self.focus)
        self.tick = None
        self.rendered_size = None
        self.layers = []
        self.providers = []
        self.geometry_providers = []
        self.product_dir = ASSETS / "product"
        groups = ("case", "left", "right", "seated-left", "seated-right")
        files = [f"{g}-{i:02}.png" for g in groups for i in range(41)]
        files.extend(("focus-left-40.png", "focus-right-40.png"))
        self.vector_cache = None
        if not all((self.product_dir / name).is_file() for name in files):
            self.vector_cache = TemporaryDirectory(prefix="stemlight-art-")
            self.connect("destroy", lambda *_: self.vector_cache.cleanup())
        for _ in range(3):
            layer = Gtk.Box(hexpand=True, vexpand=True)
            provider = Gtk.CssProvider()
            geometry = Gtk.CssProvider()
            layer.get_style_context().add_class('product-layer')
            layer.get_style_context().add_provider(provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            layer.get_style_context().add_provider(geometry, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
            self.add_overlay(layer)
            self.set_overlay_pass_through(layer, True)
            self.layers.append(layer)
            self.providers.append(provider)
            self.geometry_providers.append(geometry)
        self.keys = [None] * 3
        self.on_paint = None  # called after every painted frame, for attached overlays
        self.geometry_keys = [None] * 3
        self.connect("size-allocate", self._resized)
        self.connect("map", lambda _: self._paint())
        self.connect("unmap", self._unmap)
        self.get_settings().connect("notify::gtk-enable-animations", self._animation_preference)

    def _unmap(self, widget):
        if self.tick is not None:
            self.remove_tick_callback(self.tick)
            self.tick = None
        for motion in self.channels:
            motion.snap(motion.target)

    def _animation_preference(self, settings, spec):
        if not settings.get_property("gtk-enable-animations"):
            self._unmap(self)
            self._paint()

    def _time(self):
        clock = self.get_frame_clock()
        return clock.get_frame_time() / 1_000_000 if clock else 0

    def set_dark(self, dark):
        pass  # Transparent product layers follow the surrounding native surface.

    def pose(self, lid=None, left=None, right=None, charging=None, *, animate=True):
        now = self._time()
        animate = animate and self.get_mapped() and self.get_settings().get_property("gtk-enable-animations")
        wait = 0.25 if lid is True and self.lid.sample(now) < 0.4 else 0
        close_wait = 0.45 if lid is False and (left is True and self.left.sample(now) > .05 or right is True and self.right.sample(now) > .05) else 0
        for motion, target, duration, delay in (
            (self.lid, lid, 0.55 if lid else 0.42, close_wait),
            (self.left, None if left is None else not left, 0.58, wait),
            (self.right, None if right is None else not right, 0.58, wait),
            (self.power, charging, 0.20, 0),
        ):
            if target is None:
                continue
            if animate:
                motion.move(float(target), now, duration, delay)
            else:
                motion.snap(float(target))
        focus = float(bool(self.left.target or self.right.target))
        if animate:
            self.focus.move(focus, now, .7, wait)
        else:
            self.focus.snap(focus)
        if animate and self.tick is None and any(not motion.done(now) for motion in self.channels):
            self.tick = self.add_tick_callback(self._frame)
        self._paint()

    def _frame(self, widget, clock):
        self._paint()
        if all(motion.done(self._time()) for motion in self.channels):
            self.tick = None
            return False
        return True

    def _resized(self, widget, allocation):
        size = (allocation.width, allocation.height)
        if size != self.rendered_size:
            self.rendered_size = size
            # Native CSS paints the full-resolution PNG in device pixels and
            # contains it inside the allocation without changing layout requests.
            self._paint()

    def _layer(self, index, group, value, transform):
        number = min(40, max(0, round(value * 40)))
        key = (group, number)
        if self.keys[index] != key:
            self.keys[index] = key
            art = f'focus-{group}' if group in ('left', 'right') and number == 40 else group
            uri = self.art_path(art, number).as_uri()
            self.providers[index].load_from_data((
                '.product-layer { background-image: url("' + uri + '"); '
                'background-repeat: no-repeat; }'
            ).encode())
        scale, x, y = transform
        source_width, source_height = 1000, 800
        if group in ('left', 'right') and number == 40:
            # Cropped 3× textures share the full-size frames' camera coordinates.
            x0, y0, source_width, source_height = (158, 38, 230, 310) if group == 'left' else (594, 46, 232, 306)
            x, y = x + x0 * scale, y + y0 * scale
        geometry = tuple(round(value, 2) for value in (source_width * scale, source_height * scale, x, y))
        if self.geometry_keys[index] != geometry:
            self.geometry_keys[index] = geometry
            width, height, x, y = geometry
            self.geometry_providers[index].load_from_data((
                f'.product-layer {{ background-size: {width}px {height}px; '
                f'background-position: {x}px {y}px; }}').encode())

    def geometry(self):
        """The current camera transforms and part positions, following the animation."""
        now = self._time()
        opened, left, right = (motion.sample(now) for motion in self.channels[:3])
        allocation = self.get_allocation()
        return {"transforms": composition(allocation.width, allocation.height, left, right,
                                          self.focus.sample(now)),
                "lid": opened, "left_out": detachment(left), "right_out": detachment(right),
                "vector": self.vector_cache is not None}

    def art_path(self, art, number):
        """The image for one frame: the local render, or the generated vector artwork."""
        if self.vector_cache:
            file = Path(self.vector_cache.name) / f'{art}-{number:02}.svg'
            if not file.exists():
                file.write_text(frame_svg(art, number), encoding='utf-8')
            return file
        return self.product_dir / f'{art}-{number:02}.png'

    def _paint(self):
        now = self._time()
        opened, left, right = (motion.sample(now) for motion in self.channels[:3])
        allocation = self.get_allocation()
        transforms = composition(allocation.width, allocation.height, left, right, self.focus.sample(now))
        self._layer(0, "case", opened, transforms[0])
        self._layer(1, "seated-left" if left < .001 else "left", opened if left < .001 else left, transforms[1])
        self._layer(2, "seated-right" if right < .001 else "right", opened if right < .001 else right, transforms[2])
        if self.on_paint:
            self.on_paint()
