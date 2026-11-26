"""Run Stemlight with the system Python on Pop!_OS."""

import argparse
import logging
import os
import sys


def main():
    parser = argparse.ArgumentParser(prog="stemlight", description="Stemlight — AirPods controls for Linux")
    parser.add_argument("--demo", action="store_true", help="Open the animation preview")
    parser.add_argument("--background", action="store_true",
                        help="Start without opening a window (used at login)")
    parser.add_argument("--quit", action="store_true", help="Quit a running Stemlight")
    parser.add_argument("--debug", action="store_true",
                        help="Log connection, protocol and routing details to stderr (or set STEMLIGHT_DEBUG=1)")
    args = parser.parse_args()
    debug = args.debug or os.environ.get("STEMLIGHT_DEBUG") == "1"
    logging.basicConfig(level=logging.DEBUG if debug else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        gi.require_version("GdkPixbuf", "2.0")
        from .ui import Application
    except (ImportError, ValueError) as error:
        print(f"Could not load GTK 3 ({error}). Check the dependencies in README.", file=sys.stderr)
        return 1
    return Application().run(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
