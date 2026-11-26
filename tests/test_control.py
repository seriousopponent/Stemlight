import itertools
import queue
import socket
import threading
import time
import unittest
from contextlib import contextmanager

from airpods_panel.bluetooth import ControlLink
from airpods_panel.protocol import HANDSHAKE, HANDSHAKE_ACK, FEATURES, FEATURES_ACK, NOTIFICATIONS, Mode, mode_command


class ControlSessionTests(unittest.TestCase):
    def test_identical_mode_notifications_are_delivered_as_fresh_confirmations(self):
        link = ControlLink.__new__(ControlLink)
        link.stopped = threading.Event()
        link.commands = queue.PriorityQueue(maxsize=32)
        link.command_sequence = itertools.count()
        events = []
        link._deliver = lambda kind, value: events.append((kind, value))
        link._wait = lambda channel, timeout: True
        responses = [HANDSHAKE_ACK, FEATURES_ACK, mode_command(Mode.TRANSPARENT), mode_command(Mode.TRANSPARENT)]
        class Channel:
            def settimeout(self, _):
                pass
            def sendall(self, _):
                pass
            def recv(self, _):
                packet = responses.pop(0)
                if not responses:
                    link.stopped.set()
                return packet
        link._session(Channel())
        self.assertEqual([value for kind, value in events if kind == 'mode'], [Mode.TRANSPARENT] * 2)
        self.assertEqual(len([kind for kind, _ in events if kind == 'telemetry']), 1)

    def test_idle_accessory_feature_reply_establishes_control_without_battery_change(self):
        link = ControlLink.__new__(ControlLink)
        link.stopped = threading.Event()
        link.commands = queue.PriorityQueue()
        events, writes = [], []
        def delivered(kind, value):
            events.append(kind)
            if kind == 'ready':
                link.stopped.set()
        link._deliver = delivered
        link._wait = lambda channel, timeout: True
        replies = iter((HANDSHAKE_ACK, FEATURES_ACK))
        class Channel:
            def settimeout(self, _): pass
            def sendall(self, packet): writes.append(packet)
            def recv(self, _): return next(replies)
        link._session(Channel())
        self.assertEqual(events, ['ready'])
        self.assertEqual(writes, [HANDSHAKE, FEATURES, NOTIFICATIONS])

    def test_mode_control_precedes_announcements_and_waits_for_accessory_confirmation(self):
        link = ControlLink.__new__(ControlLink)
        link.stopped = threading.Event()
        link.commands = queue.PriorityQueue(maxsize=32)
        link.command_sequence = itertools.count()
        states, failures = [], []
        battery_received = threading.Event()
        def delivered(kind, value):
            if kind == 'ready':
                for _ in range(8):
                    link.send_packet(bytes.fromhex('040004001000'))
                link.send_mode(Mode.TRANSPARENT)
            elif kind == 'telemetry':
                states.append(value.mode)
                battery_received.set()
                if value.mode == Mode.TRANSPARENT:
                    link.stopped.set()
        link._deliver = delivered
        link.wake_reader, link.wake_writer = socket.socketpair()
        link.wake_reader.setblocking(False)
        link.wake_writer.setblocking(False)
        with _pair() as (host, accessory):
            accessory.settimeout(2)
            def run():
                try:
                    link._session(host)
                except OSError as error:
                    failures.append(error)
            worker = threading.Thread(target=run, daemon=True)
            worker.start()
            try:
                self.assertEqual(accessory.recv(4096), HANDSHAKE)
                accessory.sendall(HANDSHAKE_ACK)
                self.assertEqual(accessory.recv(4096), FEATURES)
                accessory.sendall(FEATURES_ACK)
                self.assertEqual(accessory.recv(4096), NOTIFICATIONS)
                accessory.sendall(bytes.fromhex('040004000400010401640101'))
                command = accessory.recv(4096)
                self.assertEqual(command, mode_command(Mode.TRANSPARENT))
                self.assertTrue(battery_received.wait(1))
                self.assertEqual(states, [None])
                accessory.sendall(command)
                worker.join(2)
                self.assertFalse(worker.is_alive())
                self.assertEqual(states, [None, Mode.TRANSPARENT])
                self.assertFalse(failures)
            finally:
                link.close()
                worker.join(.3)
                link.wake_reader.close()

    def test_close_wakes_an_idle_session_immediately(self):
        link = ControlLink.__new__(ControlLink)
        link.stopped = threading.Event()
        link.commands = queue.PriorityQueue(maxsize=32)
        link.command_sequence = itertools.count()
        link.wake_reader, link.wake_writer = socket.socketpair()
        link.wake_reader.setblocking(False)
        link.wake_writer.setblocking(False)
        ready = threading.Event()
        link._deliver = lambda kind, value: ready.set() if kind == 'ready' else None
        with _pair() as (host, accessory):
            worker = threading.Thread(target=link._session, args=(host,), daemon=True)
            worker.start()
            try:
                accessory.settimeout(2)
                self.assertEqual(accessory.recv(4096), HANDSHAKE)
                accessory.sendall(HANDSHAKE_ACK)
                self.assertEqual(accessory.recv(4096), FEATURES)
                accessory.sendall(FEATURES_ACK)
                self.assertTrue(ready.wait(1))
                # The idle session now sleeps until its 15 s refresh.
                started = time.monotonic()
                link.close()
                worker.join(1)
                self.assertFalse(worker.is_alive())
                self.assertLess(time.monotonic() - started, .5)
            finally:
                link.stopped.set()
                link.wake_reader.close()


@contextmanager
def _pair():
    left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    try:
        yield left, right
    finally:
        left.close()
        right.close()


class LogRedactionTests(unittest.TestCase):
    def test_identity_key_replies_are_never_written_to_the_debug_log(self):
        from airpods_panel.bluetooth import describe
        reply = bytes.fromhex('040004003100010100100000') + bytes(range(1, 17))
        self.assertEqual(describe(reply), '<identity key reply>')
        self.assertEqual(describe(HANDSHAKE_ACK + b'\0\0'), '01 00 04 00 00 00')
