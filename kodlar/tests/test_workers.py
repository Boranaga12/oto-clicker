from __future__ import annotations

import threading
import time
import unittest
from unittest.mock import Mock, patch

from pynput.mouse import Button

from kodlar.models import KeyConfig
from kodlar.workers import KeyClickerWorker, StepResult


class WorkerTests(unittest.TestCase):
    def test_group_click_is_not_cancelled_by_hover_color_and_runs_once(self):
        worker, engine = self.worker(screen_mode=True, target_color='#ffffff', click_x=100, click_y=200)
        worker.grouped = True
        worker.wait = Mock(return_value=False)
        engine.mouse.position = (10, 20)
        pixels = Mock()
        pixels.get.side_effect = ['#000000', '#ffffff']
        with patch('kodlar.workers.PixelSampler') as sampler:
            sampler.return_value.__enter__.return_value = pixels
            self.assertEqual(worker.press_once(threading.Event()), StepResult.SENT)
        engine.mouse.press.assert_called_once_with(Button.left)
        engine.mouse.release.assert_called_once_with(Button.left)
        self.assertEqual(pixels.get.call_count, 1)
        self.assertEqual(engine.mouse.position, (10, 20))
        engine.macro_input_sent.assert_called_once_with(worker.config)
        self.assertIn(unittest.mock.call(.08), worker.wait.call_args_list)

    def test_group_cancel_during_cursor_settle_never_presses_the_button(self):
        worker, engine = self.worker(click_x=100, click_y=200)
        worker.grouped = True
        cancel = threading.Event()
        worker.wait = lambda _seconds: cancel.set() or False
        self.assertEqual(worker.press_once(cancel), StepResult.CANCELLED)
        engine.mouse.press.assert_not_called()
        engine.macro_input_sent.assert_not_called()

    def worker(self, **settings):
        config = KeyConfig('sol klik', 0, 0, **settings)
        engine = Mock()
        engine.writing_gate = None
        engine.enabled_event = threading.Event()
        engine.enabled_event.set()
        engine.input_lock = threading.RLock()
        engine.held_inputs = set()
        engine.input_session = 1
        engine.hold_target = None
        engine.is_toggle_macro.return_value = False
        engine.mute_all_keys_until = 0
        engine.is_config_enabled.side_effect = lambda config: config.enabled
        worker = KeyClickerWorker(config, Mock(), engine)
        return worker, engine

    @patch('kodlar.workers.foreground_is_ours', return_value=False)
    @patch('kodlar.workers.foreground_window', return_value=123)
    def test_continuous_key_releases_on_writer_and_reserves_only_its_key(self, window, ours):
        from kodlar.writing import WritingGate
        worker, engine = self.worker(hold_continuous=True)
        worker.config.key = 'x'
        engine.writing_gate = WritingGate()
        def request_writer(_seconds):
            self.assertFalse(engine.writing_gate.waiters)
            self.assertEqual(engine.held_inputs, {'key:x'})
            self.assertFalse(worker.press_key())
            other = KeyClickerWorker(KeyConfig('y', 1, 0), Mock(), engine)
            other.wait = Mock(return_value=False)
            self.assertTrue(other.press_key())
            engine.writing_gate.waiters.append(object())
            return False
        worker.wait = request_writer
        self.assertTrue(worker.press_key())
        worker.keyboard_controller.press.assert_called_once_with('x')
        worker.keyboard_controller.release.assert_called_once_with('x')
        self.assertFalse(engine.held_inputs)
        self.assertEqual(engine.writing_gate.active, 0)

    @patch('kodlar.workers.foreground_is_ours', return_value=False)
    @patch('kodlar.workers.foreground_window', return_value=123)
    def test_group_hold_uses_duration_then_releases_before_next_step(self, window, ours):
        worker, engine = self.worker(hold_seconds=.5, hold_continuous=True)
        worker.grouped = True
        now = [0.]
        def advance(seconds):
            now[0] += seconds
            return now[0] > 1
        worker.wait = advance
        released = []
        engine.mouse.release.side_effect = lambda button: released.append((button, now[0]))
        with patch('kodlar.workers.time.monotonic', side_effect=lambda: now[0]):
            self.assertEqual(worker.press_once(threading.Event()), StepResult.SENT)
        self.assertEqual(released, [(Button.left, .5)])

    @patch('kodlar.workers.foreground_is_ours', return_value=False)
    @patch('kodlar.workers.foreground_window', return_value=123)
    def test_hold_ends_on_stop_focus_change_or_monitor_recovery(self, window, ours):
        for reason in ('stop', 'focus', 'monitor', 'restart'):
            window.return_value = 123
            worker, engine = self.worker(hold_continuous=True, screen_mode=True)
            def interrupt(seconds):
                self.assertEqual(worker.wait.call_count, 1)
                if reason == 'stop':
                    engine.enabled_event.clear()
                elif reason == 'focus':
                    window.return_value = 456
                elif reason == 'restart':
                    engine.input_session += 1
                return False
            worker.wait = Mock(side_effect=interrupt)
            self.assertTrue(worker.press_key(before_press=lambda: not worker.wait.called or reason != 'monitor'))
            worker.wait.assert_called_once()
            engine.mouse.release.assert_called_once_with(Button.left)
            self.assertFalse(engine.held_inputs)

    def test_target_move_settles_before_press_and_restores_on_release_error(self):
        worker, engine = self.worker(click_x=100, click_y=200)
        trace = []

        class Mouse:
            position = (10, 20)

            def press(self, button):
                trace.append(('press', button, self.position))

            def release(self, button):
                trace.append(('release', button))
                raise OSError('release failed')

        engine.mouse = Mouse()
        worker.wait = lambda seconds: trace.append(('wait', seconds)) or False
        worker.press_key()
        self.assertEqual(trace[0], ('wait', 0.03))
        self.assertEqual(trace[1], ('press', Button.left, (100, 200)))
        self.assertGreaterEqual(trace[2][1], 0.06)
        self.assertEqual(engine.mouse.position, (10, 20))
        engine.log_activity.assert_called_once()

    def test_target_cursor_stays_until_button_up_can_be_processed(self):
        worker, engine = self.worker(click_x=100, click_y=200)
        trace = []

        class Mouse:
            position = (10, 20)

            def press(self, button):
                trace.append(('down', self.position))

            def release(self, button):
                trace.append(('up', self.position))

        engine.mouse = Mouse()
        worker.wait = lambda seconds: trace.append(('wait', seconds, engine.mouse.position)) or False
        self.assertTrue(worker.press_key())
        self.assertEqual(trace[-2], ('up', (100, 200)))
        self.assertEqual(trace[-1], ('wait', 0.05, (100, 200)))
        self.assertEqual(engine.mouse.position, (10, 20))

    def run_colors(self, colors, **settings):
        worker, engine = self.worker(screen_mode=True, target_color='#ffffff', **settings)
        pixels = Mock()
        values = iter(colors)

        def sample(*args):
            try:
                return next(values)
            except StopIteration:
                worker.stop()
                return ''

        pixels.get.side_effect = sample
        worker.wait = lambda seconds: worker.stop_event.is_set()
        worker.press_key = Mock()
        worker._interruptible_delay = Mock(return_value=True)
        worker._run_screen_mode(pixels)
        return worker

    def test_different_color_repeats_without_reference_return(self):
        worker = self.run_colors(['#000000'] * 6)
        self.assertEqual(worker.press_key.call_count, 3)

    def test_repeated_presses_enforce_left_click_minimum_at_runtime(self):
        worker, engine = self.worker(screen_mode=True, target_color='#ffffff')
        worker.config.interval_seconds = 0.02
        pixels = Mock()
        pixels.get.return_value = '#000000'
        pressed = []

        def press(before_press):
            self.assertTrue(before_press())
            pressed.append(time.monotonic())
            if len(pressed) == 3:
                worker.stop()
            return True

        worker.press_key = press
        worker._run_screen_mode(pixels)
        self.assertEqual(len(pressed), 3)
        self.assertTrue(all(b - a >= 0.049 for a, b in zip(pressed, pressed[1:])))

    def test_recovery_during_cursor_settle_cancels_mouse_down(self):
        worker, engine = self.worker(click_x=100, click_y=200)
        engine.mouse.position = (10, 20)
        worker.wait = Mock(return_value=False)
        allowed = Mock(side_effect=[True, False])
        self.assertFalse(worker.press_key(before_press=allowed))
        engine.mouse.press.assert_not_called()
        engine.mouse.release.assert_not_called()
        self.assertEqual(engine.mouse.position, (10, 20))

    def test_recovery_while_waiting_for_input_lock_cancels_press(self):
        worker, engine = self.worker()
        allowed = Mock(return_value=False)
        self.assertFalse(worker.press_key(before_press=allowed))
        engine.mouse.press.assert_not_called()

    def test_reference_return_at_deadline_cancels_click(self):
        worker = self.run_colors(['#000000', '#ffffff'])
        worker.press_key.assert_not_called()

    def test_failed_pixel_read_at_deadline_cancels_click(self):
        worker = self.run_colors(['#000000', ''])
        worker.press_key.assert_not_called()

    def test_legacy_invert_flag_cannot_press_when_reference_matches(self):
        worker = self.run_colors(['#ffffff', '#ffffff'], invert_color=True)
        worker.press_key.assert_not_called()
        worker = self.run_colors(['#000000', '#000000'], invert_color=True)
        worker.press_key.assert_called_once()

    def test_small_rgb_jitter_is_not_a_different_color(self):
        worker = self.run_colors(['#fffffe', '#fffffe', '#ffffff'])
        worker.press_key.assert_not_called()

    def test_karos_screenshot_jitter_does_not_press(self):
        worker, engine = self.worker(screen_mode=True, target_color='#48cfbd')
        pixels = Mock()
        pixels.get.return_value = '#43d4c1'
        worker.wait = lambda seconds: worker.stop() or True
        worker.press_key = Mock()
        worker._run_screen_mode(pixels)
        worker.press_key.assert_not_called()

    def test_return_inside_tolerance_cancels_pending_press(self):
        worker = self.run_colors(['#000000', '#fafafb'])
        worker.press_key.assert_not_called()

    def test_change_beyond_tolerance_still_repeats(self):
        worker = self.run_colors(['#fffff6'] * 6)
        self.assertEqual(worker.press_key.call_count, 3)

    def test_new_pixel_selection_cancels_pending_press_for_old_target(self):
        worker, engine = self.worker(screen_mode=True, target_color='#ffffff')
        pixels = Mock()
        pixels.get.return_value = '#000000'
        def change_target(*args):
            worker.config.target_color = '#000000'
            return True
        worker._interruptible_delay = change_target
        worker.press_key = Mock()
        def finish(seconds):
            worker.stop()
            return True
        worker.wait = finish
        worker._run_screen_mode(pixels)
        worker.press_key.assert_not_called()


class TimingEditorTests(unittest.TestCase):
    def test_small_left_click_intervals_are_replaced_without_a_message(self):
        from kodlar.gui import ClickerApp
        for value in ('0', '0.001', '0,049', '-1'):
            with self.subTest(value=value):
                app = ClickerApp.__new__(ClickerApp)
                app.clicker = Mock(is_running=False)
                app.save_current_configs_to_profiles = Mock()
                entry = Mock()
                entry.get.return_value = value
                config = KeyConfig('sol klik', 1, 0)
                app.auto_save_timing(config, entry, 'interval')
                self.assertEqual(config.interval_seconds, 0.050)
                entry.insert.assert_called_once_with(0, '0.050')
                app.clicker.log.assert_not_called()
                app.save_current_configs_to_profiles.assert_called_once()


class CaptureTests(unittest.TestCase):
    def test_failed_capture_keeps_previous_target(self):
        import queue
        from kodlar.gui import ClickerApp

        app = ClickerApp.__new__(ClickerApp)
        app.input_bg = "#000000"
        app.text_primary = "#ffffff"
        app.root = Mock()
        app.clicker = Mock(is_running=False)
        app.log_queue = queue.Queue()
        app.markers = {}
        config = KeyConfig('a', 1, 0, target_color='#123456')
        overlay = Mock()
        overlay._click_count = 1
        button = Mock()
        event = Mock(x_root=100, y_root=200)
        with patch('kodlar.gui.get_pixel_color_win32', return_value='') as read:
            app.on_overlay_clicked(event, overlay, config, button, Mock(), Mock())
            overlay.destroy.assert_called_once()
            read.assert_called_once_with(100, 200)
        self.assertEqual(config.target_color, '#123456')
        self.assertTrue(app.log_queue.empty())

    def test_single_click_samples_uncovered_pixel_and_keeps_each_keys_reference(self):
        import queue
        from kodlar.gui import ClickerApp
        app = ClickerApp.__new__(ClickerApp)
        app.root = Mock()
        app.input_bg = '#000000'
        app.text_primary = '#ffffff'
        app.clicker = Mock(is_running=False)
        app.markers = {'marker': Mock()}
        app._shutting_down = False
        app.log_queue = queue.Queue()
        app.save_current_configs_to_profiles = Mock()
        app.draw_markers = Mock()
        app.apply_pending_update = Mock()
        first, second = KeyConfig('a', 1, 0), KeyConfig('b', 1, 0)
        trace = []
        overlay = Mock()
        overlay.withdraw.side_effect = lambda: trace.append('hidden')
        with patch('kodlar.gui.flush_desktop', side_effect=lambda: trace.append('flushed')):
            with patch('kodlar.gui.get_pixel_color_win32', side_effect=['#123456', '#abcdef']) as read:
                app.on_overlay_clicked(Mock(x_root=10, y_root=20), overlay, first, Mock(), Mock(), Mock())
                app.on_overlay_clicked(Mock(x_root=30, y_root=40), Mock(), second, Mock(), Mock(), Mock())
                app.process_queue()
        self.assertEqual(trace[:2], ['hidden', 'flushed'])
        self.assertEqual((first.pixel_x, first.pixel_y, first.target_color), (10, 20, '#123456'))
        self.assertEqual((second.pixel_x, second.pixel_y, second.target_color), (30, 40, '#abcdef'))
        self.assertEqual(read.call_count, 2)
        app.clicker.mouse.click.assert_not_called()
        app.markers['marker'].withdraw.assert_called()

    def test_running_engine_keeps_selected_point_markers_visible(self):
        from kodlar.gui import ClickerApp
        app = ClickerApp.__new__(ClickerApp)
        app.markers = {}
        app._shutting_down = False
        app.root = Mock()
        app.clicker = Mock(is_running=True)
        app.key_configs = [KeyConfig('sol klik', 1, 0, pixel_x=100, pixel_y=200,
                                    target_color='#123456', click_x=300, click_y=400)]
        factory = lambda _root, x, y, color, **_kwargs: Mock(point=(x, y))
        with patch('kodlar.gui.PointMarker', side_effect=factory) as marker:
            app.draw_markers()
        self.assertEqual(marker.call_count, 2)
        self.assertEqual({item.point for item in app.markers.values()}, {(100, 200), (300, 400)})


if __name__ == '__main__':
    unittest.main()
