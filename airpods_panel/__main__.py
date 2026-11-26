"""Run FreePods with the system Python on Pop!_OS."""

import argparse
import sys


def main():
    parser = argparse.ArgumentParser(prog="freepods", description="FreePods — AirPods controls for Linux")
    parser.add_argument("--demo", action="store_true", help="Open the animation preview")
    parser.parse_args()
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
