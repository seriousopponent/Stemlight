import unittest
from types import SimpleNamespace

from airpods_panel.bluetooth import Bluetooth, ADAPTER, DEVICE
from airpods_panel.protocol import PROXIMITY_KEY_REQUEST


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.backend = Bluetooth(lambda *args: None, lambda *args: None,
                                 lambda *args: self.events.append(args))
        self.backend.active = True
        self.backend.selected = '/paired'
        self.backend.scan_path = '/adapter'
        self.backend.objects = {
            '/paired': {DEVICE: {'Address': 'AA:BB:CC:DD:EE:FF', 'Paired': True}},
            '/random': {DEVICE: {'Address': '70:81:94:0D:FB:AA', 'Adapter': '/adapter',
                                'RSSI': -80, 'ManufacturerData': {0x004c:
                                    bytes.fromhex('071901272060980708') + bytes(18)}}},
        }
        self.key = bytes.fromhex('9b7d390aa610103405adc857a33402ec')
        self.sent = []
        self.link = SimpleNamespace(address='AA:BB:CC:DD:EE:FF', send_packet=self.sent.append)
        self.backend.link = self.link

    def test_verified_random_address_drives_selected_lid_even_with_weak_rssi(self):
        self.backend._control_event(self.link, 'identity', self.key)
        self.backend._advertise('/random')
        self.assertEqual(len(self.events), 1)
        self.assertEqual(self.events[0][0], '/paired')
        self.assertIs(self.events[0][1].lid_open, False)

    def test_unknown_address_and_old_link_cannot_impersonate_selected_case(self):
        self.backend._control_event(SimpleNamespace(), 'identity', self.key)
        self.backend._advertise('/random')
        self.assertEqual(self.events, [])
        self.backend.objects['/random'][DEVICE]['RSSI'] = -40
        self.backend._advertise('/random')
        self.assertEqual(self.events[0][0], '/random')
        self.backend._control_event(self.link, 'identity', self.key)
        self.backend.selected = '/another'
        self.backend._advertise('/random')
        self.assertEqual(self.events[-1][0], '/random')

    def test_ready_requests_identity_without_sending_it_to_ui_or_disk(self):
        self.backend._control_event(self.link, 'ready', True)
        self.assertEqual(self.sent, [PROXIMITY_KEY_REQUEST])
        self.backend.lid_detection = False
        self.sent.clear()
        self.backend._control_event(self.link, 'ready', True)
        self.assertEqual(self.sent, [])
