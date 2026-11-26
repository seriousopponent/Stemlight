# Stemlight

A native GTK app for using AirPods on Linux. Check each earbud’s battery, drag between listening modes and move playback between an Apple device and your computer. Developed on Pop!_OS 24.04 with AirPods Pro 3.

![Stemlight preview showing an open charging case, earbud battery levels and listening modes](docs/preview.png)

## Run

On Pop!_OS or Ubuntu with PipeWire, install the runtime dependencies and open the app from the checkout.

```sh
sudo apt install bluez python3-gi python3-gi-cairo gir1.2-gtk-3.0 librsvg2-common python3-cryptography pulseaudio-utils
./run.sh
```

Pair your AirPods in the desktop’s Bluetooth settings and open Stemlight. To explore the controls without connecting to a device, run `./run.sh --demo` or turn on **Preview** in the menu; click the case to open it, a side of the case to take out an earbud, or an earbud to put it back. Preview battery percentages are sample data.

To install the application menu entry and a desktop shortcut, keep the checkout in place and run the installer as your normal user.

```sh
python3 tools/install_desktop.py --desktop
```

Open **Stemlight** from the application menu or run `~/.local/bin/stemlight`.

## Controls

Stemlight uses a dark interface built for GTK. The battery levels, the listening-mode selector and the product view animate only while something changes and follow the desktop’s reduced-motion setting. Messages appear only when something needs attention. Settings and connection actions live in the menu at the top right.

- **Listening mode.** Click a mode, drag the pill or use the arrow keys. A drag sends one request on release. The pill pulses while the earbuds confirm a change, shakes if they do not, and a **Retry** button appears. **Off** appears when supported.
- **Battery and position.** Levels are laser-etched into the product. While the earbuds rest in the case, its front carries all three: L, the case and R. Take an earbud out and its figure fades from the case and is etched into its stem, wrapped around the curve. A new reading is cut in by a rastering laser that leaves a cooling amber trail; while charging, the grooves glow green from inside, and a low level tints them red. Nearby Bluetooth advertisements can supply approximate levels, etched shallower and marked ≈. **Detect case lid** enables Bluetooth scanning. The app associates rotating addresses with the paired device using an identity key held in memory.
- **Case and connection.** With lid detection on, a confirmed closed case with both buds inside pauses local AirPods playback and releases the connection. Reopening or removing an earbud allows the control channel to reconnect. **Connect audio** opens the audio profile manually. **Disconnect** suspends automatic reconnection for the session.
- **Automatic switching.** Start audible playback in an MPRIS player to take over from another device. Stemlight checks the player’s process and live audio stream before moving it. Playback already running at startup does not request a handoff. Another device can take over when it reports actual playback. Muted scrolling depends on the media activity that the phone reports. A call or explicit request to switch back takes priority.
- **Speaker handoff.** With WirePlumber 0.5, PipeWire, `pactl`, `pw-cli` and `setpriv`, Stemlight temporarily parks the built-in speaker output while waiting for the AirPods. Other sounds directed there are also silent during that interval. The speaker becomes available again once the player’s streams reach the AirPods, or when switching is disabled or the app closes.

- **Desktop battery and alerts.** While the control channel is connected, Stemlight reports the emptier earbud’s level to BlueZ, so it appears in the desktop’s Bluetooth and power menus. An earbud at 20 % or below outside the case triggers one notification until it charges or recovers.
- **Run in background.** Keeps battery reporting, alerts and switching active after the window closes, and starts Stemlight without a window at login. Reopen it from the application menu. Press Ctrl+Q or run `stemlight --quit` to stop it.

### Setting up automatic switching

Open the menu and turn on **Automatic switching**. If **Set up** appears, it offers to change the BlueZ DeviceID for simultaneous connections with Apple devices. The optional setup asks for administrator authorization through `pkexec`, backs up `/etc/bluetooth/main.conf` to `main.conf.stemlight.bak` and restarts Bluetooth. Existing Bluetooth connections briefly disconnect. A failed restart restores the previous configuration.

AirPods decide which events to report. Stemlight sends the computer’s Bluetooth name after a handoff. In a live iPhone test the iOS banner still read “Moved to iPhone” while audio was playing from Linux. Not every app exposes MPRIS or the process information needed for automatic switching. The setting is stored in `~/.config/stemlight/preferences.json`. Preferences saved by earlier versions (FreePods, AirPods Panel) move there automatically.

## Artwork and development

The public build includes original scalable illustrations of the case and earbuds. The app animates the lid, each earbud and the focus position independently, respects the desktop’s reduced-motion preference and stops animating when hidden. A complete locally rendered product pack is also supported. Its optional Blender recipe lives in `tools/render_product.py`. See [third-party notices](THIRD_PARTY_NOTICES.md) for sources and redistribution details.

On a wide window the controls stay centred beneath the product; on a narrow one they shrink to fit. The interface uses the desktop font and switches GTK to its dark theme for its own window.

```sh
dbus-run-session -- env STEMLIGHT_TEST_PRIVATE_BUS=1 /usr/bin/python3 -m unittest discover -s tests -v
GDK_BACKEND=x11 /usr/bin/python3 tools/preview.py /tmp/stemlight-preview
```

Run UI tests within a graphical session. Start the app with `--debug` (or `STEMLIGHT_DEBUG=1`) to log control-channel packets, scanning and switching decisions to stderr; identity keys are never logged. Set `STEMLIGHT_TEST_PIPEWIRE=1` to include the live PipeWire handoff test, which creates temporary test outputs.

Stemlight is licensed under [GPL-3.0](LICENSE). AirPods is a trademark of Apple Inc. Stemlight is an independent project.
