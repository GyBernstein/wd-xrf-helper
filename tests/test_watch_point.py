from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from wd_xrf_helper.core import WorkflowError
from wd_xrf_helper.watch_point import SpectrumFiles, monitor_point, observe_cycle, observe_single, wait_stable


class FakeClock:
    def __init__(self):
        self.now = 0

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class SingleAcquisitionTest(unittest.TestCase):
    def setUp(self):
        clock = self.clock = FakeClock()
        window = self.window = Mock()
        window.running.return_value = False
        window.locate.return_value = (5, (845, 496))
        window.gui.GetWindowRect.return_value = (571, 465, 1081, 516)
        self.idle = frozenset(range(125))
        window.acquire_caption.side_effect = lambda _: self.idle if clock.now < 1 or clock.now >= 65 else frozenset()
        window.result_present.side_effect = lambda: clock.now >= 2
        self.enterContext(patch("wd_xrf_helper.watch_point.wait_stable",
                                side_effect=lambda read, timeout, stable: wait_stable(
                                    read, timeout, stable, clock=clock.time, sleep=clock.sleep)))

    def test_no_progress_form_waits_for_acquire_return_despite_early_result(self):
        observe_single(self.window, 15, 120, Mock())
        self.assertGreaterEqual(self.clock.now, 66.5)
        self.window.click.assert_called_once_with(self.window.main, "acquire")

    def test_cyclic_form_still_works_when_caption_does_not_change(self):
        self.window.running.side_effect = lambda: 1 <= self.clock.now < 5
        self.window.acquire_caption.side_effect = None
        self.window.acquire_caption.return_value = self.idle
        observe_single(self.window, 15, 60, Mock())
        self.assertGreaterEqual(self.clock.now, 6.5)
        self.window.click.assert_called_once()

    def test_stale_or_unreadable_list_prevents_trigger(self):
        for state in (True, None):
            self.clock.now = 0
            self.window.result_present.side_effect = None
            self.window.result_present.return_value = state
            with self.assertRaisesRegex(WorkflowError, "列表非空"):
                observe_single(self.window, 15, 60, Mock())
        self.window.click.assert_not_called()

    def test_occlusion_or_brief_flash_cannot_prove_start(self):
        self.window.acquire_caption.side_effect = lambda _: (
            None if self.clock.now > 3 else frozenset() if self.clock.now == 1 else self.idle)
        with self.assertRaisesRegex(WorkflowError, "无法确认单次采集启动"):
            observe_single(self.window, 15, 120, Mock())
        self.window.click.assert_called_once()

    def test_no_new_result_or_still_busy_cannot_prove_completion(self):
        for timeout in (30, 120):
            self.clock.now = 0
            self.window.result_present.side_effect = lambda: timeout == 30 and self.clock.now >= 2
            with self.assertRaisesRegex(WorkflowError, "未确认采集结束"):
                observe_single(self.window, 15, timeout, Mock())
        self.assertEqual(2, self.window.click.call_count)


class WatchPointTest(unittest.TestCase):
    def test_requires_stable_state_after_a_brief_blink(self):
        clock = FakeClock()
        result = wait_stable(
            lambda: clock.now < 0.5 or clock.now >= 1,
            3, 1, clock=clock.time, sleep=clock.sleep)
        self.assertTrue(result)
        self.assertEqual(2, clock.now)

    def test_rejects_previous_point_attempt_with_matching_names(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "7973-1 1.spx").write_bytes(b"spectrum")
            with self.assertRaisesRegex(WorkflowError, "已有"):
                SpectrumFiles(folder, "7973-1", 3).verify_empty()

    def test_requires_exact_expected_group_and_nonempty_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "7973-10 1.spx").write_bytes(b"previous")
            files = SpectrumFiles(root, "7973-1", 2)
            files.verify_empty()
            (root / "7973-1 1.spx").write_bytes(b"spectrum")
            self.assertIsNone(files.snapshot())
            self.assertEqual({"7973-1 2.spx"}, files.missing)
            (root / "7973-1 2.spx").touch()
            self.assertIsNone(files.snapshot())
            (root / "7973-1 2.spx").write_bytes(b"spectrum")
            self.assertEqual(2, len(files.snapshot()))
            (root / "7973-1 3.spx").write_bytes(b"unexpected")
            with self.assertRaisesRegex(WorkflowError, "范围"):
                files.snapshot()

    def test_monitor_requires_start_before_requesting_export(self):
        clock = FakeClock()

        def poll(read, seconds, stable):
            return wait_stable(read, seconds, stable, clock=clock.time, sleep=clock.sleep)

        with tempfile.TemporaryDirectory() as folder:
            window = Mock()
            window.running.side_effect = lambda: 0.5 <= clock.now < 2
            files = SpectrumFiles(folder, "7973-2", 3)
            log = []

            def emit(message, **_):
                log.append(message)
                if message.startswith("循环窗口已退出"):
                    for number in range(1, 4):
                        (Path(folder) / f"7973-2 {number}.spx").write_bytes(b"test")

            with patch("wd_xrf_helper.watch_point.wait_stable", side_effect=poll):
                monitor_point(window, files, 3, 5, 5, emit)
            self.assertIn("已观察到循环采集开始", log[1])
            self.assertIn("核验通过：3", log[-1])

    def test_never_accepts_hidden_window_as_completion_if_not_seen_running(self):
        clock = FakeClock()
        window = Mock()
        window.running.return_value = False

        def poll(read, seconds, stable):
            return wait_stable(read, seconds, stable, clock=clock.time, sleep=clock.sleep)

        with tempfile.TemporaryDirectory() as folder, patch(
                "wd_xrf_helper.watch_point.wait_stable", side_effect=poll):
            with self.assertRaisesRegex(WorkflowError, "未观察到"):
                monitor_point(window, SpectrumFiles(folder, "7973-1", 3), 2, 2, 2, Mock())

    def test_automatic_acquire_trigger_is_called_once_before_observation(self):
        clock = FakeClock()
        window = Mock()

        def started():
            window.running.side_effect = lambda: clock.now < 2

        window.running.return_value = False
        trigger = Mock(side_effect=started)

        def poll(read, seconds, stable):
            return wait_stable(read, seconds, stable, clock=clock.time, sleep=clock.sleep)

        with patch("wd_xrf_helper.watch_point.wait_stable", side_effect=poll):
            observe_cycle(window, 3, 5, emit=Mock(), trigger=trigger)
        trigger.assert_called_once_with()
        self.assertGreaterEqual(clock.now, 3)
