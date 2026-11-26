import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from unittest.mock import patch

from airpods_panel.bluetooth import ADAPTER, DEVICE, Bluetooth

ADAPTER_PATH = '/org/bluez/hci0'
DEVICE_PATH = ADAPTER_PATH + '/dev_AA_BB_CC_DD_EE_FF'


class ReconnectionTests(unittest.TestCase):
    def setUp(self):
        self.events, self.calls, self.delays = [], [], []
        self.backend = Bluetooth(lambda *args: None, lambda *args: self.events.append(args), lambda *args: None)
        self.link_factory = patch('airpods_panel.bluetooth.ControlLink', side_effect=lambda *args: Mock()).start()
        self.backend._scan = Mock()
        self.backend.bus = object()
        self.backend.active = self.backend.available = True
        self.backend.selected = DEVICE_PATH
        self.backend.objects = {
            ADAPTER_PATH: {ADAPTER: {'Powered': True}},
            DEVICE_PATH: {DEVICE: {'Paired': True, 'Address': 'AA:BB:CC:DD:EE:FF',
                                  'Alias': 'AirPods', 'Adapter': ADAPTER_PATH, 'Connected': False}},
        }
        self.backend._call = lambda path, interface, method, callback, **kw: self.calls.append((method, callback))
        self.backend._refresh = lambda: None
        def timer(delay, callback):
            self.delays.append(delay)
            return len(self.delays)
        self.timer = patch('airpods_panel.bluetooth.GLib.timeout_add_seconds', side_effect=timer).start()
        self.remove = patch('airpods_panel.bluetooth.GLib.source_remove').start()
        self.addCleanup(patch.stopall)

    def reconcile(self):
        self.backend._reconcile(self.backend._devices())

    def test_routing_name_follows_selected_adapter_alias_and_fits_on_the_wire(self):
        props = self.backend.objects[ADAPTER_PATH][ADAPTER]
        self.assertEqual(self.backend.local_name(), 'Linux')
        props.update(Name='pop-os', Alias='  ')
        self.assertEqual(self.backend.local_name(), 'pop-os')
        props['Alias'] = 'Ç' * 130
        self.assertEqual(self.backend.local_name(), 'Ç' * 127)

    def test_idle_reconnection_opens_only_one_control_socket_and_no_audio_profiles(self):
        self.reconcile()
        self.assertEqual(self.delays, [1])
        self.backend._auto_connect()
        self.reconcile()
        props = self.backend.objects[DEVICE_PATH][DEVICE]
        for resolved in (False, True, False):
            props.update(Connected=True, ServicesResolved=resolved)
            self.reconcile()
        self.link_factory.assert_called_once_with('AA:BB:CC:DD:EE:FF', None, self.backend._control_event)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.delays, [1])

    def test_lid_scanning_pauses_while_both_buds_are_out_and_resumes_on_return(self):
        from airpods_panel.protocol import Part, Telemetry
        self.reconcile()
        self.backend._auto_connect()
        link = self.backend.link
        self.backend._control_event(link, 'ready', True)
        self.backend._scan.reset_mock()
        out = Telemetry(left=Part(80, False, False), right=Part(80, False, False))
        self.backend._control_event(link, 'telemetry', out)
        self.backend._scan.assert_called_once_with(None)
        self.backend._scan.reset_mock()
        self.backend._control_event(link, 'telemetry', Telemetry(left=Part(80, False, True), right=out.right))
        self.backend._scan.assert_called_once_with(ADAPTER_PATH)
        self.backend._control_event(link, 'telemetry', out)
        self.backend._scan.reset_mock()
        self.backend._control_event(link, 'closed', 'gone')
        self.assertEqual(self.backend._scan.call_args.args, (ADAPTER_PATH,))

    def test_missing_device_retries_control_with_backoff(self):
        self.reconcile()
        for _ in range(6):
            self.backend._auto_connect()
            self.backend._control_event(self.backend.link, 'closed', 'out of range')
        self.assertEqual(self.delays, [1, 2, 5, 15, 30, 60, 60])
        self.assertEqual(self.calls, [])

    def test_link_loss_after_a_successful_reconnect_retries_promptly(self):
        self.reconcile()
        self.backend._auto_connect()
        link = self.backend.link
        self.backend._control_event(link, 'ready', True)
        self.backend._control_event(link, 'closed', 'reset')
        self.assertEqual(self.delays, [1, 1])
        self.assertEqual(self.calls, [])

    def test_verified_opening_interrupts_old_backoff_only_once(self):
        self.reconcile()
        for _ in range(5):
            self.backend._auto_connect()
            self.backend._control_event(self.backend.link, 'closed', 'unreachable')
        self.backend._case_state(DEVICE_PATH, True)
        self.backend._case_state(DEVICE_PATH, True)
        self.assertEqual(self.delays[-2:], [60, 1])
        self.backend._auto_connect()
        self.assertIsNotNone(self.backend.link)
        self.assertEqual(self.calls, [])

    def test_verified_pod_removal_wakes_parked_link_after_missed_open(self):
        backend = self.backend
        backend.parked.add(DEVICE_PATH)
        backend.case_positions[DEVICE_PATH] = ((True, True), 0)
        backend.scan_path = ADAPTER_PATH
        props = backend.objects[DEVICE_PATH][DEVICE]
        props['ManufacturerData'] = {0x4c: bytes.fromhex('071901272020980708') + bytes(18)}
        backend._advertise(DEVICE_PATH)
        self.assertNotIn(DEVICE_PATH, backend.parked)
        self.assertEqual(self.delays, [1])
        self.assertEqual(self.calls, [])

    def test_reopening_during_pending_disconnect_waits_until_bluez_finishes(self):
        self.backend._case_state(DEVICE_PATH, positions=(True, True))
        self.backend.change_connection(DEVICE_PATH, False, lambda _: None)
        self.backend._case_state(DEVICE_PATH, True, (True, False))
        self.assertEqual(self.delays, [])
        self.calls[0][1](None, None)
        self.assertEqual(self.delays, [1])

    def test_closed_case_with_both_pods_stops_reconnect_until_opened(self):
        backend = self.backend
        backend._publish = lambda: None
        backend.routing = SimpleNamespace(manual_hold=False, set_case_closed=Mock(), link_changed=Mock())
        callbacks = []
        with patch('airpods_panel.bluetooth.GLib.timeout_add', side_effect=lambda ms, fn, *args: callbacks.append((fn,args)) or len(callbacks)):
            backend._case_state(DEVICE_PATH, False, (True, True))
            self.assertEqual(len(callbacks), 1)
            fn,args=callbacks[0]; fn(*args)
            self.assertIn(DEVICE_PATH, backend.parked)
            self.assertFalse(backend._can_reconnect(backend._devices()[0]))
            backend.routing.set_case_closed.assert_called_with(True)
            fn,args=callbacks[1]; fn(*args)
            self.assertEqual(self.calls[-1][0], 'Disconnect')
            backend._case_state(DEVICE_PATH, True)
            backend.routing.set_case_closed.assert_called_with(False)
            self.assertFalse(backend._can_reconnect(backend._devices()[0]))
            self.calls[-1][1](None, None)
            self.assertTrue(backend._can_reconnect(backend._devices()[0]))

    def test_one_pod_out_or_reopening_during_debounce_never_disconnects(self):
        callbacks = []
        with patch('airpods_panel.bluetooth.GLib.timeout_add', side_effect=lambda ms, fn, *args: callbacks.append((fn,args)) or len(callbacks)):
            self.backend._case_state(DEVICE_PATH, False, (True, False))
            self.assertEqual(callbacks, [])
            self.backend._case_state(DEVICE_PATH, False, (True, True))
            self.backend._case_state(DEVICE_PATH, True)
            fn,args=callbacks[0]; fn(*args)
            self.assertEqual(self.calls, [])
            self.assertEqual(self.backend.parked, set())

    def test_manual_disconnect_stops_retries_even_if_an_older_connect_finishes_late(self):
        self.reconcile()
        self.backend.change_connection(DEVICE_PATH, True, lambda _: None, manual=True)
        self.backend.change_connection(DEVICE_PATH, False, lambda _: None, manual=True)
        self.calls[0][1](None, None)
        self.assertEqual([method for method, _ in self.calls], ['Connect', 'Disconnect'])
        self.calls[1][1](None, None)
        self.reconcile()
        self.assertEqual(self.backend.reconnect_timer, 0)
        self.assertIn(DEVICE_PATH, self.backend.manual_disconnects)
        self.backend.change_connection(DEVICE_PATH, True, lambda _: None, manual=True)
        self.assertNotIn(DEVICE_PATH, self.backend.manual_disconnects)

    def test_preview_disabled_adapter_and_shutdown_do_not_reconnect(self):
        self.reconcile()
        self.backend.active = False
        self.reconcile()
        self.assertEqual(self.backend.reconnect_timer, 0)
        self.backend._auto_connect()
        self.assertEqual(self.calls, [])
        self.backend.active = True
        self.backend.objects[ADAPTER_PATH][ADAPTER]['Powered'] = False
        self.reconcile()
        self.assertEqual(self.backend.reconnect_timer, 0)
        self.backend.objects[ADAPTER_PATH][ADAPTER]['Powered'] = True
        self.backend.closed = True
        self.reconcile()
        self.assertEqual(self.backend.reconnect_timer, 0)
