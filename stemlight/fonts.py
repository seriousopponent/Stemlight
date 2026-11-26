"""Make the bundled Inter typeface available to this process only."""

import ctypes
import ctypes.util
import logging
from pathlib import Path

log = logging.getLogger("stemlight.fonts")
FONTS = Path(__file__).with_name("assets") / "fonts"
FAMILY = "Inter Variable"
_registered = False


def register():
    """Add the bundled fonts to fontconfig's application set, once."""
    global _registered
    if _registered:
        return True
    library = ctypes.util.find_library("fontconfig")
    if not library:
        log.info("fontconfig not found; using the desktop font")
        return False
    fontconfig = ctypes.CDLL(library)
    fontconfig.FcConfigAppFontAddFile.argtypes = (ctypes.c_void_p, ctypes.c_char_p)
    added = all(fontconfig.FcConfigAppFontAddFile(None, str(path).encode())
                for path in sorted(FONTS.glob("*.ttf")))
    if not added:
        log.info("Could not load the bundled fonts; using the desktop font")
        return False
    try:
        import gi
        gi.require_version("PangoCairo", "1.0")
        gi.require_version("PangoFc", "1.0")
        from gi.repository import PangoCairo
        font_map = PangoCairo.FontMap.get_default()
        if hasattr(font_map, "config_changed"):
            font_map.config_changed()
    except (ImportError, ValueError):
        pass
    _registered = True
    return True
