"""Park playback aimed at the built-in speaker while another device has the buds."""

import json
import logging
import time

from gi.repository import Gio, GLib


log = logging.getLogger('stemlight.speaker')


def is_speaker(sink):
    props = sink.get('properties', {})
    if not sink.get('name', '').startswith('alsa_output.') or props.get('device.bus') == 'usb':
        return False
    port = sink.get('active_port')
    if isinstance(port, dict):
        port = port.get('name')
    if port:
        return 'speaker' in port.lower()
    return 'speaker' in (props.get('device.profile.name', '') + ' ' + props.get('node.nick', '')).lower()


class SpeakerGuard:
    def __init__(self, pactl, report):
        self.pactl = pactl
        self.report = report
        self.filters = {}
        self.watch = 0
        self.expiry = 0
        self.debounce = 0
        self.monitor = None
        self.monitor_cancel = None
        self.disconnected_at = None
        self.session = None
        self.reading = False
        self.warned = False

    def arm(self):
        self.disconnected_at = None
        if self.session is not None:
            return
        self.session = object()
        self.warned = False
        self._monitor(self.session)
        self._refresh()

    def _monitor(self, session):
        # React to sink changes instead of listing sinks every few seconds.
        try:
            process = Gio.Subprocess.new(['pactl', 'subscribe'],
                                         Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE)
        except GLib.Error:
            log.info('pactl subscribe unavailable; polling sinks instead')
            self._poll_fallback()
            return
        cancel = Gio.Cancellable()
        self.monitor, self.monitor_cancel = process, cancel
        stream = Gio.DataInputStream.new(process.get_stdout_pipe())

        def line_ready(source, result):
            try:
                line, _ = source.read_line_finish_utf8(result)
            except GLib.Error:
                line = None
            if self.session is not session or cancel.is_cancelled():
                return
            if line is None:
                # The sound server restarted or pactl exited. Keep protecting.
                log.info('Sink monitor exited; polling sinks instead')
                self.monitor = self.monitor_cancel = None
                self._poll_fallback()
                self._refresh()
                return
            if ' on sink #' in line or ' on server' in line:
                self._refresh_soon()
            source.read_line_async(GLib.PRIORITY_DEFAULT, cancel, line_ready)
        stream.read_line_async(GLib.PRIORITY_DEFAULT, cancel, line_ready)

    def _poll_fallback(self):
        if not self.watch:
            self.watch = GLib.timeout_add_seconds(3, self._refresh)

    def _refresh_soon(self):
        # One sink change produces several events; read the graph once.
        if not self.debounce:
            def run():
                self.debounce = 0
                self._refresh()
                return GLib.SOURCE_REMOVE
            self.debounce = GLib.timeout_add(150, run)

    def _refresh(self):
        if self.reading:
            return GLib.SOURCE_CONTINUE
        session = self.session
        self.reading = True

        def received(output):
            if self.session is not session:
                return
            self.reading = False
            try:
                sinks = json.loads(output)
                speakers = {s['name']: s['index'] for s in sinks if is_speaker(s)}
                parked_names = {f'stemlight.handoff.{index}' for index in speakers.values()}
                playing = any(s.get('name') in parked_names and s.get('state') == 'RUNNING' for s in sinks)
            except (ValueError, TypeError, KeyError):
                return
            if self.disconnected_at is not None and time.monotonic() - self.disconnected_at >= 45 and not playing:
                self.release()
                return
            for name in self.filters.keys() - speakers.keys():
                self.filters.pop(name).force_exit()
            for name, index in speakers.items():
                if name not in self.filters:
                    self._attach(name, index)

        self.pactl(['--format=json', 'list', 'sinks'], received)
        return GLib.SOURCE_CONTINUE

    def _attach(self, name, index):
        # A smart filter is selected by WirePlumber before the first graph
        # link. Its input has no playback port leading to the real speaker.
        group = f'stemlight.handoff.{index}'
        props = {'factory.name': 'support.null-audio-sink', 'media.class': 'Audio/Sink',
                 'node.name': group, 'node.description': 'Stemlight · Waiting for AirPods',
                 'node.link-group': group, 'filter.smart': True,
                 'filter.smart.target': json.dumps({'node.name': name}),
                 'priority.session': 1, 'node.virtual': True, 'object.linger': False,
                 'audio.position': 'FL,FR'}
        try:
            process = Gio.Subprocess.new(
                ['setpriv', '--pdeathsig', 'TERM', 'pw-cli', '-m', 'create-node', 'adapter', json.dumps(props)],
                Gio.SubprocessFlags.STDOUT_SILENCE | Gio.SubprocessFlags.STDERR_SILENCE)
        except GLib.Error:
            self._unavailable()
            return
        log.info('Parking speaker output %s while another device has the AirPods', name)
        self.filters[name] = process

        def finished(child, result):
            child.wait_finish(result)
            if self.filters.get(name) is child:
                del self.filters[name]
                self._unavailable()
        process.wait_async(None, finished)

    def _unavailable(self):
        if not self.warned:
            log.warning('Speaker protection unavailable')
            self.warned = True
            self.report('Speaker protection unavailable · check PipeWire and WirePlumber')

    def link_lost(self):
        # The AAP channel can drop independently of audio ownership. Give the
        # same device time to reconnect before restoring normal speaker use.
        if self.session is not None and self.disconnected_at is None:
            self.disconnected_at = time.monotonic()
            if not self.expiry:
                self.expiry = GLib.timeout_add_seconds(5, self._check_expiry)

    def _check_expiry(self):
        if self.session is None or self.disconnected_at is None:
            self.expiry = 0
            return GLib.SOURCE_REMOVE
        if time.monotonic() - self.disconnected_at >= 45:
            self._refresh()
        return GLib.SOURCE_CONTINUE

    def release(self):
        self.session = None
        self.disconnected_at = None
        self.reading = False
        for name in ('watch', 'expiry', 'debounce'):
            if getattr(self, name):
                GLib.source_remove(getattr(self, name))
                setattr(self, name, 0)
        if self.monitor_cancel:
            self.monitor_cancel.cancel()
        if self.monitor:
            self.monitor.force_exit()
        self.monitor = self.monitor_cancel = None
        filters, self.filters = self.filters, {}
        for process in filters.values():
            process.force_exit()
