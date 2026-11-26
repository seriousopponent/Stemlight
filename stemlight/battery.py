"""Share AirPods battery levels with the desktop and warn when a bud runs low.

BlueZ's BatteryProviderManager1 turns each exported BatteryProvider1 object
into an org.bluez.Battery1 interface on the device, which GNOME, COSMIC and
UPower show in their Bluetooth and power menus.
"""

import logging

from gi.repository import Gio, GLib

log = logging.getLogger("stemlight.battery")

BLUEZ = "org.bluez"
MANAGER = "org.bluez.BatteryProviderManager1"
ROOT = "/io/github/seriousopponent/stemlight/battery"
XML = """<node>
  <interface name="org.freedesktop.DBus.ObjectManager">
    <method name="GetManagedObjects"><arg type="a{oa{sa{sv}}}" direction="out"/></method>
    <signal name="InterfacesAdded"><arg type="o"/><arg type="a{sa{sv}}"/></signal>
    <signal name="InterfacesRemoved"><arg type="o"/><arg type="as"/></signal>
  </interface>
  <interface name="org.bluez.BatteryProvider1">
    <property name="Device" type="o" access="read"/>
    <property name="Percentage" type="y" access="read"/>
    <property name="Source" type="s" access="read"/>
  </interface>
</node>"""
INFO = Gio.DBusNodeInfo.new_for_xml(XML)
OBJECT_MANAGER, PROVIDER = INFO.interfaces


def headline_level(telemetry):
    """One number for the desktop: the emptier earbud, as other platforms show."""
    levels = [part.level for part in (telemetry.left, telemetry.right) if part.level is not None]
    return min(levels) if levels else None


class BatteryProvider:
    def __init__(self, bus, register=None):
        self.bus = bus
        self.register = register or self._register
        self.levels = {}
        self.objects = {}
        self.adapter = None
        self.registered = False
        self.root = bus.register_object(ROOT, OBJECT_MANAGER, self._method, None, None)

    @staticmethod
    def child(device):
        return ROOT + "/" + device.rsplit("/", 1)[-1]

    def _properties(self, device):
        return {"Device": GLib.Variant("o", device),
                "Percentage": GLib.Variant("y", self.levels[device]),
                "Source": GLib.Variant("s", "Stemlight")}

    def _method(self, connection, sender, path, interface, method, parameters, invocation):
        managed = {self.child(device): {PROVIDER.name: self._properties(device)} for device in self.levels}
        invocation.return_value(GLib.Variant("(a{oa{sa{sv}}})", (managed,)))

    def _get(self, connection, sender, path, interface, name):
        device = next((device for device in self.levels if self.child(device) == path), None)
        return self._properties(device).get(name) if device else None

    def set(self, adapter, device, level):
        """Publish, update or (with level None) withdraw one device's battery."""
        if level is None:
            self._remove(device)
            return
        if not adapter:
            return
        level = max(0, min(100, int(level)))
        if adapter != self.adapter:
            self._unregister()
            for known in tuple(self.levels):
                self._remove(known)
            self.adapter = adapter
        if self.levels.get(device) == level:
            return
        path = self.child(device)
        new = device not in self.levels
        self.levels[device] = level
        if new:
            self.objects[device] = self.bus.register_object(path, PROVIDER, None, self._get, None)
            self._emit(ROOT, OBJECT_MANAGER.name, "InterfacesAdded",
                       GLib.Variant("(oa{sa{sv}})", (path, {PROVIDER.name: self._properties(device)})))
        else:
            self._emit(path, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                       GLib.Variant("(sa{sv}as)", (PROVIDER.name, {"Percentage": GLib.Variant("y", level)}, [])))
        log.debug("Battery for %s: %d%%", device, level)
        if not self.registered:
            self.registered = True
            self.register(adapter, "RegisterBatteryProvider", self._registered)

    def _remove(self, device):
        if device not in self.levels:
            return
        del self.levels[device]
        self.bus.unregister_object(self.objects.pop(device))
        self._emit(ROOT, OBJECT_MANAGER.name, "InterfacesRemoved",
                   GLib.Variant("(oas)", (self.child(device), [PROVIDER.name])))

    def _emit(self, path, interface, signal, parameters):
        try:
            self.bus.emit_signal(None, path, interface, signal, parameters)
        except GLib.Error as error:
            log.debug("Could not emit %s: %s", signal, error.message)

    def _register(self, adapter, method, callback):
        self.bus.call(BLUEZ, adapter, MANAGER, method, GLib.Variant("(o)", (ROOT,)), None,
                      Gio.DBusCallFlags.NONE, 5000, None, lambda bus, result: callback(bus, result))

    def _registered(self, bus, result):
        try:
            bus.call_finish(result)
            log.info("Sharing AirPods battery with the desktop")
        except GLib.Error as error:
            # Older BlueZ, or the adapter disappeared. The app still shows levels.
            log.info("Desktop battery reporting unavailable: %s", error.message)

    def _unregister(self):
        if self.registered and self.adapter:
            self.register(self.adapter, "UnregisterBatteryProvider", lambda bus, result: None)
        self.registered = False

    def bluez_restarted(self):
        """BlueZ forgets providers when it restarts; register the current levels again."""
        self.registered = False
        if self.levels and self.adapter:
            self.registered = True
            self.register(self.adapter, "RegisterBatteryProvider", self._registered)

    def close(self):
        self._unregister()
        for device in tuple(self.levels):
            self._remove(device)
        self.bus.unregister_object(self.root)


class LowBatteryWatch:
    """Warn once per earbud when it drops to 20 % outside the case."""

    LOW, RECOVERED = 20, 25

    def __init__(self, notify):
        self.notify = notify
        self.warned = set()

    def update(self, telemetry):
        newly_low = []
        for name, part in (("Left", telemetry.left), ("Right", telemetry.right)):
            if part.level is None:
                continue
            resting = part.charging or part.in_case is True
            if resting or part.level >= self.RECOVERED:
                self.warned.discard(name)
            elif part.level <= self.LOW and name not in self.warned:
                self.warned.add(name)
                newly_low.append((name, part.level))
        if newly_low:
            self.notify(", ".join(f"{name} {level}%" for name, level in newly_low))
