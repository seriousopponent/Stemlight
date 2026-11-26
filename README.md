# FreePods

A native GTK app for using AirPods on Linux. Check each earbud’s battery, drag between listening modes and move playback between an Apple device and your computer. Developed on Pop!_OS 24.04 with AirPods Pro 3.

![FreePods preview showing an open charging case, earbud battery levels and listening modes](docs/preview.png)

## Run

On Pop!_OS or Ubuntu with PipeWire, install the runtime dependencies and open the app from the checkout.

```sh
sudo apt install bluez python3-gi gir1.2-gtk-3.0 librsvg2-common python3-cryptography pulseaudio-utils
./run.sh
```

Pair your AirPods in the desktop’s Bluetooth settings and open **Live**. To explore the controls and independent lid and earbud animations without connecting to a device, run `./run.sh --demo`. Preview battery percentages are sample data.

To install the application menu entry and a desktop shortcut, keep the checkout in place and run the installer as your normal user.

```sh
python3 tools/install_desktop.py --desktop
```

Open **FreePods** from the application menu or run `~/.local/bin/freepods`.

## Controls

- **Listening mode.** Drag the slider, use the arrow keys or select a mode in the list. A drag sends one request on release. The app distinguishes pending and confirmed selections, retries delayed commands and exposes **Retry** if the accessory does not confirm. **Off** appears when supported.
- **Battery and position.** The control channel reports charge and earbud position. Nearby Bluetooth advertisements can supply approximate levels. **Detect case lid** enables Bluetooth scanning. The app associates rotating addresses with the paired device using an identity key held in memory. Unknown values appear as a dash.
- **Case and connection.** With lid detection on, a confirmed closed case with both buds inside pauses local AirPods playback and releases the connection. Reopening or removing an earbud allows the control channel to reconnect. **Connect audio** opens the audio profile manually. **Disconnect** suspends automatic reconnection for the session.
- **Automatic switching.** Start audible playback in an MPRIS player to take over from another device. FreePods checks the player’s process and live audio stream before moving it. Playback already running at startup does not request a handoff. Another device can take over when it reports actual playback. Muted scrolling depends on the media activity that the phone reports. A call or explicit request to switch back takes priority.
- **Speaker handoff.** With WirePlumber 0.5, PipeWire, `pactl`, `pw-cli` and `setpriv`, FreePods temporarily parks the built-in speaker output while waiting for the AirPods. Other sounds directed there are also silent during that interval. The speaker becomes available again once the player’s streams reach the AirPods, or when switching is disabled or the app closes.

- **Desktop battery and alerts.** While the control channel is connected, FreePods reports the emptier earbud’s level to BlueZ, so it appears in the desktop’s Bluetooth and power menus. An earbud at 20 % or below outside the case triggers one notification until it charges or recovers.
- **Run in background.** Keeps battery reporting, alerts and switching active after the window closes, and starts FreePods without a window at login. Reopen it from the application menu. Press Ctrl+Q or run `freepods --quit` to stop it.

### Setting up automatic switching

Open **Live → Automatic switching**. If **Set up** appears, it offers to change the BlueZ DeviceID for simultaneous connections with Apple devices. The optional setup asks for administrator authorization through `pkexec`, backs up `/etc/bluetooth/main.conf` to `main.conf.freepods.bak` and restarts Bluetooth. Existing Bluetooth connections briefly disconnect. A failed restart restores the previous configuration.

AirPods decide which events to report. FreePods sends the computer’s Bluetooth name after a handoff. In a live iPhone test the iOS banner still read “Moved to iPhone” while audio was playing from Linux. Not every app exposes MPRIS or the process information needed for automatic switching. The setting is stored in `~/.config/freepods/preferences.json`. Preferences saved under `~/.config/airpods-panel` by earlier versions move there automatically.

## Artwork and development

The public build includes original scalable illustrations of the case and earbuds. The app animates the lid, each earbud and the focus position independently, respects the desktop’s reduced-motion preference and stops animating when hidden. A complete locally rendered product pack is also supported. Its optional Blender recipe lives in `tools/render_product.py`. See [third-party notices](THIRD_PARTY_NOTICES.md) for sources and redistribution details.

The product view uses artwork rendered from [Rare UI’s Fluid Orb](https://www.rareui.com/components/fluidorb). The frame is bundled so GTK can show it offline. Listening controls, battery readouts and connection settings sit beside the case on a wide screen and below it on a narrow one. The keyboard-accessible selector and battery transitions draw on [Rare UI](https://www.rareui.com/).

```sh
dbus-run-session -- env AIRPODS_TEST_PRIVATE_BUS=1 /usr/bin/python3 -m unittest discover -s tests -v
GDK_BACKEND=x11 /usr/bin/python3 tools/preview.py /tmp/freepods-preview
```

Run UI tests within a graphical session. Start the app with `--debug` (or `FREEPODS_DEBUG=1`) to log control-channel packets, scanning and switching decisions to stderr; identity keys are never logged. Set `FREEPODS_TEST_PIPEWIRE=1` to include the live PipeWire handoff test, which creates temporary test outputs.

FreePods is licensed under [GPL-3.0](LICENSE). AirPods is a trademark of Apple Inc. FreePods is an independent project.
