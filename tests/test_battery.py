import os
import time
import unittest
from unittest.mock import Mock

from gi.repository import Gio, GLib

from airpods_panel.battery import ROOT, BatteryProvider, LowBatteryWatch, headline_level
from airpods_panel.protocol import Part, Telemetry

ADAPTER = '/org/bluez/hci0'
DEVICE = ADAPTER + '/dev_AA_BB_CC_DD_EE_FF'


def pump(seconds=.1):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)
        time.sleep(.002)


class HeadlineTests(unittest.TestCase):
    def test_the_emptier_known_earbud_is_reported(self):
        self.assertEqual(headline_level(Telemetry(Part(80), Part(35), Part(90))), 35)
        self.assertEqual(headline_level(Telemetry(Part(None), Part(60), Part(90))), 60)
        self.assertIsNone(headline_level(Telemetry(case=Part(90))))


class LowBatteryTests(unittest.TestCase):
    def test_each_bud_warns_once_until_it_recovers_or_rests(self):
        notify = Mock()
        watch = LowBatteryWatch(notify)
        watch.update(Telemetry(Part(19, False, False), Part(50, False, False)))
        watch.update(Telemetry(Part(15, False, False), Part(18, False, False)))
        self.assertEqual([call.args[0] for call in notify.call_args_list], ['Left 19%', 'Right 18%'])
        watch.update(Telemetry(Part(15, True, True), Part(18, False, False)))
        watch.update(Telemetry(Part(15, False, False), Part(18, False, False)))
        self.assertEqual(notify.call_args.args[0], 'Left 15%')
        self.assertEqual(notify.call_count, 3)

    def test_buds_resting_in_the_case_never_warn(self):
        notify = Mock()
        LowBatteryWatch(notify).update(Telemetry(Part(5, False, True), Part(5, True, True)))
        notify.assert_not_called()


class ProviderBusTests(unittest.TestCase):
    def setUp(self):
        if os.environ.get('AIRPODS_TEST_PRIVATE_BUS') != '1':
            self.skipTest('Requires the isolated D-Bus test session')
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        pump()  # Drop signals still queued from an earlier test.
        self.calls = []
        self.provider = BatteryProvider(self.bus, lambda adapter, method, cb: self.calls.append((adapter, method)))
        self.addCleanup(self.provider.close)
        self.signals = []
        subscription = self.bus.signal_subscribe(None, None, None, None, None, Gio.DBusSignalFlags.NONE,
            lambda conn, sender, path, iface, member, params: self.signals.append((path, member, params.unpack())) if path.startswith(ROOT) else None)
        self.addCleanup(self.bus.signal_unsubscribe, subscription)

    def call(self, path, interface, method, parameters=None):
        # Ask from a second connection, as BlueZ does, while this loop serves the reply.
        if not hasattr(self, 'client'):
            address = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None)
            self.client = Gio.DBusConnection.new_for_address_sync(address,
                Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
                None, None)
        replies = []
        self.client.call(self.bus.get_unique_name(), path, interface, method, parameters, None,
                         Gio.DBusCallFlags.NONE, 1000, None,
                         lambda bus, result: replies.append(bus.call_finish(result).unpack()))
        end = time.monotonic() + 1
        while not replies and time.monotonic() < end:
            pump(.01)
        return replies[0][0]

    def managed(self):
        return self.call(ROOT, 'org.freedesktop.DBus.ObjectManager', 'GetManagedObjects')

    def test_levels_are_exported_updated_and_withdrawn_for_bluez(self):
        self.assertEqual(self.managed(), {})
        self.provider.set(ADAPTER, DEVICE, 64)
        self.provider.set(ADAPTER, DEVICE, 64)
        self.assertEqual(self.calls, [(ADAPTER, 'RegisterBatteryProvider')])
        child = ROOT + '/dev_AA_BB_CC_DD_EE_FF'
        self.assertEqual(self.managed(), {child: {'org.bluez.BatteryProvider1': {
            'Device': DEVICE, 'Percentage': 64, 'Source': 'FreePods'}}})
        self.provider.set(ADAPTER, DEVICE, 51)
        percentage = self.call(child, 'org.freedesktop.DBus.Properties', 'Get',
                               GLib.Variant('(ss)', ('org.bluez.BatteryProvider1', 'Percentage')))
        self.assertEqual(percentage, 51)
        self.provider.set(ADAPTER, DEVICE, None)
        self.assertEqual(self.managed(), {})
        pump()
        self.assertEqual([member for _, member, _ in self.signals],
                         ['InterfacesAdded', 'PropertiesChanged', 'InterfacesRemoved'])

    def test_bluez_restart_registers_current_levels_again(self):
        self.provider.set(ADAPTER, DEVICE, 40)
        self.provider.bluez_restarted()
        self.assertEqual(self.calls, [(ADAPTER, 'RegisterBatteryProvider')] * 2)
