"""AAP over BR/EDR L2CAP and the public Pro 3 proximity advertisement."""

from dataclasses import dataclass, replace
from enum import IntEnum
from hmac import compare_digest
import time

AAP_UUID = "74ec2172-0bad-4d01-8f77-997b2be0722a"
AAP_PSM = 0x1001
HANDSHAKE = bytes.fromhex("00000400010002000000000000000000")
HANDSHAKE_ACK = bytes.fromhex("01000400")
FEATURES = bytes.fromhex("040004004d00d700000000000000")
FEATURES_ACK = bytes.fromhex("040004002b00")
NOTIFICATIONS = bytes.fromhex("040004000f00ffffffffff")
HEADER = bytes.fromhex("04000400")
PROXIMITY_KEY_REQUEST = HEADER + bytes.fromhex("30000100")


def proximity_irk(packet: bytes) -> bytes | None:
    """Read the identity key from an AAP response, never from a BLE broadcast."""
    if len(packet) < 7 or packet[:6] != HEADER + b'\x31\0' or not 1 <= packet[6] <= 8:
        return None
    offset, key = 7, None
    for _ in range(packet[6]):
        if offset + 4 > len(packet):
            return None
        kind, reserved = packet[offset:offset + 2]
        length = int.from_bytes(packet[offset + 2:offset + 4], 'little')
        offset += 4
        if reserved or not 1 <= length <= 256 or offset + length > len(packet):
            return None
        if kind == 1:
            if key is not None or length != 16:
                return None
            key = packet[offset:offset + length]
        offset += length
    return key if offset == len(packet) and key != bytes(16) else None


def resolves_address(address: str, irk: bytes) -> bool:
    """Bluetooth ah() for an RPA using the accessory's little-endian IRK."""
    try:
        raw = bytes.fromhex(address.replace(':', ''))
        if len(raw) != 6 or raw[0] & 0xC0 != 0x40 or len(irk) != 16:
            return False
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        encryptor = Cipher(algorithms.AES(irk[::-1]), modes.ECB()).encryptor()
        encrypted = encryptor.update(bytes(13) + raw[:3]) + encryptor.finalize()
        return compare_digest(encrypted[-3:], raw[3:])
    except (ImportError, ValueError, TypeError, AttributeError):
        return False


class Mode(IntEnum):
    OFF = 1
    CANCEL = 2
    TRANSPARENT = 3
    ADAPTIVE = 4


def mode_command(mode: Mode) -> bytes:
    return HEADER + bytes((9, 0, 0x0D, Mode(mode), 0, 0, 0))


def reported_mode(packet: bytes) -> Mode | None:
    if len(packet) == 11 and packet[:7] == HEADER + b'\x09\x00\x0d' and 1 <= packet[7] <= 4:
        return Mode(packet[7])
    return None


@dataclass(frozen=True)
class Part:
    level: int | None = None
    charging: bool = False
    in_case: bool | None = None


@dataclass(frozen=True)
class Telemetry:
    left: Part = Part()
    right: Part = Part()
    case: Part = Part()
    mode: Mode | None = None
    allow_off: bool | None = None


class Accessory:
    """Track the independent pod states using battery order and ear notifications."""

    def __init__(self):
        self.state = Telemetry()
        self.pod_order = ()
        self.pending_positions = {}

    def update(self, packet: bytes) -> bool:
        if len(packet) < 6 or packet[:4] != HEADER or packet[5] != 0:
            return False
        before = self.state
        match packet[4]:
            case 4:
                self._battery(packet)
            case 6:
                self._ear_positions(packet)
            case 9 if len(packet) == 11:
                if (mode := reported_mode(packet)) is not None:
                    self.state = replace(self.state, mode=mode)
                elif packet[6] == 0x34 and packet[7] in (1, 2):
                    self.state = replace(self.state, allow_off=packet[7] == 1)
        return self.state != before

    def _battery(self, packet):
        if len(packet) < 7 or not 1 <= packet[6] <= 4 or len(packet) != 7 + 5 * packet[6]:
            return
        names = {2: "right", 4: "left", 8: "case"}
        seen, updates, pods = set(), {}, []
        pending_positions = self.pending_positions.copy()
        for offset in range(7, len(packet), 5):
            component, start, level, status, end = packet[offset:offset + 5]
            if (component not in (1, 2, 4, 8) or component in seen or start != 1 or end != 1
                    or (level > 100 and level != 255) or status not in (0, 1, 2, 4, 5)):
                return
            seen.add(component)
            if component not in names:
                continue
            name = names[component]
            previous = getattr(self.state, name)
            charging = status in (1, 5)
            position = None
            if name != "case":
                pods.append(name)
                if charging:
                    position = True
                    pending_positions.pop(name, None)
                elif status == 2:
                    position = previous.in_case
                    pending = pending_positions.pop(name, None)
                    if pending and time.monotonic() - pending[1] < 1:
                        position = pending[0]
            known_level = level if level <= 100 and status in (1, 2, 5) else None
            updates[name] = Part(known_level, charging, position)
        if len(pods) == 1:
            pods.append("right" if pods[0] == "left" else "left")
        if pods:
            self.pod_order = tuple(pods)
        self.pending_positions = pending_positions
        self.state = replace(self.state, **updates)

    def _ear_positions(self, packet):
        if len(packet) != 8 or any(value > 4 for value in packet[6:]):
            return
        positions = {0: False, 1: False, 2: True, 3: None}
        parts = {}
        for name, value in zip(self.pod_order, packet[6:]):
            if value in positions:
                previous = getattr(self.state, name)
                position = positions[value]
                if position is False and previous.charging:
                    # Primary-earbud handovers can emit an old outside state.
                    # Charging is positive case evidence; wait for its battery
                    # report to stop charging before accepting removal.
                    self.pending_positions[name] = (False, time.monotonic())
                    continue
                self.pending_positions.pop(name, None)
                parts[name] = replace(previous, in_case=position)
        self.state = replace(self.state, **parts)


@dataclass(frozen=True)
class Proximity:
    lid_open: bool | None
    open_candidate: bool
    telemetry: Telemetry


def read_proximity(data: bytes) -> Proximity | None:
    # Ported from the AirPods Panel 0.5.1 proximity decoder, based on MagicPodsCore.
    offset = 0
    while offset + 2 <= len(data):
        end = offset + 2 + data[offset + 1]
        if end > len(data):
            return None
        frame = data[offset:end]
        offset = end
        if frame[0] != 7 or len(frame) != 27 or frame[3:5] != b"\x27\x20":
            continue
        left_primary = bool(frame[5] & 0x20)
        first, second = frame[6] & 15, frame[6] >> 4
        left, right = (first, second) if left_primary else (second, first)
        if first == 0 or second == 0:
            left = right = 0
        lid = not bool(frame[8] & 8) if frame[5] & 0x40 else None
        candidate = lid if lid is not None else frame[5] & 5 == 5 and frame[8] & 15 <= 8

        primary_in_case = bool(frame[5] & 0x40)
        left_ear_bit = 0x08 if left_primary != primary_in_case else 0x02
        right_ear_bit = 0x0a ^ left_ear_bit

        def pod(level, charging_flag, primary, ear_bit):
            charging = 1 <= level <= 10 and bool(frame[7] & charging_flag)
            if charging or (primary and primary_in_case):
                position = True
            elif frame[5] & ear_bit or (primary and 1 <= level <= 10):
                position = False
            else:
                position = None
            return Part(level * 10 if 1 <= level <= 10 else None, charging, position)

        case_level = frame[7] & 15
        return Proximity(lid, candidate, Telemetry(
            left=pod(left, 0x10 if left_primary else 0x20, left_primary, left_ear_bit),
            right=pod(right, 0x20 if left_primary else 0x10, not left_primary, right_ear_bit),
            case=Part(case_level * 10, bool(frame[7] & 0x40)) if 1 <= case_level <= 10 else Part(),
        ))
    return None
