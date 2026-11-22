import unittest

from airpods_panel.protocol import (Accessory, Mode, mode_command, read_proximity,
                                    HEADER, proximity_irk, resolves_address)


class AccessoryTests(unittest.TestCase):
    def test_ear_positions_follow_primary_order(self):
        for ids, outside in (((2, 4), "right"), ((4, 2), "left")):
            with self.subTest(outside=outside):
                accessory = Accessory()
                accessory.update(bytes.fromhex("04000400040002") + bytes((ids[0], 1, 98, 1, 1,
                                                                           ids[1], 1, 100, 1, 1)))
                accessory.update(bytes.fromhex("0400040006000102"))
                self.assertTrue(getattr(accessory.state, outside).in_case)
                accessory.update(bytes.fromhex("04000400040002") + bytes((ids[0], 1, 98, 2, 1,
                                                                           ids[1], 1, 100, 1, 1)))
                other = "left" if outside == "right" else "right"
                self.assertIs(getattr(accessory.state, outside).in_case, False)
                self.assertIs(getattr(accessory.state, other).in_case, True)
                accessory.update(bytes.fromhex("0400040006000202"))
                self.assertTrue(accessory.state.left.in_case and accessory.state.right.in_case)

    def test_charging_pods_do_not_jump_out_on_a_conflicting_ear_notification(self):
        accessory = Accessory()
        charging = bytes.fromhex('0400040004000204016401010201640101')
        accessory.update(charging)
        accessory.update(bytes.fromhex('0400040006000102'))
        self.assertTrue(accessory.state.left.in_case)
        accessory.update(charging)
        # Charging ending by itself is not a removal (e.g. a full battery).
        accessory.update(bytes.fromhex('0400040004000204016402010201640101'))
        self.assertTrue(accessory.state.left.in_case)
        accessory.update(bytes.fromhex('0400040006000102'))
        self.assertFalse(accessory.state.left.in_case)

    def test_battery_updates_are_validated_before_applying(self):
        accessory = Accessory()
        self.assertFalse(accessory.update(bytes.fromhex("0400040004000204010001010401640101")))
        self.assertIsNone(accessory.state.left.level)
        self.assertTrue(accessory.update(bytes.fromhex("040004000400010401000201")))
        self.assertEqual(accessory.state.left.level, 0)

    def test_listening_mode_requires_a_notification(self):
        accessory = Accessory()
        self.assertEqual(mode_command(Mode.TRANSPARENT).hex(), "0400040009000d03000000")
        self.assertIsNone(accessory.state.mode)
        self.assertTrue(accessory.update(bytes.fromhex("0400040009000d03000000")))
        self.assertEqual(accessory.state.mode, Mode.TRANSPARENT)
        self.assertFalse(accessory.update(bytes.fromhex("0400040009000d05ffffff")))
        self.assertEqual(accessory.state.mode, Mode.TRANSPARENT)


class ProximityTests(unittest.TestCase):
    def test_resolves_bluetooth_core_ah_vector_only_for_the_correct_identity(self):
        irk = bytes.fromhex('9b7d390aa610103405adc857a33402ec')
        # Bluetooth Core ah() example: prand 708194, hash 0dfbaa.
        self.assertTrue(resolves_address('70:81:94:0D:FB:AA', irk))
        self.assertFalse(resolves_address('70:81:94:0D:FB:AB', irk))
        self.assertFalse(resolves_address('70:81:94:0D:FB:AA', bytes(16)))
        for address in ('invalid', '70:81:94', 'F0:81:94:0D:FB:AA'):
            self.assertFalse(resolves_address(address, irk))

    def test_identity_response_is_validated_before_using_any_key(self):
        key = bytes(range(16))
        packet = HEADER + bytes.fromhex('31000101001000') + key
        self.assertEqual(proximity_irk(packet), key)
        for malformed in (packet[:-1], packet + b'\0', packet[:6] + b'\x02' + packet[7:],
                          HEADER + bytes.fromhex('31000101001000') + bytes(16),
                          HEADER + bytes.fromhex('310002') + (bytes.fromhex('01001000') + key) * 2):
            self.assertIsNone(proximity_irk(malformed))

    @staticmethod
    def advertisement(state, lid):
        return bytes((7, 25, 1, 0x27, 0x20, state, 0x98, 0x07, lid)) + bytes(18)

    def test_taking_one_pod_out_is_not_a_close_event(self):
        before = read_proximity(self.advertisement(0x65, 0))
        after = read_proximity(self.advertisement(0x20, 8))
        closed = read_proximity(self.advertisement(0x60, 8))
        self.assertIs(before.lid_open, True)
        self.assertIsNone(after.lid_open)
        self.assertIs(closed.lid_open, False)

    def test_nearby_battery_is_approximate_and_unknown_slots_stay_empty(self):
        sample = bytearray(self.advertisement(0x60, 0))
        sample[6] = 0x90
        data = read_proximity(sample)
        self.assertIsNone(data.telemetry.left.level)
        self.assertIsNone(data.telemetry.right.level)
        self.assertEqual(data.telemetry.case.level, 70)
        self.assertIsNone(read_proximity(sample[:-1]))
