import json
import os
import subprocess
import tempfile
import time
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

from gi.repository import Gio, GLib

from airpods_panel.speaker_guard import SpeakerGuard, is_speaker


class SpeakerGuardTests(unittest.TestCase):
    def test_only_a_builtin_speaker_route_is_guarded(self):
        sink = {'name': 'alsa_output.internal', 'properties': {'device.profile.name': 'Speaker'}}
        self.assertTrue(is_speaker(sink))
        for port in ('analog-output-headphones', '[Out] HDMI1', 'lineout'):
            self.assertFalse(is_speaker(dict(sink, active_port=port)))
        self.assertTrue(is_speaker(dict(sink, active_port={'name': 'analog-output-speaker'})))
        self.assertFalse(is_speaker(dict(sink, name='bluez_output.headphones')))
        self.assertFalse(is_speaker(dict(sink, properties={'device.bus': 'usb'}, active_port='speaker')))

    def test_late_discovery_after_release_cannot_reinstall_the_filter(self):
        callbacks = []
        guard = SpeakerGuard(lambda _, cb: callbacks.append(cb), Mock())
        with patch.object(guard, '_attach') as attach:
            guard.arm()
            guard.release()
            callbacks.pop()('[{"name":"alsa_output.internal","active_port":"speaker","index":8}]')
            attach.assert_not_called()


    def test_sink_events_trigger_a_refresh_and_a_closed_monitor_falls_back_to_polling(self):
        reads = []
        guard = SpeakerGuard(lambda args, callback: reads.append(args) or callback('[]'), Mock())
        real = Gio.Subprocess.new
        events = "Event 'change' on sink-input #9\nEvent 'change' on sink #3\nEvent 'new' on sink #4\n"
        with patch('airpods_panel.speaker_guard.Gio.Subprocess.new',
                   side_effect=lambda argv, flags: real(['printf', events], flags)):
            guard.arm()
        self.assertEqual(len(reads), 1)
        self.assertFalse(guard.watch)
        end = time.monotonic() + 2
        while time.monotonic() < end and not guard.watch:
            GLib.MainContext.default().iteration(False)
            time.sleep(.005)
        try:
            # Two sink events, debounced into one read, then EOF re-reads and polls.
            self.assertTrue(guard.watch)
            self.assertIsNone(guard.monitor)
            self.assertGreaterEqual(len(reads), 2)
        finally:
            guard.release()
        self.assertFalse(guard.watch or guard.debounce or guard.expiry)

@unittest.skipUnless(os.environ.get('FREEPODS_TEST_PIPEWIRE') == '1', 'Requires a live WirePlumber 0.5 graph')
class PipeWireHandoffTest(unittest.TestCase):
    def test_first_pcm_reaches_only_the_waiting_sink_then_the_headphones(self):
        # All recording and playback in this test explicitly target private virtual nodes.
        prefix = f'freepods_qa_{os.getpid()}'
        speaker, headphones = prefix + '_speaker', prefix + '_headphones'

        def pactl(*args):
            return json.loads(subprocess.check_output(['pactl', '-f', 'json', *args], stderr=subprocess.DEVNULL))

        def until(check):
            end = time.monotonic() + 3
            while time.monotonic() < end:
                while GLib.MainContext.default().pending():
                    GLib.MainContext.default().iteration(False)
                result = check()
                if result:
                    return result
                time.sleep(.02)
            self.fail('Timed out waiting for virtual audio routing')

        def stop(process):
            if process.poll() is None:
                process.terminate()
            process.wait(3)

        with ExitStack() as stack:
            for name in (speaker, headphones):
                props = {'factory.name': 'support.null-audio-sink', 'media.class': 'Audio/Sink',
                         'node.name': name, 'object.linger': False, 'priority.session': 1, 'audio.position': 'FL,FR'}
                proc = subprocess.Popen(['setpriv', '--pdeathsig', 'TERM', 'pw-cli', '-m', 'create-node',
                                         'adapter', json.dumps(props)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                stack.callback(stop, proc)

            def sink_index(name):
                return next((s['index'] for s in pactl('list', 'sinks') if s['name'] == name), None)

            original = until(lambda: sink_index(speaker))
            final = until(lambda: sink_index(headphones))
            guard = SpeakerGuard(Mock(), self.fail)
            stack.callback(guard.release)
            guard._attach(speaker, original)
            waiting = until(lambda: sink_index(f'freepods.handoff.{original}'))

            recordings = {}
            for name in (speaker, headphones, f'freepods.handoff.{original}'):
                recording = stack.enter_context(tempfile.TemporaryFile())
                recordings[name] = recording
                # A Pulse monitor of a smart-filtered sink follows the filter.
                # Link these recorders directly to the three virtual nodes'
                # monitor ports so the speaker measurement is independent.
                recorder = prefix + '_rec_' + str(len(recordings))
                monitor = subprocess.Popen(['pw-record', '--target=0', '--raw', '--format=s16',
                                            '--rate=48000', '--channels=2', '--latency=20ms',
                                            '-P', json.dumps({'node.name': recorder, 'node.autoconnect': False}),
                                            '-'], stdout=recording, stderr=subprocess.DEVNULL)
                stack.callback(stop, monitor)
                until(lambda: recorder + ':input_FL' in subprocess.check_output(['pw-link', '-i'], text=True))
                for channel in ('FL', 'FR'):
                    subprocess.run(['pw-link', name + ':monitor_' + channel, recorder + ':input_' + channel],
                                   check=True, stderr=subprocess.PIPE)

            pcm = stack.enter_context(tempfile.TemporaryFile())
            pcm.write(b'\x00\x04\x00\x04\x00\xfc\x00\xfc' * (48000 * 5 // 2))
            pcm.seek(0)
            stream = subprocess.Popen(['pacat', '--playback', '--raw', '--format=s16le', '--rate=48000',
                                       '--channels=2', '--latency-msec=30', '--client-name=' + prefix,
                                       '--device=' + speaker], stdin=pcm, stderr=subprocess.DEVNULL)
            stack.callback(stop, stream)

            def routed(index):
                return next((s['index'] for s in pactl('list', 'sink-inputs') if s['sink'] == index
                             and s['properties'].get('application.name') == prefix), None)

            stream_id = until(lambda: routed(waiting))
            def has_signal(name):
                fd = recordings[name].fileno()
                return any(os.pread(fd, os.fstat(fd).st_size, 0))
            until(lambda: has_signal(f'freepods.handoff.{original}'))
            subprocess.run(['pactl', 'move-sink-input', str(stream_id), headphones], check=True)
            until(lambda: routed(final))
            until(lambda: has_signal(headphones))
            # Drop the guard with the stream still playing, as in a real handoff.
            guard.release()
            until(lambda: sink_index(f'freepods.handoff.{original}') is None)
            self.assertTrue(routed(final))
            self.assertGreater(os.fstat(recordings[speaker].fileno()).st_size, 0)
            self.assertFalse(has_signal(speaker))
