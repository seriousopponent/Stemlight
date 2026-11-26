import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from gi.repository import Gio, GLib

from airpods_panel.protocol import HEADER
from airpods_panel.routing import (IDLE_POLL_MS, AutomaticRouting, PlaybackEdges, OWN, RELEASE, PLAYER, PATH,
                                   decode_fields, matching_sink, matching_streams, relay)

LOCAL = 'AA:BB:CC:DD:EE:01'
REMOTE = '12:34:56:78:9A:BC'
DEVICE = '/org/bluez/hci0/dev_12_34_56_78_9A_BC'
PLAYER_NAME = 'org.mpris.MediaPlayer2.airpods_panel_test'


class Backend:
    ready = True
    selected = DEVICE

    def __init__(self):
        self.sent, self.connections = [], []

    def local_address(self):
        return LOCAL

    def local_name(self):
        return 'Müzik istasyonu'

    def device_address(self):
        return REMOTE

    def send_routing(self, packet):
        self.sent.append(packet)
        return True

    def wake_control(self, path):
        self.connections.append((path, "control"))

    def connect_audio(self, path, callback):
        self.connections.append((path, "audio"))
        callback(None)


def audio_source(source, kind):
    return HEADER + b'\x0e\0' + bytes.fromhex(source.replace(':', ''))[::-1] + bytes((kind,))


def incoming(fields, source=REMOTE):
    packet = bytearray(relay(source, fields))
    packet[4] = 0x11
    return bytes(packet)


class ProtocolTests(unittest.TestCase):
    def test_independent_opack_fixture(self):
        # {"x": 301, "y": 301}; reference index 1 points to the decoded integer.
        self.assertEqual(decode_fields(bytes.fromhex('e24178312d014179a1')), {'x': 301, 'y': 301})

    def test_relay_wire_layout_and_repeated_values(self):
        fields = {'audioRoutingSetOwnershipToFalse': True, 'localscore': 301, 'remotescore': 301}
        packet = relay(REMOTE, fields)
        self.assertEqual(packet[:12].hex(), '040004001000bc9a78563412')
        self.assertEqual(int.from_bytes(packet[12:14], 'little'), len(packet) - 14)
        self.assertEqual(packet[14], 1)
        self.assertEqual(decode_fields(packet[15:]), fields)

    def test_invalid_packets_fail_closed(self):
        for value in ('', 'e14178', 'e14178c0', 'e2417801417802', 'e141780100', 'e14178ff'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                decode_fields(bytes.fromhex(value))
        for value in ('00:00:00:00:00:00', 'FF:FF:FF:FF:FF:FF', 'xx'):
            with self.assertRaises(ValueError):
                relay(value, {})

    def test_existing_playback_does_not_trigger_a_handoff(self):
        edges = PlaybackEdges()
        self.assertIsNone(edges.observe(['already-playing']))
        self.assertIsNone(edges.observe(['already-playing']))
        self.assertEqual(edges.observe(['already-playing', 'new-player']), 'new-player')
        edges.observe([])
        self.assertEqual(edges.observe(['already-playing']), 'already-playing')

    def test_audio_matching_never_uses_an_unrelated_player_or_sink(self):
        streams = [{'index': 1, 'corked': False, 'properties': {'application.process.id': '8'}},
                   {'index': 2, 'corked': True, 'properties': {'application.process.id': '7'}},
                   {'index': 3, 'corked': False, 'properties': {'application.process.id': '7'}}]
        self.assertEqual([item['index'] for item in matching_streams(streams, 7)], [3])
        self.assertIsNone(matching_sink([{'name': 'alsa_output.speakers'}], REMOTE))
        name = 'bluez_output.12_34_56_78_9A_BC.1'
        self.assertEqual(matching_sink([{'name': name}], REMOTE), name)

    def test_browser_audio_subprocess_is_matched_by_ancestry_not_its_label(self):
        streams = [
            {'index': 1, 'corked': False, 'properties': {'application.process.id': '124'}},
            {'index': 2, 'corked': False, 'properties': {'application.process.id': '125'}},
            {'index': 3, 'corked': False, 'properties': {'application.process.id': '999', 'application.name': 'Google Chrome'}},
            {'index': 4, 'corked': True, 'properties': {'application.process.id': '124'}},
            {'index': 5, 'corked': False, 'properties': {'application.process.id': 'dead'}},
            {'index': 6, 'corked': False, 'properties': {'application.process.id': '777'}}]
        parents = {124: 123, 125: 124, 999: 1, 777: 778, 778: 777}
        with patch('airpods_panel.routing._process_parent', side_effect=parents.get):
            self.assertEqual([s['index'] for s in matching_streams(streams, 123)], [1, 2])


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.config = patch('airpods_panel.routing.GLib.get_user_config_dir', return_value=self.directory.name)
        self.config.start()
        self.backend = Backend()
        self.messages = []
        self.engine = AutomaticRouting(self.backend, self.messages.append)
        self.engine.speaker_guard = Mock(session=None)
        self.engine.active = self.engine.enabled = True
        self.engine.players = {PLAYER_NAME: 'Playing'}
        self.calls = []
        self.engine._call = lambda *args: self.calls.append(args[:3])

    def tearDown(self):
        self.engine.close()
        self.config.stop()
        self.directory.cleanup()

    def request(self):
        self.engine.request = (PLAYER_NAME, time.monotonic(), 123, DEVICE)

    def local_audio(self, streams=None):
        self.engine.player_pids[PLAYER_NAME] = 123
        self.engine.packet(audio_source(LOCAL, 2))
        self.streams = streams if streams is not None else [
            {'index': 42, 'sink': 7, 'corked': False, 'properties': {'application.process.id': '123'}}]
        self.commands = []
        def pactl(args, callback):
            self.commands.append(args)
            if args[-1] == 'sinks':
                callback(json.dumps([{'index': 7, 'name': 'bluez_output.12_34_56_78_9A_BC.1'}]))
            elif args[-1] == 'sink-inputs':
                callback(json.dumps(self.streams))
            else:
                callback('')
        self.engine._pactl = pactl

    def test_phone_autoplay_request_does_not_pause_or_release_active_pc_media(self):
        self.local_audio()
        self.engine.packet(incoming({'audioRoutingSetOwnershipToFalse': True, 'reason': 'Hijackv2'}))
        self.assertEqual(self.calls, [])
        self.assertNotIn(RELEASE, self.backend.sent)
        self.assertNotIn(OWN, self.backend.sent)  # Still local: do not cause a handoff.
        self.assertTrue(self.engine.claimed)
        self.assertEqual(self.engine.local_playback, (PLAYER_NAME, 123, DEVICE))

    def test_confirmed_phone_media_is_allowed_without_pulling_it_back_to_pc(self):
        self.local_audio()
        for _ in range(3):
            self.engine.packet(audio_source(REMOTE, 2))
            self.engine.packet(RELEASE)
        self.assertNotIn(OWN, self.backend.sent)
        self.assertIn((PLAYER_NAME, PLAYER, 'Pause'), self.calls)
        self.assertFalse(self.engine.claimed)
        self.assertEqual(self.commands, [])
        self.assertEqual(self.messages[-1], 'Audio is on another device')

    def test_phone_changes_from_idle_scrolling_to_playback_without_a_second_request(self):
        self.local_audio()
        self.engine.packet(incoming({'audioRoutingSetOwnershipToFalse': True,
                                     'HostStreamingState': 'NO'}))
        self.assertEqual(self.calls, [])
        self.assertNotIn(RELEASE, self.backend.sent)
        self.engine.packet(incoming({'HostStreamingState': 'YES', 'otherDeviceAudioCategory': 301}))
        self.assertEqual(self.backend.sent[-1], RELEASE)
        self.assertIn((PLAYER_NAME, PLAYER, 'Pause'), self.calls)
        self.assertNotIn(OWN, self.backend.sent)

    def test_playing_phone_request_is_allowed_independently_of_app_name(self):
        for app in ('com.atebits.Tweetie2', 'com.zhiliaoapp.musically'):
            with self.subTest(app=app):
                self.local_audio()
                self.engine.packet(incoming({'audioRoutingSetOwnershipToFalse': True,
                                             'PlayingApp': app, 'HostStreamingState': 'YES',
                                             'otherDeviceAudioCategory': 301}))
                self.assertEqual(self.backend.sent[-1], RELEASE)
                self.assertNotIn(OWN, self.backend.sent)

    def test_stale_or_other_peer_streaming_report_cannot_confirm_an_idle_request(self):
        self.local_audio()
        self.engine.peer_streaming = {REMOTE: (True, time.monotonic() - 10)}
        self.engine.packet(incoming({'HostStreamingState': 'YES', 'otherDeviceAudioCategory': 301}, '12:34:56:78:9A:BD'))
        self.engine.packet(incoming({'audioRoutingSetOwnershipToFalse': True}))
        self.assertNotIn(RELEASE, self.backend.sent)
        self.assertEqual(self.calls, [])

    def test_open_but_idle_phone_route_is_not_treated_as_audio_playback(self):
        self.local_audio()
        self.engine.packet(incoming({'audioRoutingSetOwnershipToFalse': True,
                                     'hostStreamingState': 'YES', 'otherDeviceAudioCategory': 100}))
        self.assertEqual(self.calls, [])
        self.assertNotIn(RELEASE, self.backend.sent)
        self.engine.packet(incoming({'hostStreamingState': 'YES', 'otherDeviceAudioCategory': 301}))
        self.assertEqual(self.backend.sent[-1], RELEASE)
        self.assertIn((PLAYER_NAME, PLAYER, 'Pause'), self.calls)

    def test_untyped_ownership_loss_waits_for_source_and_never_reclaims_a_call(self):
        self.local_audio()
        self.engine.packet(RELEASE)
        self.assertNotIn(OWN, self.backend.sent)
        self.assertEqual(self.calls, [])
        self.engine.packet(audio_source(REMOTE, 1))
        self.assertNotIn(OWN, self.backend.sent)
        self.assertIn((PLAYER_NAME, PLAYER, 'Pause'), self.calls)
        self.assertFalse(self.engine.claimed)

    def test_pause_releases_ownership_on_the_next_phone_request(self):
        self.local_audio()
        self.engine.edges.observe([PLAYER_NAME])
        self.engine.packet(incoming({'audioRoutingSetOwnershipToFalse': True}))
        self.engine._player_changed(PLAYER_NAME, GLib.Variant('(sa{sv}as)',
            (PLAYER, {'PlaybackStatus': GLib.Variant('s', 'Paused')}, [])))
        self.engine.packet(incoming({'audioRoutingSetOwnershipToFalse': True}))
        self.assertIn(RELEASE, self.backend.sent)
        self.assertNotIn(OWN, self.backend.sent)
        self.assertIsNone(self.engine.local_playback)
        self.assertEqual(self.calls, [])

    def test_stale_mpris_unrelated_stream_and_other_output_do_not_block_phone(self):
        for field in ('absent', 'corked', 'other-process', 'other-output'):
            with self.subTest(field=field):
                stream = {'index': 42, 'sink': 7, 'corked': False,
                          'properties': {'application.process.id': '123'}}
                if field == 'corked':
                    stream['corked'] = True
                elif field == 'other-process':
                    stream['properties']['application.process.id'] = '999'
                elif field == 'other-output':
                    stream['sink'] = 8
                self.local_audio([] if field == 'absent' else [stream])
                self.backend.sent.clear()
                self.engine.packet(incoming({'audioRoutingSetOwnershipToFalse': True}))
                self.assertIn(RELEASE, self.backend.sent)
                self.assertNotIn(OWN, self.backend.sent)
                self.assertFalse(self.engine.claimed)

    def test_existing_phone_playback_is_not_stolen_on_app_start(self):
        self.engine.player_pids[PLAYER_NAME] = 123
        self.engine.packet(audio_source(REMOTE, 2))
        self.assertNotIn(OWN, self.backend.sent)

    def test_changing_output_to_speakers_stops_protecting_the_old_airpods_stream(self):
        self.local_audio()
        self.engine.packet(incoming({'audioRoutingSetOwnershipToFalse': True}))
        self.assertIsNotNone(self.engine.local_playback)
        self.streams[0]['sink'] = 8
        self.engine.packet(audio_source(REMOTE, 2))
        self.assertNotIn(OWN, self.backend.sent)
        self.assertIsNone(self.engine.local_playback)

    def test_local_source_confirmation_during_verification_cancels_redundant_claim(self):
        self.local_audio()
        pending = []
        self.engine._pactl = lambda args, callback: pending.append(callback)
        self.engine.packet(incoming({'audioRoutingSetOwnershipToFalse': True}))
        pending[0](json.dumps([{'index': 7, 'name': 'bluez_output.12_34_56_78_9A_BC.1'}]))
        self.engine.packet(audio_source(LOCAL, 2))
        pending[1](json.dumps(self.streams))
        self.assertNotIn(OWN, self.backend.sent)
        self.assertEqual(self.calls, [])

    def test_manual_phone_reverse_overrides_playback_protection_and_pending_claim(self):
        self.local_audio()
        self.engine.audio_source = None
        self.request()
        self.engine._claim()
        self.assertTrue(self.engine.awaiting)
        self.engine.packet(incoming({'audioRoutingSetOwnershipToFalse': True,
                                     'reason': 'ReverseBannerTapped'}))
        self.assertEqual(self.backend.sent[-1], RELEASE)
        self.assertIn((PLAYER_NAME, PLAYER, 'Pause'), self.calls)
        self.assertIsNone(self.engine.transfer)

    def test_explicit_phone_output_choice_overrides_an_idle_report(self):
        self.local_audio()
        self.engine.packet(incoming({'audioRoutingSetOwnershipToFalse': True,
                                     'reason': 'ManualRoute', 'hostStreamingState': 'NO',
                                     'otherDeviceAudioCategory': 100}))
        self.assertEqual(self.backend.sent[-1], RELEASE)
        self.assertFalse(self.engine.claimed)

    def test_already_confirmed_pc_audio_does_not_wait_for_a_duplicate_ack(self):
        self.local_audio()
        self.request()
        self.engine._claim()
        self.assertNotIn(OWN, self.backend.sent)
        self.assertFalse(self.engine.awaiting)
        self.assertIsNone(self.engine.request)
        self.assertEqual(self.messages[-1], 'Audio is on this computer')

    def test_verified_handoff_sends_name_then_one_banner_to_the_previous_source(self):
        self.local_audio()
        self.engine.packet(audio_source(REMOTE, 2))
        self.engine.packet(audio_source(REMOTE, 0))
        self.engine.peers['12:34:56:78:9A:BD'] = None
        self.request()
        self.engine._claim()
        self.engine.packet(audio_source(LOCAL, 2))
        self.engine.packet(OWN)
        self.request()
        self.engine._claim()
        packets = [p for p in self.backend.sent if p[4] == 0x10]
        notices = [p for p in packets if decode_fields(p[15:]).get('SmartRoutingKeyShowNearbyUI')]
        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0][6:12], bytes.fromhex('bc9a78563412'))
        self.assertEqual(decode_fields(notices[0][15:]), {
            'SmartRoutingKeyShowNearbyUI': True, 'reason': 'hijackv2', 'localscore': 301,
            'audioRoutingScore': 301, 'audioRoutingSetOwnershipToFalse': True, 'remotescore': 301})
        reports = [decode_fields(p[15:]) for p in packets[:packets.index(notices[0])]
                   if p[6:12] == notices[0][6:12]]
        self.assertTrue(any(r.get('btName') == self.backend.local_name()
                            and r.get('hostStreamingState') == 'YES' for r in reports))

    def test_old_media_source_and_idle_connected_peers_get_no_banner(self):
        self.local_audio()
        with patch('airpods_panel.routing.time.monotonic', return_value=time.monotonic() - 60):
            self.engine.packet(audio_source(REMOTE, 2))
            self.engine.packet(audio_source(REMOTE, 0))
        self.request()
        self.engine._claim()
        self.engine.packet(OWN)
        self.assertEqual(self.backend.sent, [OWN])

    def test_peer_that_took_over_with_a_media_relay_gets_the_return_banner(self):
        self.local_audio()
        self.engine.packet(incoming({'audioRoutingSetOwnershipToFalse': True,
                                     'hostStreamingState': 'YES', 'otherDeviceAudioCategory': 301}))
        self.assertEqual(self.backend.sent, [RELEASE])
        self.request()
        self.engine._claim()
        self.engine.packet(OWN)
        self.assertTrue(decode_fields(self.backend.sent[-1][15:])['SmartRoutingKeyShowNearbyUI'])

    def test_unverified_output_and_disconnect_during_verification_get_no_banner(self):
        self.local_audio()
        self.engine.packet(audio_source(REMOTE, 2))
        self.streams[0]['sink'] = 8
        self.request()
        self.engine._claim()
        with patch('airpods_panel.routing.GLib.timeout_add') as retry:
            self.engine.packet(OWN)
            self.assertEqual(self.backend.sent, [OWN])
            self.streams[0]['sink'] = 7
            self.engine.packet(HEADER + bytes((0x2e, 0, 1, 0, 0)))
            _, callback, *args = retry.call_args.args
            callback(*args)
        self.assertEqual(self.backend.sent, [OWN])

    def test_closed_case_pauses_owned_audio_and_blocks_new_claims_until_opened(self):
        self.local_audio()
        self.engine.set_case_closed(True)
        self.assertIn((PLAYER_NAME, PLAYER, 'Pause'), self.calls)
        self.request()
        self.engine._claim()
        self.assertNotIn(OWN, self.backend.sent)
        self.assertIsNone(self.engine.request)
        self.engine.set_case_closed(False)
        self.request()
        self.engine._claim()
        self.assertIn(OWN, self.backend.sent)

    def test_closed_case_does_not_pause_media_already_on_computer_speakers(self):
        self.engine.set_case_closed(True)
        self.assertEqual(self.calls, [])

    def test_call_cancels_in_flight_protection_check(self):
        self.local_audio()
        pending = []
        self.engine._pactl = lambda args, callback: pending.append(callback)
        self.engine.packet(incoming({'audioRoutingSetOwnershipToFalse': True}))
        self.engine.packet(audio_source(REMOTE, 1))
        pending[0](json.dumps([{'index': 7, 'name': 'bluez_output.12_34_56_78_9A_BC.1'}]))
        self.assertEqual(len(pending), 1)
        self.assertNotIn(OWN, self.backend.sent)
        self.assertIsNone(self.engine.protection)
        self.assertIn((PLAYER_NAME, PLAYER, 'Pause'), self.calls)

    def test_pause_during_audio_verification_cannot_restore_old_playback(self):
        self.local_audio()
        pending = []
        self.engine._pactl = lambda args, callback: pending.append(callback)
        self.engine.packet(incoming({'audioRoutingSetOwnershipToFalse': True}))
        pending[0](json.dumps([{'index': 7, 'name': 'bluez_output.12_34_56_78_9A_BC.1'}]))
        self.engine._player_changed(PLAYER_NAME, GLib.Variant('(sa{sv}as)',
            (PLAYER, {'PlaybackStatus': GLib.Variant('s', 'Paused')}, [])))
        pending[1](json.dumps(self.streams))
        self.assertNotIn(OWN, self.backend.sent)
        self.assertIsNone(self.engine.protection)
        self.assertEqual(self.calls, [])

    def test_link_reset_cancels_in_flight_playback_protection(self):
        self.local_audio()
        pending = []
        self.engine._pactl = lambda args, callback: pending.append(callback)
        self.engine.packet(incoming({'audioRoutingSetOwnershipToFalse': True}))
        self.engine.link_changed('closed')
        pending[0]('[]')
        self.assertEqual(len(pending), 1)
        self.assertNotIn(OWN, self.backend.sent)

    def test_streaming_announcements_use_captured_ios_keys_and_update_immediately(self):
        self.local_audio()
        self.engine.peers = {REMOTE: None}
        self.engine._announce()
        self.engine._announce()
        self.assertEqual(len(self.backend.sent), 1)
        fields = decode_fields(self.backend.sent[0][15:])
        self.assertEqual(fields['btName'], self.backend.local_name())
        self.assertEqual(fields['playingApp'], PLAYER_NAME)
        self.assertEqual(fields['hostStreamingState'], 'YES')
        self.engine._player_changed(PLAYER_NAME, GLib.Variant('(sa{sv}as)',
            (PLAYER, {'PlaybackStatus': GLib.Variant('s', 'Paused')}, [])))
        self.assertEqual(len(self.backend.sent), 2)
        fields = decode_fields(self.backend.sent[-1][15:])
        self.assertEqual(fields['hostStreamingState'], 'NO')
        self.assertEqual(fields['btName'], self.backend.local_name())
        self.assertEqual(fields['otherDeviceAudioCategory'], 100)

    def test_unverified_linux_playback_cannot_advertise_an_active_route(self):
        self.engine.peers = {REMOTE: None}
        self.engine._announce()
        self.assertEqual(decode_fields(self.backend.sent[-1][15:])['hostStreamingState'], 'NO')
        self.local_audio(streams=[])
        self.engine._announce()
        self.assertTrue(all(decode_fields(p[15:])['otherDeviceAudioCategory'] == 100 for p in self.backend.sent))

    def test_muted_streams_and_zero_volume_cannot_start_a_handoff(self):
        for props in ({'mute': True}, {'volume': {'front-left': {'value': 0}}}, {'corked': True}):
            stream = {'index': 42, 'properties': {'application.process.id': '123'}, 'corked': False, **props}
            self.engine._pactl = lambda args, callback: callback(json.dumps([stream]))
            self.engine._check_audio(PLAYER_NAME, 123, self.engine.generation, time.monotonic() - 3)
            self.assertFalse(self.backend.sent or self.backend.connections)
            self.assertIsNone(self.engine.request)

    def test_ready_after_reconnection_rechecks_stream_before_claiming_audio(self):
        self.backend.ready = False
        self.local_audio()
        self.engine._check_audio(PLAYER_NAME, 123, self.engine.generation, time.monotonic())
        self.assertEqual(self.backend.connections, [(DEVICE, 'control')])
        self.streams.clear()
        self.backend.ready = True
        with patch('airpods_panel.routing.GLib.timeout_add'):
            self.engine.link_changed('ready')
        self.assertFalse(self.backend.sent)
        self.assertIsNone(self.engine.request)

    def test_only_confirmed_playback_opens_a_missing_audio_sink(self):
        self.request()
        self.engine._claim()
        self.assertEqual(self.backend.connections, [])
        self.engine._pactl = lambda args, callback: callback('[]')
        with patch('airpods_panel.routing.GLib.timeout_add') as timer:
            self.engine.packet(OWN)
        self.assertEqual(self.backend.connections, [(DEVICE, 'audio')])
        timer.assert_called_once()

    def test_fast_pause_resume_is_not_lost_between_polls(self):
        engine = self.engine
        engine.edges.observe([PLAYER_NAME])
        with patch.object(engine, '_player_started') as started:
            for state in ('Paused', 'Playing'):
                engine._player_changed(PLAYER_NAME, GLib.Variant('(sa{sv}as)',
                    (PLAYER, {'PlaybackStatus': GLib.Variant('s', state)}, [])))
            started.assert_called_once_with(PLAYER_NAME, engine.generation)
            engine._observe_players()
            started.assert_called_once()

    def test_bluetooth_reset_during_player_identification_keeps_process_identity(self):
        class Bus:
            def signal_subscribe(self, *args): return 42
            def signal_unsubscribe(self, subscription): pass
        self.engine.bus = Bus()
        pending = []
        self.engine._identify_player = lambda player, callback: pending.append(callback)
        self.engine._watch_players([PLAYER_NAME])
        self.engine.link_changed('reset')
        pending[0](123)
        self.assertEqual(self.engine.player_pids[PLAYER_NAME], 123)
        self.engine._watch_players([])
        pending[0](123)
        self.assertEqual(self.engine.player_pids, {})

    def test_claim_requires_current_playback_and_device(self):
        for field in ('expired', 'changed-device', 'paused', 'manual', 'call'):
            with self.subTest(field=field):
                self.request()
                self.engine.players[PLAYER_NAME] = 'Playing'
                self.engine.manual_hold = self.engine.peer_call = False
                self.backend.selected = DEVICE
                if field == 'expired':
                    self.engine.request = (PLAYER_NAME, time.monotonic() - 10, 123, DEVICE)
                elif field == 'changed-device':
                    self.backend.selected = '/other'
                elif field == 'paused':
                    self.engine.players[PLAYER_NAME] = 'Paused'
                elif field == 'manual':
                    self.engine.manual_hold = True
                else:
                    self.engine.peer_call = True
                self.engine._claim()
                self.assertEqual(self.backend.sent, [])

    def test_phone_audio_arms_the_speaker_before_any_local_play_request(self):
        self.engine.players.clear()
        self.engine.packet(audio_source(REMOTE, 2))
        self.engine.speaker_guard.arm.assert_called_once()
        self.assertNotIn(OWN, self.backend.sent)
        self.engine.packet(audio_source(LOCAL, 2))
        self.engine.speaker_guard.release.assert_not_called()
        self.engine.link_changed('closed')
        self.engine.speaker_guard.link_lost.assert_called_once()
        self.engine.set_case_closed(True)
        self.engine.speaker_guard.release.assert_called_once()

    def test_release_requires_every_playing_stream_on_the_real_airpods_sink(self):
        guard = self.engine.speaker_guard
        guard.session = object()
        streams = [{'index': index, 'sink': sink, 'corked': False,
                    'properties': {'application.process.id': '123'}}
                   for index, sink in ((1, 40), (2, 50))]
        self.engine._pactl = lambda args, callback: callback(json.dumps(streams))
        with patch('airpods_panel.routing.GLib.timeout_add') as retry:
            self.engine._verify_handoff(lambda: True, PLAYER_NAME, 123, 40, time.monotonic(), guard.session, None)
            guard.release.assert_not_called()
            streams[1]['sink'] = 40
            _, fn, *args = retry.call_args.args
            fn(*args)
        guard.release.assert_called_once()

    def test_only_recent_idle_peers_receive_yield_request(self):
        self.engine.peers = {REMOTE: (100, time.monotonic())}
        self.request()
        self.engine._claim()
        self.assertEqual(len(self.backend.sent), 2)
        self.assertTrue(decode_fields(self.backend.sent[0][15:])['audioRoutingSetOwnershipToFalse'])
        self.assertEqual(self.backend.sent[1], OWN)
        self.assertIsNotNone(self.engine.transfer)

    def test_remote_call_cancels_even_a_pending_claim_and_pauses_player(self):
        self.request()
        self.engine._claim()
        self.engine.packet(audio_source(REMOTE, 1))
        self.assertTrue(self.engine.peer_call)
        self.assertIsNone(self.engine.request)
        self.assertIsNone(self.engine.transfer)
        self.assertFalse(self.engine.awaiting)
        self.assertIn((PLAYER_NAME, PLAYER, 'Pause'), self.calls)

    def test_contradictory_relay_cannot_pause_local_media(self):
        self.engine.packet(incoming({'btAddress': LOCAL, 'audioRoutingSetOwnershipToFalse': True}))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.engine.peers, {})

    def test_confirmed_claim_moves_only_the_requesting_stream(self):
        self.request()
        self.engine._claim()
        commands = []
        def pactl(args, callback):
            commands.append(args)
            if args[-1] == 'sinks':
                callback(json.dumps([{'name': 'bluez_output.12_34_56_78_9A_BC.1'}]))
            elif args[-1] == 'sink-inputs':
                callback(json.dumps([{'index': 42, 'corked': False, 'properties': {'application.process.id': '123'}},
                                     {'index': 43, 'corked': False, 'properties': {'application.process.id': '999'}}]))
            else:
                callback('')
        self.engine._pactl = pactl
        self.engine.packet(OWN)
        self.assertEqual(commands[-1], ['move-sink-input', '42', 'bluez_output.12_34_56_78_9A_BC.1'])
        self.assertEqual(self.messages[-1], 'Audio is on this computer')
        self.assertEqual(len(commands), 3)

    def test_disable_invalidates_pending_work(self):
        generation = self.engine.generation
        self.request()
        self.engine.set_enabled(False)
        self.assertIsNone(self.engine.request)
        self.assertFalse(self.engine._eligible(PLAYER_NAME, generation))
        saved = json.loads((Path(self.directory.name) / 'freepods/preferences.json').read_text())
        self.assertFalse(saved['automatic_switching'])

    def test_preferences_from_the_former_name_are_moved_once(self):
        root = Path(self.directory.name)
        (root / 'freepods/preferences.json').unlink(missing_ok=True)
        legacy = root / 'airpods-panel/preferences.json'
        legacy.parent.mkdir(exist_ok=True)
        legacy.write_text(json.dumps({'automatic_switching': True}))
        engine = AutomaticRouting(Backend(), lambda _: None)
        self.assertTrue(engine.enabled)
        self.assertFalse(legacy.parent.exists())
        self.assertTrue((root / 'freepods/preferences.json').exists())
        engine.close()

    def test_enabling_routing_during_an_existing_phone_call_does_not_forget_it(self):
        self.engine.enabled = False
        self.engine.packet(audio_source(REMOTE, 1))
        self.assertEqual(self.calls, [])
        self.engine.set_active(False)
        self.engine.set_enabled(True)
        self.engine.active = True
        self.engine.players = {PLAYER_NAME: 'Playing'}
        self.request()
        self.engine._claim()
        self.assertTrue(self.engine.peer_call)
        self.assertEqual(self.backend.sent, [])

    def test_disconnection_cancels_an_output_move_already_being_prepared(self):
        self.request()
        self.engine._claim()
        pending = []
        self.engine._pactl = lambda args, callback: pending.append((args, callback))
        self.engine.packet(OWN)
        self.assertEqual(pending[0][0], ['--format=json', 'list', 'sinks'])
        self.backend.ready = False
        self.engine.link_changed('closed')
        pending[0][1](json.dumps([{'name': 'bluez_output.12_34_56_78_9A_BC.1'}]))
        self.assertEqual(len(pending), 1)


class SessionBusTests(unittest.TestCase):
    def test_real_mpris_fast_signals_and_process_identity_trigger_one_claim(self):
        # Run under dbus-run-session to isolate this MPRIS fixture from desktop players.
        if os.environ.get('AIRPODS_TEST_PRIVATE_BUS') != '1':
            self.skipTest('Requires the isolated D-Bus test session')
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        state = ['Playing']
        xml = '<node><interface name="org.mpris.MediaPlayer2.Player"><property name="PlaybackStatus" type="s" access="read"/></interface></node>'
        info = Gio.DBusNodeInfo.new_for_xml(xml)
        registration = bus.register_object(PATH, info.interfaces[0], None,
            lambda *_: GLib.Variant('s', state[0]), None)
        name = Gio.bus_own_name_on_connection(bus, PLAYER_NAME, Gio.BusNameOwnerFlags.NONE, None, None)
        def pump(seconds):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                while GLib.MainContext.default().pending():
                    GLib.MainContext.default().iteration(False)
                time.sleep(.002)
        backend = Backend()
        with tempfile.TemporaryDirectory() as directory, patch('airpods_panel.routing.GLib.get_user_config_dir', return_value=directory):
            engine = AutomaticRouting(backend, lambda _: None)
            engine.enabled = True
            engine._pactl = lambda args, callback: callback(json.dumps([
                {'index': 5, 'corked': False, 'properties': {'application.process.id': str(os.getpid())}}]))
            try:
                pump(.1)
                engine.set_active(True)
                pump(.15)
                self.assertEqual(backend.sent, [])
                # Both changes occur between the 650 ms discovery polls.
                for status in ('Paused', 'Playing'):
                    state[0] = status
                    bus.emit_signal(None, PATH, 'org.freedesktop.DBus.Properties', 'PropertiesChanged',
                        GLib.Variant('(sa{sv}as)', (PLAYER,
                            {'PlaybackStatus': GLib.Variant('s', status)}, [])))
                pump(.2)
                self.assertEqual(backend.sent, [OWN])
                self.assertIsNotNone(engine.transfer)
                engine._poll(); pump(.1)
                self.assertEqual(backend.sent, [OWN])
            finally:
                engine.close()
                Gio.bus_unown_name(name)
                bus.unregister_object(registration)

    def test_a_new_player_is_discovered_from_its_bus_name_without_waiting_for_a_poll(self):
        if os.environ.get('AIRPODS_TEST_PRIVATE_BUS') != '1':
            self.skipTest('Requires the isolated D-Bus test session')
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        def pump(seconds):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                while GLib.MainContext.default().pending():
                    GLib.MainContext.default().iteration(False)
                time.sleep(.002)
        with tempfile.TemporaryDirectory() as directory, patch('airpods_panel.routing.GLib.get_user_config_dir', return_value=directory):
            engine = AutomaticRouting(Backend(), lambda _: None)
            engine.enabled = True
            name = 0
            try:
                engine.set_active(True)
                pump(.15)
                self.assertEqual(engine.timer_interval, IDLE_POLL_MS)
                self.assertNotIn(PLAYER_NAME, engine.player_subscriptions)
                name = Gio.bus_own_name_on_connection(bus, PLAYER_NAME, Gio.BusNameOwnerFlags.NONE, None, None)
                pump(.3)
                self.assertIn(PLAYER_NAME, engine.player_subscriptions)
                engine.set_active(False)
                self.assertFalse(engine.timer or engine.owner_subscription)
            finally:
                engine.close()
                if name:
                    Gio.bus_unown_name(name)
