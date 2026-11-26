from pathlib import Path
import time
import tempfile
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")

from gi.repository import Gdk, GLib, Gtk

from stemlight.protocol import Mode, Part, Proximity, Telemetry
from stemlight.bluetooth import Device
from stemlight.scene import Motion
from stemlight.ui import Application, Panel, load_style


class MotionTests(unittest.TestCase):
    def test_reversal_starts_from_the_rendered_position(self):
        motion = Motion(0, 0)
        motion.move(1, 1, 0.6)
        middle = motion.sample(1.25)
        self.assertTrue(0 < middle < 1)
        motion.move(0, 1.25, 0.4)
        self.assertEqual(motion.sample(1.25), middle)
        self.assertEqual(motion.sample(2), 0)


@unittest.skipUnless(Gtk.init_check()[0], "GTK display unavailable")
class PreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        load_style()

    def setUp(self):
        self.config_dir = tempfile.TemporaryDirectory()
        self.config_patch = patch('stemlight.routing.GLib.get_user_config_dir', return_value=self.config_dir.name)
        self.config_patch.start()
        self.panel = Panel(True)
        self.window = Gtk.OffscreenWindow()
        self.window.set_size_request(720, 760)
        self.window.add(self.panel.root)
        self.window.show_all()
        self._pump(0.08)

    def tearDown(self):
        self.panel.close()
        self.window.destroy()
        self.config_patch.stop()
        self.config_dir.cleanup()

    @staticmethod
    def _pump(seconds):
        context = GLib.MainContext.default()
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            time.sleep(0.005)

    def test_left_right_and_lid_have_independent_targets(self):
        panel = self.panel
        scene = panel.scene
        panel.right_ring.on_activate()  # right returns to the case
        self.assertEqual((scene.left.target, scene.right.target, scene.lid.target), (0, 0, 1))
        panel.left_ring.on_activate()
        self.assertEqual((scene.left.target, scene.right.target, scene.lid.target), (1, 0, 1))
        left = scene.left
        self.assertTrue(0 < left.sample(left.starts + left.duration / 2) < 1)
        self.assertEqual(scene.right.target, 0)
        panel.case_ring.on_activate()
        self.assertEqual((scene.left.target, scene.right.target, scene.lid.target), (1, 0, 0))
        self._pump(0.95)
        self.assertIsNone(scene.tick)
        self.assertEqual(scene.lid.sample(scene._time()), 0)
        panel.right_ring.on_activate()
        self.assertEqual((scene.left.target, scene.right.target, scene.lid.target), (1, 1, 1))
        panel.set_demo(False)
        self.assertIsNone(panel.left_ring.on_activate)
        self.assertFalse(panel.batteries.interactive)

    def test_verified_live_case_closes_smoothly_without_moving_removed_earbuds(self):
        panel = self.panel
        panel.demo = False
        panel.control = 'ready'
        panel.selected = Device('/paired', 'AirPods', 'AA:BB:CC:DD:EE:FF', '/adapter', True)
        panel.scene.pose(True, False, False, animate=False)
        panel._advertisement('/paired', Proximity(False, False, Telemetry()))
        self.assertEqual((panel.scene.lid.target, panel.scene.left.target, panel.scene.right.target), (0, 1, 1))
        lid = panel.scene.lid
        # The close is animated (not snapped), whatever the test machine's frame rate.
        self.assertGreater(lid.duration, .3)
        self.assertTrue(0 < lid.sample(lid.starts + lid.duration / 2) < 1)
        self._pump(.8)
        self.assertEqual(panel.scene.keys[0], ('case', 0))

    def test_closing_broadcast_after_control_disconnect_is_not_dropped(self):
        panel = self.panel
        panel.demo = False
        panel.selected = Device('/paired', 'AirPods', 'AA:BB:CC:DD:EE:FF', '/adapter', True)
        panel.scene.pose(True, False, True, animate=False)
        panel._control('closed', None)
        panel._advertisement('/paired', Proximity(False, False, Telemetry()))
        self.assertEqual(panel.scene.lid.target, 0)
        self.assertEqual((panel.scene.left.target, panel.scene.right.target), (1, 0))

    def test_unknown_verified_lid_after_disconnect_does_not_invent_an_open_event(self):
        panel = self.panel
        panel.demo = False
        panel.selected = Device('/paired', 'AirPods', 'AA:BB:CC:DD:EE:FF', '/adapter', True)
        panel.scene.pose(False, False, False, animate=False)
        panel._control('closed', None)
        panel._advertisement('/paired', Proximity(None, False, Telemetry()))
        self.assertEqual(panel.scene.lid.target, 0)
        self.assertEqual((panel.scene.left.target, panel.scene.right.target), (1, 1))
        self.assertIsNone(panel.near)

    def test_verified_broadcast_expiry_does_not_return_removed_earbuds(self):
        panel = self.panel
        panel.demo = False
        panel.selected = Device('/paired', 'AirPods', 'AA:BB:CC:DD:EE:FF', '/adapter', True)
        panel.scene.pose(True, False, True, animate=False)
        panel._control('closed', None)
        panel._advertisement('/paired', Proximity(False, False, Telemetry()))
        GLib.source_remove(panel.near_timeout)
        panel._expire_near()
        self.assertEqual(panel.scene.lid.target, 0)
        self.assertEqual((panel.scene.left.target, panel.scene.right.target), (1, 0))

    def test_unverified_neighbor_cannot_close_connected_airpods(self):
        panel = self.panel
        panel.demo = False
        panel.control = 'ready'
        panel.selected = Device('/paired', 'AirPods', 'AA:BB:CC:DD:EE:FF', '/adapter', True)
        panel.scene.pose(True, False, False, animate=False)
        panel._advertisement('/neighbor', Proximity(False, False, Telemetry()))
        self.assertEqual(panel.scene.lid.target, 1)

    def test_control_only_reconnect_keeps_audio_optional_and_disconnect_available(self):
        panel = self.panel
        panel.demo = False
        panel.control = 'ready'
        panel.powered = True
        panel.selected = Device('/paired', 'AirPods', 'AA:BB:CC:DD:EE:FF', '/adapter', False)
        panel._render()
        self.assertTrue(panel.audio_button.get_visible())
        self.assertEqual(panel.connect_title.get_text(), 'Disconnect')
        panel.backend.connect_audio = Mock(side_effect=lambda _, done: done(None))
        panel.audio_button.clicked()
        self.assertEqual(panel.backend.connect_audio.call_args.args[0], '/paired')
        panel.selected = replace(panel.selected, connected=True, audio_connected=True)
        panel._render()
        self.assertFalse(panel.audio_button.get_visible())

    def test_selector_commits_only_the_final_drag_position(self):
        bar = self.panel.mode_bar
        bar._press(bar, SimpleNamespace(button=1))
        bar.set_value(2)
        bar.set_value(1)
        self._pump(0.18)
        self.assertEqual(self.panel.demo_telemetry.mode, Mode.CANCEL)
        bar._release(bar, None)
        self._pump(0.08)
        self.assertEqual(self.panel.demo_telemetry.mode, Mode.TRANSPARENT)
        bar.set_value(2)
        self._pump(0.18)
        self.assertEqual(self.panel.demo_telemetry.mode, Mode.ADAPTIVE)

    def test_resizing_keeps_the_product_and_mode_and_clamps_the_controls(self):
        panel = self.panel
        panel.scene.pose(False, False, True, animate=False)
        panel.mode_bar.select(Mode.ADAPTIVE)
        for width in (980, 380, 980):
            self.window.set_size_request(width, 760)
            self._pump(.12)
            expected = max(300, min(520, panel.layout_width - 32))
            self.assertEqual(panel.controls.get_size_request().width, expected)
            self.assertLessEqual(expected, panel.layout_width - 32)
            self.assertEqual(panel.scene.lid.target, 0)
            self.assertEqual((panel.scene.left.target, panel.scene.right.target), (1, 0))
            self.assertEqual(panel.demo_telemetry.mode, Mode.ADAPTIVE)

    def test_keyboard_moves_the_selection_and_sends_once_it_settles(self):
        bar = self.panel.mode_bar
        self.assertTrue(bar._key(bar, SimpleNamespace(keyval=Gdk.KEY_Home)))
        self._pump(.2)
        self.assertEqual(self.panel.demo_telemetry.mode, Mode.OFF)
        bar._key(bar, SimpleNamespace(keyval=Gdk.KEY_Right))
        self._pump(.2)
        self.assertEqual(self.panel.demo_telemetry.mode, Mode.TRANSPARENT)
        self.assertFalse(bar._key(bar, SimpleNamespace(keyval=Gdk.KEY_a)))

    def test_levels_are_etched_in_and_cleared_when_unknown(self):
        panel = self.panel
        gauge, slot = panel.left_ring, panel.batteries.slots['case-left']
        self.assertTrue(slot.active)  # the left earbud rests in the case
        gauge.update(replace(panel.demo_telemetry.left, level=52, charging=False), approximate=True)
        self.assertEqual(gauge.text, '≈52%')
        self.assertIn('≈52', slot.markup)
        self.assertLess(slot.etch.value, 1)  # the laser re-cuts the new figure
        self._pump(1.4)
        self.assertEqual(slot.etch.value, 1)
        self.assertIsNone(panel.batteries.tick)
        gauge.update(replace(panel.demo_telemetry.left, level=9, charging=False))
        self.assertTrue(gauge.low)
        gauge.update(replace(panel.demo_telemetry.left, level=None))
        self.assertEqual(gauge.text, '—')
        self.assertFalse(slot.active)
        self.assertIn('Left earbud —', panel.batteries.get_accessible().get_name())

    def test_levels_move_from_the_case_to_the_stem_with_the_earbud(self):
        panel = self.panel
        slots = panel.batteries.slots
        panel.demo_pose = [True, True, True]
        panel.scene.pose(True, True, True, animate=False)
        panel.batteries.refresh()
        self.assertTrue(slots['case-left'].active and slots['case-right'].active)
        self.assertFalse(slots['stem-left'].active)
        panel.left_ring.on_activate()  # take the left earbud out
        self._pump(2.4)
        geometry = panel.scene.geometry()
        self.assertEqual((geometry['left_out'], geometry['right_out']), (1, 0))
        self.assertFalse(slots['case-left'].active)
        self.assertTrue(slots['stem-left'].active)
        self.assertEqual(slots['stem-left'].etch.value, 1)
        self.assertTrue(slots['case-right'].active)

    def test_preview_clicks_on_the_product_move_the_parts(self):
        panel, scene = self.panel, self.panel.scene
        scene.pose(True, True, True, animate=False)
        panel.demo_pose = [True, True, True]
        case, _, _ = scene.geometry()['transforms']
        scale, tx, ty = case
        def click(x, y):
            return panel.batteries._released(panel.batteries, SimpleNamespace(button=1, x=tx + x * scale, y=ty + y * scale))
        self.assertTrue(click(260, 600))  # left side of the case
        self.assertEqual(scene.left.target, 1)
        self._pump(1.2)
        case, left, _ = scene.geometry()['transforms']
        s, lx, ly = left
        self.assertTrue(panel.batteries._released(panel.batteries,
                        SimpleNamespace(button=1, x=lx + 233 * s, y=ly + 300 * s)))  # the pod itself
        self.assertEqual(scene.left.target, 0)

    def test_mode_change_tints_the_stage_without_moving_the_product(self):
        scene = self.panel.scene
        self._pump(.1)
        before = (list(scene.keys), list(scene.geometry_keys))
        tint = self.panel.glow.color_to
        self.panel.mode_bar.select(Mode.TRANSPARENT)
        self._pump(.2)
        self.assertEqual(before, (list(scene.keys), list(scene.geometry_keys)))
        self.assertNotEqual(self.panel.glow.color_to, tint)

    def test_preview_saves_switch_preference_without_starting_real_routing(self):
        self.panel.routing_switch.set_active(True)
        self.assertTrue(self.panel.routing.enabled)
        self.assertFalse(self.panel.routing.active)
        self.assertFalse(self.panel.routing.timer)
        self.assertFalse(self.panel.routing_setup.get_visible())

    def test_missing_multipoint_setup_has_a_visible_label_and_does_not_start_routing(self):
        self.panel.demo = False
        self.panel.multipoint_ready = False
        self.panel.routing_switch.set_active(True)
        self.assertTrue(self.panel.routing_setup.get_visible())
        self.assertTrue(self.panel.routing_setup.get_child().get_visible())
        self.assertFalse(self.panel.routing.active)

    def _live_mode_panel(self):
        panel = self.panel
        panel.demo = False
        panel.control = 'ready'
        panel.telemetry = replace(panel.demo_telemetry, mode=Mode.CANCEL)
        sender = patch.object(panel.backend, 'send_mode', return_value=True).start()
        refresh = patch.object(panel.backend, 'refresh_notifications', return_value=True).start()
        self.addCleanup(patch.stopall)
        panel._render()
        return panel, sender, refresh

    def _expire_mode(self):
        panel = self.panel
        if panel.mode_timeout:
            GLib.source_remove(panel.mode_timeout)
            panel.mode_timeout = 0
        panel._mode_expired()

    def test_live_mode_remains_draggable_while_waiting_and_latest_selection_wins(self):
        panel, send, _ = self._live_mode_panel()
        panel._set_mode(Mode.TRANSPARENT)
        self.assertTrue(panel.mode_bar.get_sensitive())
        panel._set_mode(Mode.ADAPTIVE)
        panel._control('mode', Mode.TRANSPARENT)
        self.assertEqual(panel.pending_mode, Mode.ADAPTIVE)
        self.assertEqual(panel.mode_bar.target_value, panel.mode_bar.modes.index(Mode.ADAPTIVE))
        panel._control('mode', Mode.ADAPTIVE)
        self.assertIsNone(panel.pending_mode)
        self.assertEqual(panel.telemetry.mode, Mode.ADAPTIVE)
        self.assertFalse(panel.mode_timeout)
        self.assertEqual([call.args[0] for call in send.call_args_list], [Mode.TRANSPARENT, Mode.ADAPTIVE])

    def test_missing_confirmation_retries_then_keeps_the_unconfirmed_selection(self):
        panel, send, refresh = self._live_mode_panel()
        panel._set_mode(Mode.TRANSPARENT)
        for _ in range(3):
            self._expire_mode()
        self.assertEqual(send.call_count, 3)
        self.assertEqual(refresh.call_count, 2)
        self.assertTrue(panel.mode_failed)
        self.assertTrue(panel.mode_retry.get_visible())
        self.assertTrue(panel.toast.get_reveal_child())
        self.assertEqual(panel.toast_label.get_text(), 'Transparency not confirmed')
        self.assertLess(panel.mode_bar.shake.value, 1)
        self.assertTrue(panel.mode_bar.get_sensitive())
        self.assertEqual(panel.pending_mode, Mode.TRANSPARENT)
        self.assertEqual(panel.telemetry.mode, Mode.CANCEL)
        self.assertEqual(panel.mode_bar.target_value, panel.mode_bar.modes.index(Mode.TRANSPARENT))
        panel._control('mode', Mode.TRANSPARENT)
        self.assertIsNone(panel.pending_mode)
        self.assertFalse(panel.mode_retry.get_visible())

    def test_cached_telemetry_cannot_confirm_a_new_mode_request(self):
        panel, _, _ = self._live_mode_panel()
        panel._set_mode(Mode.TRANSPARENT)
        panel._set_mode(Mode.CANCEL)
        panel._control('telemetry', panel.telemetry)
        self.assertEqual(panel.pending_mode, Mode.CANCEL)
        panel._control('mode', Mode.CANCEL)
        self.assertIsNone(panel.pending_mode)

    def test_selection_glides_and_a_new_selection_continues_from_the_visible_position(self):
        bar = self.panel.mode_bar
        with patch.object(bar, 'on_mode', wraps=bar.on_mode) as send:
            bar.select(Mode.OFF)
            self.assertEqual(bar.target_value, 0)
            self.assertEqual(bar.get_value(), 3)
            self._pump(.12)
            middle = bar.get_value()
            self.assertTrue(0 < middle < 3)
            bar.select(Mode.TRANSPARENT)
            self.assertEqual(bar.get_value(), middle)
            self.assertEqual(bar.target_value, 1)
            self._pump(.6)
            self.assertEqual(bar.get_value(), 1)
            self.assertIsNone(bar.tick)
            self.assertEqual([c.args[0] for c in send.call_args_list], [Mode.OFF, Mode.TRANSPARENT])

    def test_drag_tracks_fractional_positions_and_sends_only_the_released_stop(self):
        bar = self.panel.mode_bar
        width = bar.get_allocated_width()
        segment = (width - 8) / 4
        with patch.object(bar, 'on_mode', wraps=bar.on_mode) as send:
            bar._press(bar, SimpleNamespace(button=1, x=4 + segment * 3.5))
            bar._motion(bar, SimpleNamespace(x=4 + segment * 1.85))
            self.assertAlmostEqual(bar.get_value(), 1.35, places=2)
            self._pump(.15)
            send.assert_not_called()
            bar._release(bar, None)
            self._pump(.6)
            send.assert_called_once_with(Mode.TRANSPARENT)
            self.assertEqual(bar.get_value(), 1)

    def test_rapid_keyboard_steps_send_only_the_final_mode(self):
        bar = self.panel.mode_bar
        with patch.object(bar, 'on_mode', wraps=bar.on_mode) as send:
            bar._key(bar, SimpleNamespace(keyval=Gdk.KEY_Left))
            bar._key(bar, SimpleNamespace(keyval=Gdk.KEY_Left))
            self._pump(.6)
            send.assert_called_once_with(Mode.TRANSPARENT)
            self.assertEqual(bar.get_value(), 1)

    def test_animations_stop_once_nothing_charges(self):
        panel = self.panel
        panel.mode_bar.select(Mode.OFF)
        for gauge in panel.battery_rows:
            gauge.update(replace(Part(50), charging=False))
        self._pump(1.6)
        for widget in (panel.mode_bar, panel.glow, panel.batteries):
            self.assertIsNone(widget.tick, widget)
        self.assertFalse(panel.batteries.breathing())

    def test_charging_glow_breathes_only_while_charging_and_visible(self):
        panel = self.panel
        for gauge in panel.battery_rows:
            gauge.update(Part(57, False, False))
        self._pump(1.6)
        self.assertFalse(panel.batteries.breathing())
        panel.case_ring.update(Part(57, True, None))
        self.assertTrue(panel.batteries.breathing())
        self._pump(1.0)
        self.assertEqual(panel.case_ring.glow.value, 1)
        self.assertIsNone(panel.batteries.tick)  # breathing uses a slow timer, not every frame
        self.window.hide()
        self.assertFalse(panel.batteries.breathing())
        self.window.show()
        self._pump(.1)
        self.assertTrue(panel.batteries.breathing())
        panel.case_ring.update(Part(57, False, None))
        self.assertFalse(panel.batteries.breathing())
        with patch.object(panel.batteries, 'animating', return_value=False):
            panel.case_ring.update(Part(57, True, None))
            self.assertFalse(panel.batteries.breathing())

    def test_messages_appear_only_when_they_need_attention(self):
        panel = self.panel
        self.assertFalse(panel.toast.get_reveal_child())
        panel.demo = False
        panel.available, panel.powered = True, False
        panel._render()
        self.assertTrue(panel.toast.get_reveal_child())
        self.assertEqual(panel.toast_label.get_text(), 'Bluetooth is off')
        panel._dismiss_toast(None)
        panel._render()
        self.assertFalse(panel.toast.get_reveal_child())
        panel.powered = True
        panel.selected = Device('/paired', 'AirPods', 'AA:BB:CC:DD:EE:FF', '/adapter', True, True)
        panel.control = 'ready'
        panel._render()
        self.assertFalse(panel.toast.get_reveal_child())
        self.assertEqual(panel.header.get_subtitle(), 'Connected')

    def test_case_moves_aside_and_the_seated_pod_stays_with_it(self):
        scene = self.panel.scene
        scene.pose(True, True, True, animate=False)
        centered = scene.geometry_keys[0]
        scene.pose(True, True, False, animate=False)
        self.assertLess(scene.geometry_keys[0][0], centered[0])
        self.assertEqual(scene.geometry_keys[0], scene.geometry_keys[1])
        self.assertGreater(scene.geometry_keys[2][0], centered[0] * .208)
        scene.pose(True, True, True, animate=False)
        self.assertEqual(scene.geometry_keys[0], centered)

    def test_background_switch_creates_and_removes_the_login_item(self):
        item = Path(self.config_dir.name) / 'autostart/io.github.seriousopponent.Stemlight.desktop'
        self.assertFalse(self.panel.background_switch.get_active())
        self.panel.background_switch.set_active(True)
        self.assertIn('--background', item.read_text())
        self.assertIn('Starts at login', self.panel.background_hint.get_text())
        self.panel.background_switch.set_active(False)
        self.assertFalse(item.exists())
        self.assertFalse(self.panel.background_hint.get_visible())

    def test_login_item_from_the_former_name_carries_over(self):
        from stemlight import desktop
        folder = Path(self.config_dir.name) / 'autostart'
        folder.mkdir(exist_ok=True)
        old = folder / 'io.github.seriousopponent.LinuxPods.desktop'
        old.write_text('[Desktop Entry]\n')
        desktop.migrate_login_item()
        self.assertFalse(old.exists())
        self.assertTrue(desktop.runs_in_background())
        self.assertIn('--background', desktop.autostart_file().read_text())

    def test_low_earbud_battery_sends_one_desktop_notification(self):
        application = Mock()
        self.panel.demo = False
        with patch('stemlight.ui.Gio.Application.get_default', return_value=application):
            for level in (21, 19, 17):
                self.panel._control('telemetry', Telemetry(Part(level, False, False), Part(70, False, False)))
        application.send_notification.assert_called_once()
        identifier, notification = application.send_notification.call_args.args
        self.assertEqual(identifier, 'low-battery')


@unittest.skipUnless(Gtk.init_check()[0], "GTK display unavailable")
class BackgroundLifecycleTests(unittest.TestCase):
    def test_closing_hides_and_holds_only_when_running_in_background(self):
        application = Application()
        application.panel = object()
        window = Mock()
        with patch('stemlight.ui.desktop.runs_in_background', return_value=False):
            self.assertFalse(application._delete(window, None))
        window.hide.assert_not_called()
        with patch('stemlight.ui.desktop.runs_in_background', return_value=True), \
             patch.object(application, 'hold') as hold:
            self.assertTrue(application._delete(window, None))
            self.assertTrue(application._delete(window, None))
        window.hide.assert_called()
        hold.assert_called_once()
        self.assertTrue(application.held)
