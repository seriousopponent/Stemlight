"""BlueZ device state and a user-space AAP connection for the selected device."""

import errno
import itertools
import logging
import os
import queue
import select
import socket
import threading
import time
from dataclasses import dataclass

from gi.repository import Gio, GLib

from .battery import BatteryProvider, headline_level
from .protocol import (
    AAP_PSM, AAP_UUID, FEATURES, FEATURES_ACK, HANDSHAKE, HANDSHAKE_ACK,
    NOTIFICATIONS, Accessory, mode_command, read_proximity, reported_mode,
    PROXIMITY_KEY_REQUEST, proximity_irk, resolves_address,
)

BLUEZ = "org.bluez"
DEVICE = f"{BLUEZ}.Device1"
ADAPTER = f"{BLUEZ}.Adapter1"
TRANSPORT = f"{BLUEZ}.MediaTransport1"
AUDIO_SINK = "0000110b-0000-1000-8000-00805f9b34fb"
MANAGER = "org.freedesktop.DBus.ObjectManager"
PROPERTIES = "org.freedesktop.DBus.Properties"
log = logging.getLogger("stemlight.bluetooth")


def describe(packet):
    # Identity-key replies carry the accessory's IRK; never write it to a log.
    return "<identity key reply>" if packet[4:6] == b"\x31\0" else packet.hex(" ")


@dataclass(frozen=True)
class Device:
    path: str
    name: str
    address: str
    adapter: str
    connected: bool
    audio_connected: bool = False


class ControlLink:
    def __init__(self, address, adapter, callback):
        self.address = address
        self.adapter = adapter
        self.callback = callback
        self.stopped = threading.Event()
        self.commands = queue.PriorityQueue(maxsize=32)
        self.command_sequence = itertools.count()
        # The worker sleeps in select() until the accessory, a queued command
        # or close() wakes it, instead of polling the socket several times a second.
        self.wake_reader, self.wake_writer = socket.socketpair()
        self.wake_reader.setblocking(False)
        self.wake_writer.setblocking(False)
        self.thread = threading.Thread(target=self._run, name="airpods-aap", daemon=True)
        self.thread.start()

    def close(self):
        self.stopped.set()
        self._wake()
        self.wake_writer.close()

    def _wake(self):
        try:
            self.wake_writer.send(b"\0")
        except OSError:
            # Closed, or already holding unread wake bytes.
            pass

    def _wait(self, channel, timeout):
        """Return True when the channel is readable; drain any wake-up bytes."""
        readable, _, _ = select.select([channel, self.wake_reader], [], [], timeout)
        if self.wake_reader in readable:
            try:
                while self.wake_reader.recv(64):
                    pass
            except OSError:
                pass
        return channel in readable

    def send_mode(self, mode):
        return self.send_packet(mode_command(mode))

    def send_packet(self, packet):
        try:
            priority = 0 if packet[4:5] == b'\x09' else 1
            self.commands.put_nowait((priority, next(self.command_sequence), packet))
        except queue.Full:
            return False
        self._wake()
        return True

    def _deliver(self, kind, value):
        def deliver():
            if not self.stopped.is_set():
                self.callback(self, kind, value)
            return GLib.SOURCE_REMOVE
        GLib.idle_add(deliver)

    def _run(self):
        try:
            with socket.socket(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, socket.BTPROTO_L2CAP) as channel:
                channel.setblocking(False)
                if self.adapter:
                    channel.bind((self.adapter, 0))
                status = channel.connect_ex((self.address, AAP_PSM))
                deadline = time.monotonic() + 8
                while status in (errno.EINPROGRESS, errno.EALREADY, errno.EWOULDBLOCK):
                    if self.stopped.is_set():
                        return
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("AirPods control connection timed out.")
                    if select.select([self.wake_reader], [channel], [], remaining)[1]:
                        status = channel.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                if status:
                    raise OSError(status, os.strerror(status))
                if self.stopped.is_set():
                    return
                log.info("Control channel connected to %s", self.address)
                self._session(channel)
        except OSError as error:
            log.info("Control channel to %s closed: %s", self.address, error.strerror or error)
            self._deliver("closed", error.strerror or str(error))
        except Exception as error:  # noqa: BLE001 - a dead worker must still trigger a reconnect
            log.exception("Control worker for %s failed", self.address)
            self._deliver("closed", f"Unexpected control error: {error}")
        finally:
            self.wake_reader.close()

    def _session(self, channel):
        accessory = Accessory()
        ready = False
        phase = "handshake"
        deadline = time.monotonic() + 4
        channel.sendall(HANDSHAKE)
        refresh_at = time.monotonic() + 15
        while not self.stopped.is_set():
            if ready:
                while True:
                    try:
                        _, _, command = self.commands.get_nowait()
                    except queue.Empty:
                        break
                    log.debug("→ %s", describe(command))
                    channel.sendall(command)
                    refresh_at = time.monotonic() + 15
                if time.monotonic() >= refresh_at:
                    # Some buds close an idle control-only session while a
                    # second host plays. Refresh the telemetry subscription.
                    channel.sendall(NOTIFICATIONS)
                    refresh_at = time.monotonic() + 15
            # Sleep until the next protocol deadline unless something arrives.
            wake_at = refresh_at if ready else deadline
            if not ready or phase != "listening":
                wake_at = min(wake_at, deadline)
            packet = None
            if self._wait(channel, max(0.0, wake_at - time.monotonic())):
                try:
                    packet = channel.recv(4096)
                except (BlockingIOError, InterruptedError, socket.timeout):
                    packet = None
                if packet == b"":
                    raise OSError("AirPods control channel closed.")
                if packet:
                    log.debug("← %s", describe(packet))
            if packet and len(packet) >= 6 and packet[4] in (9, 0x0e, 0x11, 0x2e):
                self._deliver("packet", packet)
            if packet and (irk := proximity_irk(packet)) is not None:
                self._deliver("identity", irk)
            now = time.monotonic()
            if phase == "handshake":
                if packet and packet.startswith(HANDSHAKE_ACK):
                    channel.sendall(FEATURES)
                    phase, deadline = "features", now + 0.8
                elif now >= deadline:
                    raise OSError("AirPods did not respond to the control handshake.")
            elif phase == "features" and (now >= deadline or (packet and packet.startswith(FEATURES_ACK))):
                channel.sendall(NOTIFICATIONS)
                phase, deadline = "notifications", now + 2
            elif phase == "notifications" and now >= deadline:
                channel.sendall(NOTIFICATIONS)
                phase, deadline = "listening", now + 3
            elif phase == "listening" and not ready and now >= deadline:
                raise OSError("AirPods did not send a control notification.")
            if packet and phase not in ("handshake", "features"):
                changed = accessory.update(packet)
                # The feature reply confirms a working two-way AAP session.
                # During iPad playback the buds can remain silent about battery
                # and mode. Keep listening instead of reopening a healthy link.
                feature_reply = packet.startswith(FEATURES_ACK)
                if not ready and (changed or feature_reply):
                    log.info("Control channel ready")
                    ready = True
                    self._deliver("ready", True)
                # An unchanged value is still a fresh response to a repeated command.
                # State deduplication must not swallow the request's acknowledgement.
                if (mode := reported_mode(packet)) is not None:
                    self._deliver("mode", mode)
                if changed:
                    self._deliver("telemetry", accessory.state)


class Bluetooth:
    def __init__(self, on_devices, on_control, on_advertisement):
        self.on_devices = on_devices
        self.on_control = on_control
        self.on_advertisement = on_advertisement
        self.bus = None
        self.objects = {}
        self.subscriptions = []
        self.selected = None
        self.available = False
        self.active = False
        self.lid_detection = True
        self.link = None
        self.link_address = None
        self.ready = False
        self.scan_path = None
        self.scan_wanted = None
        self.scan_pending = False
        self.scan_blocked = None
        self.closed = False
        self.routing = None
        self.reconnect_timer = 0
        self.reconnect_attempts = 0
        self.connection_requests = {}
        self.manual_disconnects = set()
        # Only obtained over the selected, paired accessory's AAP channel.
        # Keep in memory across a disconnect so its final lid broadcast works.
        self.resolving_keys = {}
        self.case_lids = {}
        self.case_positions = {}
        self.case_position_times = {}
        self.parked = set()
        self.case_timer = 0
        # AAP reports both buds outside the case: lid broadcasts are irrelevant
        # until one returns, so LE scanning can stop to save power.
        self.pods_out = False
        self.battery = None

    def start(self):
        try:
            self.bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        except GLib.Error:
            self._publish()
            return
        signals = (
            (BLUEZ, MANAGER, "InterfacesAdded", self._added),
            (BLUEZ, MANAGER, "InterfacesRemoved", self._removed),
            (BLUEZ, PROPERTIES, "PropertiesChanged", self._changed),
            ("org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged", self._owner),
        )
        try:
            self.battery = BatteryProvider(self.bus)
        except GLib.Error as error:
            log.info("Desktop battery reporting unavailable: %s", error.message)
        for sender, interface, member, callback in signals:
            argument = BLUEZ if member == "NameOwnerChanged" else None
            self.subscriptions.append(self.bus.signal_subscribe(
                sender, interface, member, None, argument, Gio.DBusSignalFlags.NONE, callback,
            ))
        self._refresh()

    def _call(self, path, interface, method, callback, parameters=None, timeout=6000):
        def finish(connection, result):
            try:
                value, error = connection.call_finish(result), None
            except GLib.Error as exc:
                value, error = None, exc
            if not self.closed:
                callback(value.unpack() if value is not None else None, error)
        self.bus.call(BLUEZ, path, interface, method, parameters, None,
                      Gio.DBusCallFlags.NONE, timeout, None, finish)

    def _refresh(self):
        def loaded(result, error):
            self.available = error is None
            self.objects = result[0] if result else {}
            self._publish()
        self._call("/", MANAGER, "GetManagedObjects", loaded)

    def _owner(self, bus, sender, path, interface, name, parameters):
        _, old, new = parameters.unpack()
        if old:
            self.available = False
            self.objects.clear()
            self.scan_path = self.scan_blocked = None
            self._publish()
        if new:
            if self.battery:
                self.battery.bluez_restarted()
            self._refresh()

    def _added(self, bus, sender, path, interface, name, parameters):
        device_path, interfaces = parameters.unpack()
        self.objects.setdefault(device_path, {}).update(interfaces)
        self._publish()
        if DEVICE in interfaces:
            self._advertise(device_path)

    def _removed(self, bus, sender, path, interface, name, parameters):
        device_path, interfaces = parameters.unpack()
        existing = self.objects.get(device_path, {})
        for key in interfaces:
            existing.pop(key, None)
        if not existing:
            self.objects.pop(device_path, None)
        self._publish()

    def _changed(self, bus, sender, path, interface, name, parameters):
        target, changed, invalidated = parameters.unpack()
        if target not in (ADAPTER, DEVICE):
            return
        properties = self.objects.setdefault(path, {}).setdefault(target, {})
        came_online = target == DEVICE and changed.get("Connected") is True and not properties.get("Connected")
        properties.update(changed)
        for key in invalidated:
            properties.pop(key, None)
        if target == DEVICE and "ManufacturerData" in changed:
            self._advertise(path)
        if target == ADAPTER or (set(changed) | set(invalidated)) & {
            "Paired", "Bonded", "Connected", "ServicesResolved", "Alias", "Name", "UUIDs", "Adapter", "Address",
        }:
            if came_online and path == self.selected:
                self.wake_control(path)
            self._publish()

    def _advertise(self, path):
        if not self.active or not self.lid_detection or not self.scan_path:
            return
        props = self.objects[path].get(DEVICE, {})
        if props.get("Adapter") != self.scan_path:
            return
        target = path
        key = self.resolving_keys.get(self.selected)
        if key and resolves_address(props.get('Address', ''), key):
            target = self.selected
        # A verified accessory need not be close enough for the nearby popup.
        if target != self.selected and props.get("RSSI", -127) < -65:
            return
        data = props.get("ManufacturerData", {}).get(0x004C)
        if data is not None and (reading := read_proximity(bytes(data))) is not None:
            if target == self.selected:
                positions = tuple(part.in_case
                                  for part in (reading.telemetry.left, reading.telemetry.right))
                self._case_state(target, reading.lid_open, positions)
            self.on_advertisement(target, reading)

    def _case_state(self, path, lid=None, positions=(None, None)):
        now = time.monotonic()
        previous_lid, last_seen = self.case_lids.get(path, (None, 0))
        if lid is not None:
            self.case_lids[path] = (lid, now)
        old, _ = self.case_positions.get(path, ((None, None), 0))
        known = tuple(previous if value is None else value for previous, value in zip(old, positions))
        if any(value is not None for value in positions):
            self.case_positions[path] = (known, now)
            previous_times = self.case_position_times.get(path, (0, 0))
            self.case_position_times[path] = tuple(now if value is not None else before
                                                   for value, before in zip(positions, previous_times))
        if lid is True or any(value is False for value in positions):
            if self.case_timer:
                GLib.source_remove(self.case_timer)
                self.case_timer = 0
            was_parked = path in self.parked
            if was_parked:
                self.parked.remove(path)
                if self.routing:
                    self.routing.set_case_closed(False)
            lid_opened = lid is True and (previous_lid is not True or now - last_seen > 10)
            bud_removed = any(before is not False and after is False for before, after in zip(old, positions))
            if was_parked or lid_opened or bud_removed:
                self.wake_control(path)
            return
        lid_state = self.case_lids.get(path)
        pod_state = self.case_positions.get(path)
        if (path not in self.parked and not self.case_timer and lid_state and not lid_state[0]
                and now - lid_state[1] < 5 and pod_state and now - pod_state[1] < 5
                and all(now - stamp < 5 for stamp in self.case_position_times.get(path, (0, 0)))
                and pod_state[0] == (True, True)):
            self.case_timer = GLib.timeout_add(250, self._park_case, path)

    def _park_case(self, path):
        self.case_timer = 0
        if (self.closed or not self.active or path != self.selected
                or self.case_lids.get(path, (True,))[0]
                or self.case_positions.get(path, ((None, None),))[0] != (True, True)):
            return GLib.SOURCE_REMOVE
        log.info("Case closed with both buds inside; releasing the connection")
        self.parked.add(path)
        self._cancel_reconnect()
        if self.routing:
            self.routing.set_case_closed(True)
        self._stop_link()
        # Give media players a moment to process Pause before removing the sink.
        def disconnect():
            if not self.closed and self.active and path == self.selected and path in self.parked:
                self.change_connection(path, False, lambda _: self._publish())
            return GLib.SOURCE_REMOVE
        self.case_timer = GLib.timeout_add(250, self._finish_case_disconnect, disconnect)
        return GLib.SOURCE_REMOVE

    def _finish_case_disconnect(self, disconnect):
        self.case_timer = 0
        return disconnect()

    def _devices(self):
        devices = []
        audio_devices = {values[TRANSPORT].get("Device") for values in self.objects.values() if TRANSPORT in values}
        for path, interfaces in self.objects.items():
            props = interfaces.get(DEVICE, {})
            alias, name = props.get("Alias", ""), props.get("Name", "")
            if not (props.get("Paired") or props.get("Bonded")) or not props.get("Address"):
                continue
            if ("airpods" in (alias + " " + name).casefold()
                    or AAP_UUID in props.get("UUIDs", ())):
                title = (alias or name or "AirPods").removesuffix(" - Find My")
                devices.append(Device(path, title, props["Address"],
                                      props.get("Adapter", ""), bool(props.get("Connected")), path in audio_devices))
        return sorted(devices, key=lambda device: (device.name.casefold(), device.path))

    def _publish(self):
        devices = self._devices()
        if self.selected not in {device.path for device in devices}:
            connected = next((device for device in devices if device.connected), None)
            self.selected = (connected or devices[0]).path if devices else None
        powered = any(interfaces.get(ADAPTER, {}).get("Powered") for interfaces in self.objects.values())
        if self.routing:
            self.routing.set_case_closed(self.selected in self.parked)
        self.on_devices(self.available, powered, devices, self.selected)
        self._reconcile(devices)

    def select(self, path):
        self.selected = path
        self._publish()

    def set_active(self, active):
        self.active = active
        self._publish()

    def set_lid_detection(self, enabled):
        self.lid_detection = enabled
        self.scan_blocked = None
        if not enabled:
            self.parked.clear()
            if self.case_timer:
                GLib.source_remove(self.case_timer)
                self.case_timer = 0
            if self.routing:
                self.routing.set_case_closed(False)
        if enabled and self.ready and self.link:
            self.link.send_packet(PROXIMITY_KEY_REQUEST)
        self._reconcile(self._devices())

    def _scan_needed(self):
        return (self.active and self.lid_detection and self.available
                and not (self.ready and self.pods_out))

    def _update_scan(self, device):
        powered = [path for path, values in self.objects.items() if values.get(ADAPTER, {}).get("Powered")]
        scan = device.adapter if device and device.adapter in powered else next(iter(powered), None)
        self._scan(scan if self._scan_needed() else None)

    def _reconcile(self, devices):
        device = next((item for item in devices if item.path == self.selected), None)
        self._update_scan(device)
        target = device.path if self._can_reconnect(device) else None
        if target != self.link_address:
            self._stop_link()
            self.link_address = target
            self.reconnect_attempts = 0
            if self.routing:
                self.routing.link_changed('reset')
            self.on_control("reset", None)
        if target and not self.link and not self.reconnect_timer:
            delays = (1, 2, 5, 15, 30, 60)
            delay = delays[min(self.reconnect_attempts, len(delays) - 1)]
            log.debug("Control reconnect in %d s (attempt %d)", delay, self.reconnect_attempts + 1)
            self.reconnect_timer = GLib.timeout_add_seconds(delay, self._auto_connect)

    def _can_reconnect(self, device):
        return bool(not self.closed and self.active and self.available and self.bus and device
                    and device.path == self.selected
                    and self.objects.get(device.adapter, {}).get(ADAPTER, {}).get("Powered")
                    and device.path not in self.manual_disconnects and device.path not in self.parked
                    and (device.path, False) not in self.connection_requests
                    and not (self.routing and self.routing.manual_hold))

    def _cancel_reconnect(self):
        if self.reconnect_timer:
            GLib.source_remove(self.reconnect_timer)
            self.reconnect_timer = 0

    def wake_control(self, path):
        if path == self.selected and not self.link:
            self._cancel_reconnect()
            self.reconnect_attempts = 0
            self._reconcile(self._devices())

    def _auto_connect(self):
        self.reconnect_timer = 0
        device = next((item for item in self._devices() if item.path == self.link_address), None)
        if self.link or not self._can_reconnect(device):
            return GLib.SOURCE_REMOVE
        # A BlueZ Device1.Connect here would open audio profiles even while the
        # user is watching another device. Reconnect only the AAP control PSM.
        adapter = self.objects[device.adapter][ADAPTER].get("Address")
        self.reconnect_attempts += 1
        self.on_control("connecting" if device.connected else "reconnecting", None)
        self.link = ControlLink(device.address, adapter, self._control_event)
        return GLib.SOURCE_REMOVE

    def _control_event(self, link, kind, value):
        if link is not self.link:
            return
        if kind == "identity":
            if self.selected and self.device_address() == link.address.upper():
                self.resolving_keys[self.selected] = value
            return
        if kind == "packet":
            if self.routing:
                self.routing.packet(value)
            return
        if kind == 'telemetry' and self.selected:
            self._case_state(self.selected, positions=(value.left.in_case, value.right.in_case))
            if self.battery:
                device = self.objects.get(self.selected, {}).get(DEVICE, {})
                self.battery.set(device.get("Adapter"), self.selected, headline_level(value))
            pods_out = value.left.in_case is False and value.right.in_case is False
            if pods_out != self.pods_out:
                self.pods_out = pods_out
                self._update_scan(next((item for item in self._devices() if item.path == self.selected), None))
        if kind == "closed":
            self.ready = False
            self.pods_out = False
            self._withdraw_battery()
            link.close()
            self.link = None
            self._reconcile(self._devices())
        elif kind == "ready":
            self.reconnect_attempts = 0
            self.ready = True
            if self.lid_detection:
                link.send_packet(PROXIMITY_KEY_REQUEST)
        if self.routing:
            self.routing.link_changed(kind)
        self.on_control(kind, value)

    def _withdraw_battery(self):
        # Without a live control channel the level would only grow stale.
        if self.battery:
            for device in tuple(self.battery.levels):
                self.battery.set(None, device, None)

    def _stop_link(self):
        self._cancel_reconnect()
        self.ready = False
        self.pods_out = False
        self._withdraw_battery()
        if self.link:
            self.link.close()
            self.link = None

    def send_mode(self, mode):
        return bool(self.ready and self.link and self.link.send_mode(mode))

    def refresh_notifications(self):
        return bool(self.ready and self.link and self.link.send_packet(NOTIFICATIONS))

    def send_routing(self, packet):
        return bool(self.ready and self.link and self.link.send_packet(packet))

    def _local_adapter(self):
        props = self.objects.get(self.selected, {}).get(DEVICE, {})
        return self.objects.get(props.get("Adapter"), {}).get(ADAPTER, {})

    def local_address(self):
        return self._local_adapter().get("Address", "").upper()

    def local_name(self):
        adapter = self._local_adapter()
        name = adapter.get("Alias", "").strip() or adapter.get("Name", "").strip() or "Linux"
        # The routing encoder uses a one-byte UTF-8 length for long strings.
        return name.encode("utf-8")[:255].decode("utf-8", errors="ignore")

    def device_address(self):
        return self.objects.get(self.selected, {}).get(DEVICE, {}).get('Address', '').upper()

    def change_connection(self, path, connect, callback, *, manual=False):
        if manual:
            if connect:
                self.manual_disconnects.discard(path)
                self.parked.discard(path)
                if self.routing:
                    self.routing.set_case_closed(False)
                self.reconnect_attempts = 0
            else:
                self.manual_disconnects.add(path)
            self._cancel_reconnect()
        # Multiple explicit requests for the same operation share one D-Bus call.
        key = (path, connect)
        if key in self.connection_requests:
            self.connection_requests[key].append(callback)
            return
        self.connection_requests[key] = [callback]
        if not connect:
            self._reconcile(self._devices())
        method = "Connect" if connect else "Disconnect"
        def finished(_, error):
            callbacks = self.connection_requests.pop(key, [])
            for complete in callbacks:
                complete(error)
            if connect and path in self.manual_disconnects:
                self.change_connection(path, False, lambda _: None)
            self._reconcile(self._devices())
        self._call(path, DEVICE, method, finished, timeout=20000)

    def connect_audio(self, path, callback):
        self._call(path, DEVICE, 'ConnectProfile', lambda _, error: callback(error),
                   GLib.Variant('(s)', (AUDIO_SINK,)), timeout=6500)

    def _scan(self, wanted):
        if wanted != self.scan_wanted:
            self.scan_blocked = None
        self.scan_wanted = wanted
        if not self.bus or self.scan_pending or self.scan_path == wanted:
            return
        if self.scan_path:
            previous, self.scan_path = self.scan_path, None
            self.scan_pending = True
            log.info("Lid scanning stopped on %s", previous)
            def stopped(_, error):
                self.scan_pending = False
                self._scan(self.scan_wanted)
            self._call(previous, ADAPTER, "StopDiscovery", stopped)
            return
        if wanted is None or wanted == self.scan_blocked:
            return
        self.scan_pending = True

        def started(_, error):
            self.scan_pending = False
            if error:
                log.warning("Could not start lid scanning on %s: %s", wanted, error.message)
                self.scan_blocked = wanted
            else:
                log.info("Lid scanning started on %s", wanted)
                self.scan_path = wanted
            self._scan(self.scan_wanted)

        def filtered(_, error):
            if error:
                started(None, error)
            elif self.scan_wanted != wanted:
                self.scan_pending = False
                self._scan(self.scan_wanted)
            else:
                self._call(wanted, ADAPTER, "StartDiscovery", started)

        options = {"Transport": GLib.Variant("s", "le"), "DuplicateData": GLib.Variant("b", True)}
        self._call(wanted, ADAPTER, "SetDiscoveryFilter", filtered, GLib.Variant("(a{sv})", (options,)))

    def close(self):
        self.closed = True
        self.resolving_keys.clear()
        if self.case_timer:
            GLib.source_remove(self.case_timer)
            self.case_timer = 0
        self._cancel_reconnect()
        self._stop_link()
        if self.battery:
            self.battery.close()
            self.battery = None
        if self.bus:
            for subscription in self.subscriptions:
                self.bus.signal_unsubscribe(subscription)
            if self.scan_path:
                self.bus.call(BLUEZ, self.scan_path, ADAPTER, "StopDiscovery", None, None,
                              Gio.DBusCallFlags.NONE, 2000, None, None)
