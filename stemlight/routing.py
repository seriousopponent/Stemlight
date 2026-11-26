"""AAP ownership exchange driven by new, corroborated MPRIS playback."""
import json
import logging
import os
import time
from pathlib import Path
from gi.repository import Gio, GLib
from .protocol import HEADER
from .speaker_guard import SpeakerGuard

log = logging.getLogger('stemlight.routing')
PLAYER = 'org.mpris.MediaPlayer2.Player'
PATH = '/org/mpris/MediaPlayer2'
# Player discovery follows NameOwnerChanged and status follows PropertiesChanged.
# The timer only expires pending requests and repairs a missed signal.
FAST_POLL_MS = 650
IDLE_POLL_MS = 5000
OWN = HEADER + bytes((9, 0, 6, 1, 0, 0, 0))
RELEASE = HEADER + bytes((9, 0, 6, 0, 0, 0, 0))


def address(raw):
    return ':'.join(f'{byte:02X}' for byte in raw)


def valid_address(value):
    try:
        raw = bytes.fromhex(value.replace(':', ''))
        return len(raw) == 6 and raw != bytes(6) and raw != bytes([255]) * 6
    except (ValueError, AttributeError):
        return False


def _process_parent(pid):
    try:
        process = Path('/proc') / str(pid)
        if process.stat().st_uid != os.getuid():
            return None
        # comm may contain spaces/parentheses; fields after its last ')' start
        # with state, ppid. Never match by process name or application label.
        return int((process / 'stat').read_text().rsplit(')', 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        return None


def process_belongs_to(stream_pid, player_pid):
    try:
        current, owner = int(stream_pid), int(player_pid)
    except (ValueError, TypeError):
        return False
    seen = set()
    for _ in range(16):
        if current is None or current <= 1 or current in seen:
            return False
        if current == owner:
            return True
        seen.add(current)
        current = _process_parent(current)
    return False


def matching_streams(streams, pid):
    return [item for item in streams if item.get('corked') is False and item.get('mute') is not True
            and (not item.get('volume') or any(channel.get('value', 0) > 0 for channel in item['volume'].values()))
            and process_belongs_to(item.get('properties', {}).get('application.process.id'), pid)]


def matching_sink(sinks, device_address):
    normalized = device_address.upper().replace('_', ':')
    for sink in sinks:
        props = sink.get('properties', {})
        if any(str(props.get(key, '')).upper().replace('_', ':') == normalized
               for key in ('api.bluez5.address', 'device.string')):
            return sink.get('name')
        if sink.get('name', '').upper().startswith('BLUEZ_OUTPUT.' + normalized.replace(':', '_') + '.'):
            return sink['name']
    return None


def decode_fields(data):
    if not data or not 0xE0 <= data[0] <= 0xEE:
        raise ValueError('Invalid routing dictionary')
    index, cache = 1, []
    def read(count):
        nonlocal index
        if count > 1024 or index + count > len(data):
            raise ValueError('Truncated routing data')
        result = data[index:index + count]
        index += count
        return result
    def value():
        tag = read(1)[0]
        if tag in (1, 2):
            return tag == 1
        if 8 <= tag <= 0x2F:
            return tag - 8
        if 0xA0 <= tag <= 0xC0:
            if tag - 0xA0 >= len(cache):
                raise ValueError('Invalid routing reference')
            return cache[tag - 0xA0]
        if 0x30 <= tag <= 0x33:
            result = int.from_bytes(read(1 << (tag - 0x30)), 'little')
        elif 0x40 <= tag <= 0x64:
            size = tag - 0x40 if tag <= 0x60 else int.from_bytes(read(tag - 0x60), 'little')
            result = read(size).decode('utf-8')
        else:
            raise ValueError('Unsupported routing type')
        if result not in cache:
            cache.append(result)
        return result
    fields = {}
    for _ in range(data[0] - 0xE0):
        key = value()
        if not isinstance(key, str) or key in fields:
            raise ValueError('Invalid routing key')
        fields[key] = value()
    if index != len(data):
        raise ValueError('Trailing routing data')
    return fields


def relay(target, fields):
    if not valid_address(target) or len(fields) > 14:
        raise ValueError('Invalid routing destination/fields')
    body = bytearray((1, 0xE0 + len(fields)))
    cache = []
    def write(value):
        if isinstance(value, bool):
            body.append(1 if value else 2)
            return
        if isinstance(value, int) and 0 <= value < 40:
            body.append(value + 8)
            return
        if value in cache:
            body.append(0xA0 + cache.index(value))
            return
        cache.append(value)
        if isinstance(value, str):
            raw = value.encode('utf-8')
            if len(raw) > 255:
                raise ValueError('Routing text too long')
            body.extend((0x40 + len(raw),) if len(raw) <= 32 else (0x61, len(raw)))
            body.extend(raw)
        elif isinstance(value, int) and 0 <= value <= 65535:
            size = 1 if value <= 255 else 2
            body.append(0x30 if size == 1 else 0x31)
            body.extend(value.to_bytes(size, 'little'))
        else:
            raise ValueError('Unsupported routing value')
    for key, value in fields.items():
        write(key)
        write(value)
    return HEADER + bytes((0x10, 0)) + bytes.fromhex(target.replace(':', ''))[::-1] + len(body).to_bytes(2, 'little') + body


def migrate_preferences(legacy, current):
    """Move preferences saved under the project's former name, once."""
    if current.exists() or not legacy.exists():
        return
    try:
        current.parent.mkdir(parents=True, exist_ok=True)
        legacy.replace(current)
        log.info('Moved preferences from %s to %s', legacy, current)
        legacy.parent.rmdir()
    except OSError:
        # A non-empty legacy folder stays; an unreadable one keeps the defaults.
        pass


class PlaybackEdges:
    def __init__(self):
        self.previous = None
    def observe(self, players):
        current = set(players)
        added = current - self.previous if self.previous is not None else set()
        self.previous = current
        return next(iter(sorted(added)), None)
    def reset(self):
        self.previous = None


class AutomaticRouting:
    def __init__(self, bluetooth, report):
        self.bluetooth = bluetooth

        def logged_report(message):
            log.info('%s', message)
            report(message)
        self.report = logged_report
        self.enabled = False
        self.active = False
        self.manual_hold = False
        self.case_closed = False
        self.players = {}
        self.player_subscriptions = {}
        self.player_revisions = {}
        self.player_pids = {}
        self.edges = PlaybackEdges()
        self.peers = {}
        self.peer_streaming = {}
        self.deferred_peer = None
        self.peer_call = False
        self.audio_source = None
        self.previous_media_peer = None
        self.request = None
        self.claimed = False
        self.awaiting = 0
        self.transfer = None
        self.local_playback = None
        self.protection = None
        self.generation = 0
        self.refreshing = False
        self.announcement_check = None
        self.announcement_checked = 0
        self.closed = False
        self.bus = None
        self.timer = 0
        self.timer_interval = 0
        self.owner_subscription = 0
        self.processes = set()
        self.speaker_guard = SpeakerGuard(self._pactl, report)
        config = Path(GLib.get_user_config_dir())
        self.settings = config / 'stemlight' / 'preferences.json'
        # Earlier releases were called FreePods, and before that AirPods Panel.
        for former in ('freepods', 'airpods-panel'):
            migrate_preferences(config / former / 'preferences.json', self.settings)
        try:
            preferences = json.loads(self.settings.read_text())
            self.enabled = isinstance(preferences, dict) and preferences.get('automatic_switching') is True
        except (OSError, ValueError):
            pass
        bluetooth.routing = self

    def set_enabled(self, enabled):
        self.enabled = enabled
        self.manual_hold = False
        try:
            self.settings.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.settings.with_suffix('.tmp')
            temporary.write_text(json.dumps({'automatic_switching': enabled}))
            temporary.replace(self.settings)
        except OSError:
            self.report('Could not save the preference')
        self.set_active(self.active)

    def set_active(self, active):
        self.active = active
        self.generation += 1
        self.edges.reset()
        self.request = None
        self.transfer = None
        self.awaiting = 0
        self.claimed = False
        self.local_playback = self.protection = None
        self.deferred_peer = None
        self.previous_media_peer = None
        self.players = {}
        self._watch_players(())
        self.player_revisions.clear()
        self.player_pids.clear()
        # The accessory's current call/source state survives preference changes.
        # Only a link reset makes those observations stale.
        self._stop_timer()
        if self.owner_subscription:
            self.bus.signal_unsubscribe(self.owner_subscription)
            self.owner_subscription = 0
        if (active and self.enabled and not self.manual_hold and not self.case_closed
                and self.audio_source and self.audio_source != self.bluetooth.local_address()):
            self.speaker_guard.arm()
        else:
            self.speaker_guard.release()
        if active and self.enabled and not self.manual_hold:
            if self.bus is None:
                try:
                    self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
                except GLib.Error:
                    self.report('Could not access media players')
                    return
            self.owner_subscription = self.bus.signal_subscribe(
                'org.freedesktop.DBus', 'org.freedesktop.DBus', 'NameOwnerChanged', '/org/freedesktop/DBus',
                'org.mpris.MediaPlayer2', Gio.DBusSignalFlags.MATCH_ARG0_NAMESPACE, self._players_changed)
            self._poll()
            self.report('Waiting for playback')
        else:
            self.report('Manually disconnected · reconnect to resume' if self.manual_hold else 'Switch to AirPods when you play audio here')

    def _stop_timer(self):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0
            self.timer_interval = 0

    def _retime(self):
        # Pending requests need prompt expiry reports; otherwise rely on signals.
        if not self.owner_subscription:
            return
        interval = FAST_POLL_MS if self.request or self.awaiting else IDLE_POLL_MS
        if interval != self.timer_interval:
            self._stop_timer()
            self.timer_interval = interval
            self.timer = GLib.timeout_add(interval, self._poll)

    def _players_changed(self, *args):
        if not self.closed and self.active and self.enabled and not self.manual_hold:
            self._poll()

    def hold(self, paused):
        self.manual_hold = paused
        self.set_active(self.active)

    def set_case_closed(self, closed):
        if closed == self.case_closed:
            return
        self.case_closed = closed
        self.generation += 1
        self.request = self.transfer = self.protection = self.local_playback = None
        self.awaiting = 0
        if closed:
            self.previous_media_peer = None
            self.speaker_guard.release()
            if self.claimed or self.audio_source == self.bluetooth.local_address():
                for player, status in self.players.items():
                    if status == 'Playing':
                        self._call(player, PLAYER, 'Pause', None, lambda _: None)
            self.claimed = False
            self.report('AirPods are in the closed case')
        else:
            self.report('Case open · reconnecting')

    def link_changed(self, kind):
        if kind in ('closed', 'reset'):
            if kind == 'closed':
                self.speaker_guard.link_lost()
            else:
                self.speaker_guard.release()
            self.generation += 1
            self.peers.clear()
            self.peer_streaming.clear()
            self.deferred_peer = None
            self.peer_call = False
            self.audio_source = None
            self.previous_media_peer = None
            self.claimed = False
            self.awaiting = 0
            self.request = self.transfer = None
            self.local_playback = self.protection = None
        elif kind == 'ready' and self.request:
            # Control can take seconds to reconnect. Check that the original
            # player is still producing audio before claiming the new link.
            player, started, pid, path = self.request
            self.request = None
            if path == self.bluetooth.selected and time.monotonic() - started <= 9:
                self._check_audio(player, pid, self.generation, started)

    def _call(self, destination, interface, method, parameters, callback):
        def finish(bus, result):
            try:
                value = bus.call_finish(result).unpack()
            except GLib.Error:
                value = None
            if not self.closed:
                callback(value)
        self.bus.call(destination, PATH, interface, method, parameters, None,
                      Gio.DBusCallFlags.NONE, 1200, None, finish)

    def _watch_players(self, names):
        names = set(names)
        for player in set(self.player_subscriptions) - names:
            self.bus.signal_unsubscribe(self.player_subscriptions.pop(player))
            self.player_revisions.pop(player, None)
            self.player_pids.pop(player, None)
        for player in names - set(self.player_subscriptions):
            self.player_subscriptions[player] = self.bus.signal_subscribe(
                player, 'org.freedesktop.DBus.Properties', 'PropertiesChanged', PATH, PLAYER,
                Gio.DBusSignalFlags.NONE,
                lambda *args, player=player: self._player_changed(player, args[-1]))
            subscription = self.player_subscriptions[player]
            def identified(pid, player=player, subscription=subscription):
                # Process identity belongs to the D-Bus watch, not the Bluetooth
                # link generation (which can reset during app startup).
                if self.player_subscriptions.get(player) == subscription:
                    self.player_pids[player] = pid
            self._identify_player(player, identified)

    def _observe_players(self):
        if self.request and self.players.get(self.request[0]) != 'Playing':
            self.request = None
        if self.local_playback and self.players.get(self.local_playback[0]) != 'Playing':
            self.local_playback = None
        new = self.edges.observe(name for name, status in self.players.items() if status == 'Playing')
        if new and not self.peer_call:
            self._player_started(new, self.generation)

    def _player_changed(self, player, parameters):
        if self.closed or not self.active or not self.enabled or self.manual_hold:
            return
        interface, changed, _ = parameters.unpack()
        if interface != PLAYER or changed.get('PlaybackStatus') not in ('Playing', 'Paused', 'Stopped'):
            return
        self.player_revisions[player] = self.player_revisions.get(player, 0) + 1
        self.players[player] = changed['PlaybackStatus']
        # Seed the first complete snapshot without claiming pre-existing media.
        # After that, signals preserve fast pause/play edges between polls.
        if self.edges.previous is not None:
            self._observe_players()
        self._announce()

    def _poll(self):
        if self.closed or not self.active or not self.enabled or self.manual_hold:
            self.timer = self.timer_interval = 0
            return GLib.SOURCE_REMOVE
        self._refresh_players()
        interval = self.timer_interval
        self._retime()
        # _retime() installed a new source when the cadence changed.
        return GLib.SOURCE_CONTINUE if self.timer_interval == interval and self.timer else GLib.SOURCE_REMOVE

    def _refresh_players(self):
        now = time.monotonic()
        if self.request and now - self.request[1] > 9:
            self.request = None
            self.report('Switching failed · start playback again')
        if self.awaiting and now - self.awaiting > 3:
            self.awaiting = 0
            self.transfer = None
            self.report('AirPods did not confirm switching')
        if self.refreshing:
            return GLib.SOURCE_CONTINUE
        self.refreshing = True
        generation = self.generation
        def names_ready(bus, result):
            try:
                names = [name for name in bus.call_finish(result).unpack()[0] if name.startswith('org.mpris.MediaPlayer2.')]
            except GLib.Error:
                self.refreshing = False
                return
            if generation != self.generation or not self.active or self.closed:
                self.refreshing = False
                return
            self._watch_players(names)
            remaining = set(names)
            states = {name: self.players[name] for name in names if name in self.players}
            def done(name, value, revision=0):
                if self.player_revisions.get(name, 0) != revision:
                    states[name] = self.players.get(name)
                elif value and value[0].get('PlaybackStatus') in ('Playing', 'Paused', 'Stopped'):
                    states[name] = value[0]['PlaybackStatus']
                remaining.discard(name)
                if not remaining:
                    self.refreshing = False
                    if generation != self.generation:
                        return
                    self.players = states
                    if self.edges.previous is not None or all(name in states for name in names):
                        self._observe_players()
                    self._announce()
            for name in names:
                revision = self.player_revisions.get(name, 0)
                self._call(name, 'org.freedesktop.DBus.Properties', 'GetAll', GLib.Variant('(s)', (PLAYER,)),
                           lambda value, name=name, revision=revision: done(name, value, revision))
            if not names:
                done('', None)
        self.bus.call('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus', 'ListNames',
                      None, None, Gio.DBusCallFlags.NONE, 1200, None, names_ready)
        return GLib.SOURCE_CONTINUE

    def _pactl(self, arguments, callback):
        try:
            process = Gio.Subprocess.new(['pactl', *arguments],
                                         Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE)
        except GLib.Error:
            self.report('Could not read audio activity · pactl is required')
            callback(None)
            return
        self.processes.add(process)
        def expired():
            process.force_exit()
            return GLib.SOURCE_REMOVE
        timeout = GLib.timeout_add(2000, expired)
        def finished(process, result):
            if GLib.MainContext.default().find_source_by_id(timeout):
                GLib.source_remove(timeout)
            self.processes.discard(process)
            try:
                _, output, _ = process.communicate_utf8_finish(result)
                output = output if process.get_successful() else None
            except GLib.Error:
                output = None
            if not self.closed:
                callback(output)
        process.communicate_utf8_async(None, None, finished)

    def _identify_player(self, player, callback):
        def identified(bus, result):
            try:
                pid = bus.call_finish(result).unpack()[0]
            except GLib.Error:
                return
            if not self.closed:
                callback(pid)
        self.bus.call('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
                      'GetConnectionUnixProcessID', GLib.Variant('(s)', (player,)), None,
                      Gio.DBusCallFlags.NONE, 1200, None, identified)

    def _player_started(self, player, generation):
        def identified(pid):
            if self._eligible(player, generation):
                self.player_pids[player] = pid
                self._check_audio(player, pid, generation, time.monotonic())
        self._identify_player(player, identified)

    def _eligible(self, player, generation):
        return (generation == self.generation and not self.closed and self.enabled and self.active
                and not self.manual_hold and not self.case_closed and not self.peer_call
                and self.players.get(player) == 'Playing')

    def _check_audio(self, player, pid, generation, started):
        if not self._eligible(player, generation):
            return GLib.SOURCE_REMOVE
        def checked(output):
            if not self._eligible(player, generation):
                return
            try:
                rendering = matching_streams(json.loads(output), pid) if output else []
            except (ValueError, TypeError, AttributeError):
                rendering = []
            if not rendering:
                if time.monotonic() - started < 2.5:
                    GLib.timeout_add(300, self._check_audio, player, pid, generation, started)
                return
            if not self.bluetooth.selected:
                self.report('Pair your AirPods first')
                return
            self.request = (player, time.monotonic(), pid, self.bluetooth.selected)
            self._retime()
            self.report('Switching to this computer…')
            if self.bluetooth.ready:
                self._claim()
            else:
                self.bluetooth.wake_control(self.bluetooth.selected)
        self._pactl(['--format=json', 'list', 'sink-inputs'], checked)
        return GLib.SOURCE_REMOVE

    def _claim(self):
        if not self.request:
            return
        if (time.monotonic() - self.request[1] > 9 or self.request[3] != self.bluetooth.selected
                or not self._eligible(self.request[0], self.generation)):
            self.request = None
            return
        now = time.monotonic()
        if self.claimed and self.audio_source == self.bluetooth.local_address() and self.bluetooth.ready:
            # A fresh local-source report already confirms this route. A second
            # ownership write may be silently deduplicated by the accessory.
            transfer, self.request = self.request, None
            self.awaiting = 0
            self.transfer = None
            self._route_audio(transfer, self.generation, now, self._take_media_peer())
            return
        for peer, state in tuple(self.peers.items()):
            if state and state[0] == 100 and now - state[1] < 30:
                self.bluetooth.send_routing(relay(peer, {'localscore': 100, 'reason': 'Hijackv2',
                    'audioRoutingScore': 301, 'audioRoutingSetOwnershipToFalse': True, 'remotescore': 301}))
        if self.bluetooth.send_routing(OWN):
            self.awaiting = time.monotonic()
            self._retime()
            self.claimed = True
            self.transfer = self.request
            self.request = None

    def _confirmed(self):
        self.awaiting = 0
        transfer, self.transfer = self.transfer, None
        if not transfer:
            return
        self._route_audio(transfer, self.generation, time.monotonic(), self._take_media_peer())

    def _take_media_peer(self):
        previous, self.previous_media_peer = self.previous_media_peer, None
        if previous and previous[0] in self.peers and time.monotonic() < previous[1]:
            return previous[0]
        return None

    def _route_audio(self, transfer, generation, started, previous_peer, profile_requested=False):
        player, _, pid, path = transfer
        def current():
            return (self._eligible(player, generation) and self.bluetooth.selected == path
                    and self.bluetooth.ready and self.claimed)
        if not current():
            return GLib.SOURCE_REMOVE
        def sinks_ready(output):
            if not current():
                return
            target = target_index = None
            try:
                sinks = json.loads(output) if output else []
                target = matching_sink(sinks, self.bluetooth.device_address())
                target_index = next((s.get('index') for s in sinks if s.get('name') == target), None)
            except (ValueError, TypeError, AttributeError):
                pass
            if not target:
                if output is not None and not profile_requested:
                    # Only a confirmed, player-initiated handoff can open A2DP.
                    # Check again even on InProgress or AlreadyConnected.
                    self.bluetooth.connect_audio(path, lambda _:
                        self._route_audio(transfer, generation, time.monotonic(), previous_peer, True) if current() else None)
                elif time.monotonic() - started < 4:
                    GLib.timeout_add(400, self._route_audio, transfer, generation, started, previous_peer, profile_requested)
                else:
                    self.report('AirPods connected · check your audio output')
                return
            def streams_ready(output):
                if not current():
                    return
                try:
                    streams = matching_streams(json.loads(output), pid) if output else []
                except (ValueError, TypeError, AttributeError):
                    streams = []
                if not streams:
                    self.report('AirPods connected · no active audio stream')
                    return
                # Move only the player which triggered this handoff; unrelated streams stay put.
                remaining = len(streams)
                failed = False
                def moved(output):
                    nonlocal remaining, failed
                    remaining -= 1
                    failed |= output is None
                    if not remaining and current():
                        if not failed:
                            self.local_playback = (player, pid, path)
                            if target_index is not None:
                                self._verify_handoff(current, player, pid, target_index, time.monotonic(),
                                                     self.speaker_guard.session, previous_peer)
                        self.report('Could not switch the audio output' if failed else 'Audio is on this computer')
                for stream in streams:
                    self._pactl(['move-sink-input', str(stream['index']), target], moved)
            self._pactl(['--format=json', 'list', 'sink-inputs'], streams_ready)
        self._pactl(['--format=json', 'list', 'sinks'], sinks_ready)
        return GLib.SOURCE_REMOVE

    def _verify_handoff(self, current, player, pid, target_index, started, session, previous_peer):
        # Pulse can acknowledge the move before WirePlumber relinks it.
        if not current() or (session is None and previous_peer is None):
            return GLib.SOURCE_REMOVE
        def checked(output):
            if not current():
                return
            try:
                streams = matching_streams(json.loads(output), pid) if output else []
            except (ValueError, TypeError, AttributeError):
                streams = []
            if streams and all(str(s.get('sink')) == str(target_index) for s in streams):
                if session is not None and self.speaker_guard.session is session:
                    self.speaker_guard.release()
                if previous_peer in self.peers:
                    self._send_activity(player)
                    queued = self.bluetooth.send_routing(relay(previous_peer, {
                        'SmartRoutingKeyShowNearbyUI': True, 'localscore': 301, 'reason': 'hijackv2',
                        'audioRoutingScore': 301, 'audioRoutingSetOwnershipToFalse': True, 'remotescore': 301}))
                    log.log(logging.INFO if queued else logging.WARNING,
                            'Handoff banner request %s', 'queued' if queued else 'could not be queued')
            elif time.monotonic() - started < 3:
                GLib.timeout_add(120, self._verify_handoff, current, player, pid, target_index, started,
                                 session, previous_peer)
        self._pactl(['--format=json', 'list', 'sink-inputs'], checked)
        return GLib.SOURCE_REMOVE

    def _yield_audio(self, release=False):
        if not self.case_closed:
            self.speaker_guard.arm()
        self.generation += 1
        self.protection = self.local_playback = None
        self.claimed = False
        self.awaiting = 0
        self.request = self.transfer = None
        self.deferred_peer = None
        if release and self.bluetooth.ready:
            self.bluetooth.send_routing(RELEASE)
        self.report('Audio is on another device')
        for player, status in self.players.items():
            if status == 'Playing':
                self._call(player, PLAYER, 'Pause', None, lambda _: None)

    def _protect_playback(self, release=False):
        # An ownership request alone does not mean the phone is playing audio.
        # Keep local playback until a streaming/source notification confirms it.
        # Once remote media actually starts, never reclaim it automatically.
        if self.protection:
            self.protection['release'] |= release
            return
        generation, path = self.generation, self.bluetooth.selected
        candidates = {name: (pid, self.player_revisions.get(name, 0))
                      for name, pid in self.player_pids.items() if self._eligible(name, generation)}
        if not candidates:
            self._yield_audio(release)
            return
        check = {'release': release}
        self.protection = check

        def current():
            return (self.protection is check and generation == self.generation
                    and path == self.bluetooth.selected and self.bluetooth.ready
                    and self.enabled and self.active and not self.manual_hold
                    and not self.closed and not self.peer_call)

        def checked(playing):
            self.protection = None
            if any(self.player_revisions.get(name, 0) != revision
                   for name, (_, revision) in candidates.items()):
                return
            if not playing:
                self._yield_audio(check['release'])
                return
            self.local_playback = (*playing, path)
            self._announce()
            self.report('Playing here · waiting for audio on the other device')

        self._playing_on_airpods([(name, pid) for name, (pid, _) in candidates.items()], current, checked)

    def _playing_on_airpods(self, candidates, current, callback):
        def sinks_ready(output):
            if not current():
                return
            try:
                sinks = json.loads(output) if output else []
                target = matching_sink(sinks, self.bluetooth.device_address())
                index = next((s.get('index') for s in sinks if target and s.get('name') == target), None)
            except (ValueError, TypeError, AttributeError):
                index = None
            if index is None:
                callback(None)
                return

            def streams_ready(output):
                if not current():
                    return
                try:
                    streams = json.loads(output) if output else []
                    playing = next(((name, pid) for name, pid in candidates
                                    if self.players.get(name) == 'Playing' and any(
                                        str(item.get('sink')) == str(index) for item in matching_streams(streams, pid))), None)
                except (ValueError, TypeError, AttributeError):
                    playing = None
                callback(playing)
            self._pactl(['--format=json', 'list', 'sink-inputs'], streams_ready)
        self._pactl(['--format=json', 'list', 'sinks'], sinks_ready)

    def packet(self, packet):
        if self.closed or len(packet) < 6 or packet[:4] != HEADER or packet[5] != 0:
            return
        acting = self.enabled and self.active and not self.manual_hold
        adapter = self.bluetooth.local_address()
        if not adapter:
            return
        remote = False
        remote_media = release = manual = False
        if packet[4] == 0x2E and len(packet) >= 9 and packet[6] == 1 and packet[8] <= 16 and len(packet) == 9 + 8 * packet[8]:
            self.peers = {address(packet[i:i+6]): self.peers.get(address(packet[i:i+6])) for i in range(9, len(packet), 8)
                          if packet[i+6] == 2 and address(packet[i:i+6]) != adapter and valid_address(address(packet[i:i+6]))}
            self.peer_streaming = {peer: state for peer, state in self.peer_streaming.items() if peer in self.peers}
            if self.previous_media_peer and self.previous_media_peer[0] not in self.peers:
                self.previous_media_peer = None
            if self.audio_source not in self.peers:
                self.peer_call = False
        elif packet[4] == 0x0E and len(packet) == 13 and packet[12] <= 2:
            source = address(packet[6:12][::-1])
            remote = source != adapter and valid_address(source) and packet[12] in (1, 2)
            remote_media = remote and packet[12] == 2
            if acting and not self.case_closed:
                if remote_media:
                    self.previous_media_peer = (source, float('inf'))
                elif packet[12] == 1:
                    self.previous_media_peer = None
                elif (self.previous_media_peer and self.previous_media_peer[1] == float('inf')
                      and source in (adapter, self.previous_media_peer[0])):
                    # The old source can go idle just before Linux confirms ownership.
                    self.previous_media_peer = (self.previous_media_peer[0], time.monotonic() + 9)
            if packet[12] or source == self.audio_source:
                self.audio_source = source if packet[12] else None
                self.peer_call = remote and packet[12] == 1
            if remote:
                self.peers.setdefault(source, None)
            if acting and source == adapter and packet[12] == 2:
                self.claimed = True
                self._confirmed()
        elif packet[:7] == HEADER + bytes((9,0,6)) and len(packet) == 11 and packet[7] in (0,1) and packet[8:] == bytes(3):
            remote = packet[7] == 0
            if acting and packet[7]:
                self.claimed = True
                self._confirmed()
        elif packet[4] == 0x11 and 16 <= len(packet) <= 4096 and packet[14] == 1 and int.from_bytes(packet[12:14],'little') == len(packet)-14:
            source = address(packet[6:12][::-1])
            try:
                fields = decode_fields(packet[15:])
            except (ValueError, UnicodeError):
                return
            declared = fields.get('btAddress', source)
            if source == adapter or not valid_address(source) or not isinstance(declared, str) or declared.upper() != source:
                return
            self.peers.setdefault(source, None)
            category = fields.get('otherDeviceAudioCategory')
            if type(category) is int:
                self.peers[source] = (category, time.monotonic())
            remote = fields.get('audioRoutingSetOwnershipToFalse') is True
            release = remote
            manual = fields.get('reason') in ('ReverseBannerTapped', 'ManualRoute')
            streaming = fields.get('HostStreamingState', fields.get('hostStreamingState'))
            if streaming in ('YES', 'NO'):
                # iOS can report YES + category 100 for an empty audio route.
                # Only a fresh, non-idle category corroborates actual playback.
                category_state = self.peers.get(source)
                playing = bool(streaming == 'YES' and category_state and category_state[0] > 100
                               and time.monotonic() - category_state[1] < 3)
                self.peer_streaming[source] = (playing, time.monotonic())
            state = self.peer_streaming.get(source)
            remote_media = bool(state and state[0] and time.monotonic() - state[1] < 3)
            if source == self.deferred_peer and remote_media:
                remote = release = True
            elif remote and not remote_media:
                self.deferred_peer = source
        if acting and not self.case_closed and (remote_media or self.peer_call or (remote and manual)):
            self.speaker_guard.arm()
        if self.peer_call:
            self.awaiting = 0
            self.request = self.transfer = None
        if acting and remote and (self.claimed or any(status == 'Playing' for status in self.players.values())) and (self.peer_call or manual or not self.awaiting):
            if self.claimed and not self.peer_call and not manual and not remote_media:
                self._protect_playback(release)
            else:
                # Some handoffs arrive as a streaming relay before a source report.
                if (packet[4] == 0x11 and category == 301 and streaming == 'YES'
                        and not self.peer_call and not self.case_closed and self.audio_source != source):
                    self.previous_media_peer = (source, time.monotonic() + 9)
                self._yield_audio(release)

    def _announce(self):
        if not self.bluetooth.ready or not self.peers or not self.enabled or not self.active:
            return
        candidates = tuple((name, pid) for name, pid in self.player_pids.items()
                           if self.claimed and self._eligible(name, self.generation))
        check = (self.generation, self.bluetooth.selected, candidates, tuple(sorted(self.peers)))
        now = time.monotonic()
        if check == self.announcement_check and now - self.announcement_checked < 2:
            return
        self.announcement_check, self.announcement_checked = check, now
        if not candidates:
            self._send_activity(None)
            return

        def current():
            return (self.announcement_check is check and self.generation == check[0] and self.claimed
                    and self.bluetooth.ready and self.bluetooth.selected == check[1])

        self._playing_on_airpods(candidates, current, lambda pair: self._send_activity(pair[0] if pair else None))

    def _send_activity(self, playing):
        local = self.bluetooth.local_address()
        if not local:
            return
        name = self.bluetooth.local_name()
        now = time.monotonic()
        state = (self.generation, self.bluetooth.selected, local, name, playing, tuple(sorted(self.peers)))
        if state == getattr(self, 'announced_state', None) and now - getattr(self, 'announced_at', 0) < 5:
            return
        self.announced_at, self.announced_state = now, state
        for peer in tuple(self.peers)[:16]:
            self.bluetooth.send_routing(relay(peer, {'playingApp': playing or 'NA',
                'hostStreamingState': 'YES' if playing else 'NO', 'btAddress': local,
                'btName': name, 'otherDeviceAudioCategory': 301 if playing else 100}))

    def close(self):
        self.closed = True
        self.set_active(False)
        for process in tuple(self.processes):
            process.force_exit()
