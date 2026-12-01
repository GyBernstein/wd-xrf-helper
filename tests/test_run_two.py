from argparse import Namespace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from wd_xrf_helper.core import WorkflowError
from wd_xrf_helper.run_two import acquire_and_save, clear_between_points, execute_two, plan_two_points


class TwoPointTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.args = Namespace(pid=42, output_root=Path(root.name), material="RB23001",
                              spectrum_base="7973", first_number=1, count=3, cycle_timeout=60,
                              save_timeout=60, actual_x="118.872", step_x="0.5", x_min="118",
                              x_max="120", max_step="0.5", apply=True, manual_save=False, manual_clear=False, flat_output=False)
        self.plan = plan_two_points(self.args)
        self.window = Mock()
        self.window.running.return_value = False
        self.sequence = Mock()
        self.sequence.operator_input.return_value = "119.37"

    def execute(self):
        with (
            patch("builtins.print"),
            patch("wd_xrf_helper.run_two.focus_bruker", self.sequence.focus),
            patch("wd_xrf_helper.run_two.acquire_and_save", self.sequence.acquire_and_save),
            patch("wd_xrf_helper.run_two.open_popup", self.sequence.open_stage),
            patch("wd_xrf_helper.run_two.move_stage", self.sequence.move),
            patch("wd_xrf_helper.run_two.prepare_settings", self.sequence.settings),
            patch("wd_xrf_helper.run_two.clear_between_points", self.sequence.clear),
            patch("wd_xrf_helper.run_two.verify_saved_spectra"),
        ):
            execute_two(self.window, self.args, self.plan, self.sequence.operator_input)

    def test_saves_before_moving_and_prepares_the_second_point(self):
        self.execute()
        self.assertEqual(
            ["focus", "settings", "acquire_and_save", "clear", "open_stage", "move",
             "operator_input", "focus", "settings", "acquire_and_save"],
            [call[0] for call in self.sequence.mock_calls])
        self.assertEqual(["7973-1", "7973-2"],
                         [call.args[1] for call in self.sequence.settings.call_args_list])
        self.assertEqual(["7973-1", "7973-2"],
                         [call.args[2] for call in self.sequence.acquire_and_save.call_args_list])

    def test_first_save_failure_prevents_stage_move(self):
        self.sequence.acquire_and_save.side_effect = WorkflowError("save failed")
        with self.assertRaisesRegex(WorkflowError, "save failed"):
            self.execute()
        self.sequence.move.assert_not_called()
        self.sequence.settings.assert_called_once_with(self.window, "7973-1", 3)

    def test_wrong_actual_position_prevents_second_point(self):
        self.sequence.operator_input.return_value = "118.872"
        with self.assertRaisesRegex(WorkflowError, "偏差"):
            self.execute()
        self.sequence.settings.assert_called_once_with(self.window, "7973-1", 3)
        self.sequence.acquire_and_save.assert_called_once()

    def test_plan_rejects_old_files_from_either_point(self):
        self.plan.directory.mkdir(parents=True)
        (self.plan.directory / "7973-2 1.spx").write_bytes(b"old")
        with self.assertRaisesRegex(WorkflowError, "已有"):
            plan_two_points(self.args)

    def test_old_x_is_not_confirmation_for_a_small_step(self):
        self.args.step_x = "0.005"
        self.plan = plan_two_points(self.args)
        self.sequence.operator_input.return_value = self.args.actual_x
        with self.assertRaisesRegex(WorkflowError, "无法区分"):
            self.execute()
        self.sequence.acquire_and_save.assert_called_once()
        self.sequence.settings.assert_called_once_with(self.window, "7973-1", 3)

    @patch("builtins.print")
    def test_manual_save_does_not_click_selection_or_the_save_dialog(self, _):
        self.args.manual_save = True
        self.plan.directory.mkdir(parents=True)
        self.window.gui.IsWindowEnabled.return_value = True
        with (
            patch("wd_xrf_helper.run_two.observe_cycle", side_effect=lambda *_, trigger: trigger()),
            patch("wd_xrf_helper.run_two.wait_stable", side_effect=lambda read, *_: read()),
            patch("wd_xrf_helper.run_two.await_export") as verify_export,
        ):
            acquire_and_save(self.window, self.args, "7973-1", self.plan.directory)
        self.window.click.assert_called_once_with(self.window.main, "acquire")
        self.assertEqual(self.plan.directory, verify_export.call_args.args[1].directory)
        self.assertEqual(3, len(verify_export.call_args.args[1].expected))

    def test_does_not_move_when_clear_is_unconfirmed(self):
        self.sequence.clear.side_effect = WorkflowError("未清空")
        with self.assertRaisesRegex(WorkflowError, "未清空"):
            self.execute()
        self.sequence.move.assert_not_called()
        self.sequence.acquire_and_save.assert_called_once()

    def test_incomplete_files_block_clearing(self):
        self.plan.directory.mkdir(parents=True)
        with self.assertRaisesRegex(WorkflowError, "文件不完整"):
            clear_between_points(self.window, self.args, self.plan, self.sequence.operator_input)
        self.window.clear_results.assert_not_called()
