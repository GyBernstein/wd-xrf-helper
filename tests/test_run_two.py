from argparse import Namespace
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from wd_xrf_helper.core import WorkflowError
from wd_xrf_helper.run_two import (
    acquire_and_save, clear_saved_results, execute_scan, manual_step, plan_scan, position_next_point,
    prepare_settings, read_start_x, run_scan,
)
from wd_xrf_helper.scan_dialog import scan_distance
from wd_xrf_helper.stage_status import parse_stage_position
from wd_xrf_helper.watch_point import SpectrumFiles, spectrum_filenames


class TwoPointTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.args = Namespace(pid=42, output_root=Path(root.name), material="RB23001",
                              spectrum_base="7973", first_number=1, count=3, cycle_timeout=60,
                              save_timeout=60, actual_x="118.872", step_x="0.5", x_min="118",
                              x_max="120", max_step="0.5", apply=True, manual_save=False, manual_clear=False,
                              flat_output=False, x_direction="increase")
        self.plan = plan_scan(self.args)
        self.window = Mock()
        self.window.running.return_value = False
        self.window.popup.return_value = None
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
            patch("wd_xrf_helper.run_two.clear_saved_results", self.sequence.clear),
            patch("wd_xrf_helper.run_two.await_point_mode"),
        ):
            execute_scan(self.window, self.args, self.plan, self.sequence.operator_input)

    def test_saves_before_moving_and_prepares_the_second_point(self):
        self.execute()
        self.assertEqual(
            ["focus", "settings", "acquire_and_save", "clear", "open_stage", "move",
             "operator_input", "focus", "settings", "acquire_and_save", "clear"],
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
        self.sequence.settings.assert_called_once_with(self.window, "7973-1", 3, self.sequence.operator_input)

    def test_wrong_actual_position_remains_on_current_step_until_operator_stops(self):
        self.sequence.operator_input.side_effect = ["118.872", "STOP"]
        with self.assertRaisesRegex(WorkflowError, "已停止"):
            self.execute()
        self.sequence.settings.assert_called_once_with(self.window, "7973-1", 3, self.sequence.operator_input)
        self.sequence.acquire_and_save.assert_called_once()

    def test_dialog_distance_supports_count_or_distance_and_checks_both(self):
        self.assertEqual(Decimal("10"), scan_distance("5", "", "3"))
        self.assertEqual(Decimal("10"), scan_distance("5", "10", ""))
        self.assertEqual(Decimal("10"), scan_distance("5", "10", "3"))
        with self.assertRaises(WorkflowError):
            scan_distance("5", "10", "4")
        self.args.x_min = self.args.x_max = self.args.max_step = None
        self.assertEqual(2, plan_scan(self.args, "1.0").moves)

    @patch("builtins.print")
    def test_first_x_uses_fresh_stage_dialog_without_writing_a_target(self, _):
        field = Mock()
        field.window_text.return_value = "118.872"
        self.window.popup.return_value = 40
        self.window.stage_fields.return_value = [field]
        with (
            patch("wd_xrf_helper.run_two.open_popup", return_value=41) as opened,
            patch("wd_xrf_helper.run_two.await_point_mode"),
            patch("wd_xrf_helper.run_two.wait_stable", side_effect=lambda read, *_: read()),
        ):
            self.assertEqual(Decimal("118.872"), read_start_x(self.window, self.sequence.operator_input))
        opened.assert_called_once()
        self.assertEqual([call(40, "stage-close"), call(41, "stage-close")], self.window.click.call_args_list)
        field.set_edit_text.assert_not_called()
        self.sequence.operator_input.assert_not_called()

    @patch("builtins.print")
    def test_stage_can_use_independent_stable_position_without_prompt(self, _):
        self.args.auto_position = True
        self.window.popup.return_value = 44
        before = (Decimal("118.872"), Decimal("3"), Decimal("4"))
        self.window.stage_position.return_value = (Decimal("119.37"), Decimal("3"), Decimal("4"))
        with (
            patch("wd_xrf_helper.run_two.open_popup", return_value=44),
            patch("wd_xrf_helper.run_two.move_stage", return_value=before) as move,
            patch("wd_xrf_helper.run_two.await_point_mode"),
            patch("wd_xrf_helper.run_two.wait_stable", side_effect=lambda read, *_: read()),
        ):
            self.assertEqual(Decimal("119.37"), position_next_point(
                self.window, self.args, self.plan.start_x, self.plan.start_x, self.plan.x_at(1),
                self.sequence.operator_input))
        move.assert_called_once()
        self.window.click.assert_called_once_with(44, "stage-close")
        self.sequence.operator_input.assert_not_called()

    def test_stage_status_parses_the_coordinate_row_and_rejects_ambiguous_values(self):
        caption = "Stage  X: 120.10 mm  Y: 74.55 mm  Z: 106.77 mm"
        self.assertEqual(tuple(map(Decimal, ("120.10", "74.55", "106.77"))), parse_stage_position(caption))
        self.assertIsNone(parse_stage_position(caption + " " + caption))
        self.assertIsNone(parse_stage_position("X: 12010 mm  Y: 74.55 mm  Z: 106.77 mm"))

    @patch("builtins.print")
    def test_automatic_mode_opens_stage_but_does_not_move_on_wrong_start(self, _):
        self.args.auto_position = True
        self.window.stage_fields.return_value = fields = [Mock(), Mock(), Mock()]
        for field, value in zip(fields, ("119.372", "3", "4")):
            field.window_text.return_value = value
        with patch("wd_xrf_helper.run_two.open_popup", return_value=44) as open_stage:
            with self.assertRaisesRegex(WorkflowError, "弹窗 X"):
                position_next_point(self.window, self.args, self.plan.start_x,
                                    self.plan.start_x, self.plan.x_at(1), None)
        open_stage.assert_called_once()
        fields[0].set_edit_text.assert_not_called()
        self.window.click.assert_not_called()
        self.window.stage_position.assert_not_called()
        with self.assertRaisesRegex(WorkflowError, "清空结果"):
            manual_step("清空结果", "手动清空", None, Mock(), error=WorkflowError("列表未清空"))

    @patch("builtins.print")
    def test_scan_ui_reads_dialog_before_each_step_and_checks_actual_position_after_close(self, _):
        self.args.mode = "auto"
        self.args.auto_position = self.args.flat_output = True
        self.args.x_direction, self.args.step_x, self.args.count = "decrease", "2", 2
        self.args.x_min = self.args.x_max = self.args.actual_x = self.args.max_step = None
        events = []
        self.window.main = 1
        opened = False
        fields = [Mock(), Mock(), Mock()]
        for field, value in zip(fields, ("200.000", "87.950", "106.050")):
            field.window_text.return_value = value

        def write_x(value):
            events.append(value)
            fields[0].window_text.return_value = value

        def click(handle, action):
            nonlocal opened
            events.append(action)
            if action == "stage-open":
                self.assertFalse(opened)
                opened = True
            elif action == "stage-close":
                opened = False

        def status():
            self.assertFalse(opened)
            events.append("check")
            return tuple(Decimal(f.window_text()) for f in fields)

        fields[0].set_edit_text.side_effect = write_x
        self.window.click.side_effect = click
        self.window.popup.side_effect = lambda *_: 44 if opened else None
        self.window.stage_fields.return_value = fields
        self.window.stage_position.side_effect = status
        with (
            patch("wd_xrf_helper.run_two.OperatorWindow", return_value=self.window),
            patch("wd_xrf_helper.run_two.wait_stable", side_effect=lambda read, *_: read() or None),
            patch("wd_xrf_helper.run_two.prepare_settings"),
            patch("wd_xrf_helper.run_two.acquire_and_save", side_effect=lambda *_: events.append("acquire")),
            patch("wd_xrf_helper.run_two.clear_saved_results", side_effect=lambda *a, **k: events.append("clear")),
        ):
            run_scan(self.args, "4", confirm=self.sequence.operator_input, from_dialog=True)
        self.assertEqual(events, [
            "stage-open", "stage-close", "acquire", "clear",
            "stage-open", "198.000", "stage-go", "stage-close", "check", "acquire", "clear",
            "stage-open", "196.000", "stage-go", "stage-close", "check", "acquire", "clear",
        ])
        self.sequence.operator_input.assert_not_called()
        for field in fields[1:]:
            field.set_edit_text.assert_not_called()

    @patch("builtins.print")
    def test_unverified_motion_never_repeats_go_or_proceeds_to_acquire(self, _):
        self.args.auto_position = True
        self.args.mode = "auto"
        self.window.popup.return_value = 44
        before = tuple(map(Decimal, ("118.872", "3", "4")))
        for result in (WorkflowError("OCR 返回空"), before, (Decimal("119.37"), Decimal(5), Decimal(4))):
            self.window.stage_position.side_effect = [result]
            with (
                patch("wd_xrf_helper.run_two.open_popup", return_value=44),
                patch("wd_xrf_helper.run_two.move_stage", return_value=before) as move,
                patch("wd_xrf_helper.run_two.await_point_mode"),
                patch("wd_xrf_helper.run_two.wait_stable", side_effect=lambda read, *_: read() or None),
                patch("wd_xrf_helper.run_two.prepare_settings"),
                patch("wd_xrf_helper.run_two.acquire_and_save") as acquire,
                patch("wd_xrf_helper.run_two.clear_saved_results"),
                self.assertRaisesRegex(WorkflowError, "未能确认实际到位"),
            ):
                execute_scan(self.window, self.args, self.plan, focus=False)
            move.assert_called_once()
            acquire.assert_called_once()

    def test_archived_point_collision_stops_the_scan_during_planning(self):
        self.args.archive = True
        archived = self.args.output_root / self.args.material / "7973-2"
        archived.mkdir(parents=True)
        with self.assertRaisesRegex(WorkflowError, "归档目录已有该点位"):
            plan_scan(self.args)

    def test_stage_failure_resumes_only_after_confirmed_position_and_does_not_retry_move(self):
        self.sequence.move.side_effect = WorkflowError("未确认 Go!")
        self.sequence.operator_input.side_effect = ["118.872", "119.37"]
        self.execute()
        self.sequence.move.assert_called_once()
        self.assertEqual(2, self.sequence.operator_input.call_count)
        self.assertEqual(2, self.sequence.acquire_and_save.call_count)

    @patch("builtins.print")
    def test_stage_closes_after_valid_actual_x_and_can_continue_after_manual_close(self, _):
        self.window.popup.return_value = 44
        self.sequence.operator_input.side_effect = ["118.872", "119.37", "CONTINUE"]

        def close(*_):
            self.assertEqual(2, self.sequence.operator_input.call_count)
            raise WorkflowError("Close 定位失败")

        self.window.click.side_effect = close
        with (
            patch("wd_xrf_helper.run_two.open_popup", return_value=44),
            patch("wd_xrf_helper.run_two.move_stage") as move,
            patch("wd_xrf_helper.run_two.await_point_mode") as idle,
            patch("wd_xrf_helper.run_two.focus_bruker"),
        ):
            actual = position_next_point(self.window, self.args, self.plan.start_x,
                                         self.plan.start_x, self.plan.x_at(1), self.sequence.operator_input)
        self.assertEqual(Decimal("119.37"), actual)
        move.assert_called_once()
        self.window.click.assert_called_once_with(44, "stage-close")
        idle.assert_called_once()

    def test_plan_rejects_old_files_from_either_point(self):
        self.plan.directory.mkdir(parents=True)
        (self.plan.directory / "7973-2 1.spx").write_bytes(b"old")
        with self.assertRaisesRegex(WorkflowError, "已有"):
            plan_scan(self.args)

    def test_old_x_is_not_confirmation_for_a_small_step(self):
        self.args.step_x = "0.005"
        self.plan = plan_scan(self.args)
        self.sequence.operator_input.side_effect = [self.args.actual_x, "STOP"]
        with self.assertRaisesRegex(WorkflowError, "已停止"):
            self.execute()
        self.sequence.acquire_and_save.assert_called_once()
        self.sequence.settings.assert_called_once_with(self.window, "7973-1", 3, self.sequence.operator_input)

    @patch("builtins.print")
    def test_manual_save_does_not_click_selection_or_the_save_dialog(self, _):
        self.args.manual_save = True
        self.plan.directory.mkdir(parents=True)
        self.window.gui.IsWindowEnabled.return_value = True
        self.window.popup.return_value = None
        with (
            patch("wd_xrf_helper.run_two.observe_cycle", side_effect=lambda *_, trigger: trigger()),
            patch("wd_xrf_helper.run_two.wait_stable", side_effect=lambda read, *_: read()),
            patch("wd_xrf_helper.run_two.await_export") as verify_export,
            patch("wd_xrf_helper.run_two.verify_saved_spectra"),
        ):
            acquire_and_save(self.window, self.args, "7973-1", self.plan.directory)
        self.window.click.assert_called_once_with(self.window.main, "acquire")
        self.assertEqual(self.plan.directory, verify_export.call_args.args[1].directory)
        self.assertEqual(3, len(verify_export.call_args.args[1].expected))

    @patch("builtins.print")
    def test_single_scan_requires_completion_before_saving_or_moving(self, _):
        self.args.count = 1
        self.args.mode = "auto"
        with (
            patch("wd_xrf_helper.run_two.observe_single", side_effect=[None, WorkflowError("单次采集超时")]) as single,
            patch("wd_xrf_helper.run_two.observe_cycle") as cycle,
            patch("wd_xrf_helper.run_two.prepare_settings"),
            patch("wd_xrf_helper.run_two.await_point_mode"),
            patch("wd_xrf_helper.run_two.save_current_results") as save,
            patch("wd_xrf_helper.run_two.clear_saved_results") as clear,
            patch("wd_xrf_helper.run_two.position_next_point") as move,
            self.assertRaisesRegex(WorkflowError, "单次采集超时"),
        ):
            execute_scan(self.window, self.args, self.plan, focus=False)
        self.assertEqual(2, single.call_count)
        cycle.assert_not_called()
        save.assert_called_once()
        clear.assert_called_once()
        move.assert_called_once()

    def test_does_not_move_when_clear_is_unconfirmed(self):
        self.sequence.clear.side_effect = WorkflowError("未清空")
        with self.assertRaisesRegex(WorkflowError, "未清空"):
            self.execute()
        self.sequence.move.assert_not_called()
        self.sequence.acquire_and_save.assert_called_once()

    def scan_100(self):
        self.args.material = "RB5678"
        self.args.flat_output = self.args.archive = self.args.resume_results = True
        self.args.count = 100
        self.args.mode, self.args.x_direction = "auto", "decrease"
        self.args.actual_x, self.args.step_x = "115.859", "3"
        self.args.max_step = self.args.x_min = self.args.x_max = None
        return plan_scan(self.args, "6")

    @patch("builtins.print")
    def test_resume_exports_100_names_before_moving_and_acquires_only_new_points(self, _):
        plan = self.scan_100()
        window = self.window
        window.wrap.return_value.window_text.return_value = "Bruker Nano spectra (*.spx)"
        window.children.return_value = [13]
        group = 0
        moved = []

        def names():
            return spectrum_filenames(plan.name_at(group), 100)

        def click(handle, action):
            if action == "save-confirm":
                for filename in names():
                    path = plan.directory / filename
                    path.write_text(f'<TRTSpectrum><ClassInstance Type="TRTSpectrum" Name="{path.stem}">'
                                    f'<ClassInstance Type="TRTREMHeader"><StageX>{plan.x_at(group)}</StageX>'
                                    '</ClassInstance><Channels>1,2</Channels></ClassInstance></TRTSpectrum>',
                                    encoding="utf-8")

        def finished(_):
            nonlocal group
            folder = plan.directory / self.args.material / f"7973-{group + 1}"
            self.assertEqual(100, len(list(folder.glob("*.spx"))))
            self.assertTrue((folder / f"7973-{group + 1}-100.spx").exists())
            group += 1

        def move(_window, _args, _start, _previous, target, _confirm):
            self.assertEqual(group, len(moved) + 1)
            moved.append(target)
            return target

        window.edit.return_value.window_text.side_effect = lambda: "".join(f'"{n}"' for n in reversed(names()))
        window.click.side_effect = click
        window.clear_results.side_effect = finished
        window.popup.side_effect = [44, None, None] * 3
        with (
            patch("wd_xrf_helper.run_two.observe_cycle") as observe,
            patch("wd_xrf_helper.run_two.open_popup", return_value=44),
            patch("wd_xrf_helper.run_two.prepare_settings") as prepare,
            patch("wd_xrf_helper.run_two.position_next_point", side_effect=move),
            patch("wd_xrf_helper.run_two.await_point_mode"),
            patch("wd_xrf_helper.actions.wait_stable", side_effect=lambda read, *_: read()),
        ):
            execute_scan(window, self.args, plan, self.sequence.operator_input, focus=False)
        self.assertEqual(3, group)
        self.assertEqual([Decimal("112.859"), Decimal("109.859")], moved)
        self.assertEqual([plan.name_at(1), plan.name_at(2)], [c.args[1] for c in prepare.call_args_list])
        self.assertEqual(2, observe.call_count)
        self.assertEqual(3, window.select_results.call_count)
        self.sequence.operator_input.assert_not_called()

    @patch("builtins.print")
    def test_resume_rejects_partial_selection_or_wrong_x_before_clear(self, _):
        plan = self.scan_100()
        self.window.popup.return_value = 44
        self.window.children.return_value = [13]
        self.window.wrap.return_value.window_text.return_value = "Bruker Nano spectra (*.spx)"
        self.window.edit.return_value.window_text.return_value = "RB5678-7973-1 100.spx"
        with (
            patch("wd_xrf_helper.run_two.await_point_mode"),
            patch("wd_xrf_helper.run_two.open_popup", return_value=44),
            patch("wd_xrf_helper.actions.wait_stable", side_effect=lambda read, *_: read()),
            patch("wd_xrf_helper.run_two.acquire_and_save") as acquire,
            patch("wd_xrf_helper.run_two.position_next_point") as move,
        ):
            with self.assertRaisesRegex(WorkflowError, "预期 100 条"):
                execute_scan(self.window, self.args, plan, focus=False)
            self.window.click.assert_not_called()
            files = SpectrumFiles(plan.directory, plan.name_at(0), 100)

            def stale_group(*_):
                for name in files.expected:
                    path = plan.directory / name
                    path.write_text(f'<TRTSpectrum><ClassInstance Type="TRTSpectrum" Name="{path.stem}">'
                                    '<ClassInstance Type="TRTREMHeader"><StageX>112.859</StageX></ClassInstance>'
                                    '<Channels>1</Channels></ClassInstance></TRTSpectrum>', encoding="utf-8")
                return files

            with patch("wd_xrf_helper.run_two.save_current_results", side_effect=stale_group):
                with self.assertRaisesRegex(WorkflowError, "StageX"):
                    execute_scan(self.window, self.args, plan, focus=False)
            acquire.assert_not_called()
            move.assert_not_called()
            self.window.clear_results.assert_not_called()

    @patch("builtins.print")
    def test_auto_archives_before_unconfirmed_clear_and_does_not_move(self, _):
        self.args.archive = self.args.flat_output = True
        self.args.material = "t005"
        self.args.count = 2
        self.args.mode = "auto"
        plan = plan_scan(self.args)
        name = plan.name_at(0)
        for filename in spectrum_filenames(name, 2):
            path = plan.directory / filename
            path.write_text(f'<TRTSpectrum><ClassInstance Type="TRTSpectrum" Name="{path.stem}">'
                            '<Channels>1,2</Channels></ClassInstance></TRTSpectrum>', encoding="utf-8")
        self.window.clear_results.side_effect = WorkflowError("未能确认列表清空")
        with (
            patch("wd_xrf_helper.run_two.acquire_and_save", return_value=SpectrumFiles(plan.directory, name, 2)),
            patch("wd_xrf_helper.run_two.prepare_settings"),
            patch("wd_xrf_helper.run_two.position_next_point") as move,
            self.assertRaisesRegex(WorkflowError, "未能确认列表清空"),
        ):
            execute_scan(self.window, self.args, plan, self.sequence.operator_input, focus=False)
        self.assertFalse(path.exists())
        self.assertEqual(["7973-1-1.spx", "7973-1-2.spx"],
                         sorted(p.name for p in (plan.directory / "t005/7973-1").iterdir()))
        move.assert_not_called()
        self.sequence.operator_input.assert_not_called()

    @patch("builtins.print")
    def test_archive_failure_preserves_results(self, _):
        destination = self.args.output_root / "RB23001/7973-1"
        with self.assertRaisesRegex(WorkflowError, "文件不完整"):
            clear_saved_results(self.window, self.args, self.args.output_root, "7973-1", None, archive_to=destination)
        self.assertFalse(destination.exists())
        self.window.clear_results.assert_not_called()

    @patch("builtins.print")
    def test_incomplete_files_block_clearing(self, _):
        self.plan.directory.mkdir(parents=True)
        self.sequence.operator_input.return_value = "STOP"
        with self.assertRaisesRegex(WorkflowError, "已停止"):
            clear_saved_results(self.window, self.args, self.plan.directory, "7973-1",
                                self.sequence.operator_input)
        self.window.clear_results.assert_not_called()

    def test_distance_plans_start_and_endpoint_and_can_move_backwards(self):
        self.args.x_min = "117"
        self.args.x_direction = "decrease"
        plan = plan_scan(self.args, "1.5")
        self.assertEqual(3, plan.moves)
        self.assertEqual(["7973-1", "7973-2", "7973-3", "7973-4"],
                         [plan.name_at(index) for index in range(plan.moves + 1)])
        self.assertEqual(Decimal("118.872"), plan.x_at(0))
        self.assertEqual(Decimal("117.372"), plan.x_at(3))

    def test_rejects_partial_step_and_out_of_range_endpoint(self):
        with self.assertRaisesRegex(WorkflowError, "整数倍"):
            plan_scan(self.args, "0.7")
        with self.assertRaisesRegex(WorkflowError, "终点"):
            plan_scan(self.args, "1.5")
        with self.assertRaisesRegex(WorkflowError, "大于零"):
            plan_scan(self.args, "0")

    def test_scan_conflict_checks_all_points_and_ignores_other_names(self):
        self.plan.directory.mkdir(parents=True)
        (self.plan.directory / "7973-30 1.spx").touch()
        plan_scan(self.args, "1.0")
        (self.plan.directory / "7973-3 1.SPX").touch()
        with self.assertRaisesRegex(WorkflowError, "7973-3"):
            plan_scan(self.args, "1.0")

    def test_scan_does_not_accumulate_display_rounding_or_move_past_endpoint(self):
        self.args.x_max = "122"
        self.plan = plan_scan(self.args, "1.5")
        self.sequence.operator_input.side_effect = ["119.37", "119.87", "120.37"]
        self.execute()
        self.assertEqual(3, self.sequence.move.call_count)
        moves = self.sequence.move.call_args_list
        self.assertEqual([Decimal("118.872"), Decimal("119.372"), Decimal("119.872")],
                         [call.args[2].actual_x for call in moves])
        self.assertEqual([Decimal("118.872"), Decimal("119.37"), Decimal("119.87")],
                         [call.kwargs["verified_x"] for call in moves])
        self.assertEqual(["7973-1", "7973-2", "7973-3", "7973-4"],
                         [call.args[2] for call in self.sequence.acquire_and_save.call_args_list])
        self.assertEqual(["7973-1", "7973-2", "7973-3", "7973-4"],
                         [call.args[3] for call in self.sequence.clear.call_args_list])

    def test_flat_scan_decreases_x_and_uses_material_for_filename_and_embedded_name(self):
        self.args.x_min = "117"
        self.args.x_direction = "decrease"
        self.args.flat_output = True
        self.plan = plan_scan(self.args)
        self.sequence.operator_input.return_value = "118.37"
        self.execute()
        self.assertEqual(Decimal("-0.500"), self.sequence.move.call_args.args[2].step_x)
        self.assertEqual(self.args.output_root, self.plan.directory)
        self.assertEqual(["RB23001-7973-1", "RB23001-7973-2"],
                         [item.args[1] for item in self.sequence.settings.call_args_list])
        self.assertEqual(["RB23001-7973-1", "RB23001-7973-2"],
                         [item.args[3] for item in self.sequence.clear.call_args_list])
        (self.plan.directory / "RB23001-7973-2 1.spx").touch()
        with self.assertRaisesRegex(WorkflowError, "已有"):
            plan_scan(self.args)

    def test_point_number_and_cycle_number_are_separate_for_both_modes(self):
        self.args.x_max = "122"
        for distance, last_name in ((None, "7973-2"), ("1.5", "7973-4")):
            with self.subTest(distance=distance):
                plan = plan_scan(self.args, distance)
                self.assertEqual("7973-1", plan.name_at(0))
                self.assertEqual(last_name, plan.name_at(plan.moves))
                self.assertEqual((f"{last_name} 1.spx", f"{last_name} 2.spx", f"{last_name} 3.spx"),
                                 spectrum_filenames(last_name, self.args.count))

    @patch("builtins.print")
    def test_committed_number_must_still_be_one_before_acquisition(self, emit):
        fields = {label: Mock() for label in ("Name", "Count", "Number")}
        numbers = fields["Number"]
        numbers.window_text.return_value = "4"
        fields["Name"].window_text.return_value = "7973-2"
        fields["Count"].window_text.return_value = "3"
        handles = {label: Mock() for label in fields}
        by_handle = {control.handle: fields[label] for label, control in handles.items()}
        self.window.edit.side_effect = by_handle.__getitem__
        self.window.popup.return_value = None
        self.sequence.operator_input.return_value = "STOP"
        with (
            patch("wd_xrf_helper.run_two.open_popup", side_effect=(21, 22, 23, 24)),
            patch("wd_xrf_helper.run_two.locate_fields", return_value=handles),
            patch("wd_xrf_helper.run_two.fill_fields") as fill,
            patch("wd_xrf_helper.run_two.wait_stable", return_value=True),
        ):
            with self.assertRaisesRegex(WorkflowError, "已停止"):
                prepare_settings(self.window, "7973-2", 3, self.sequence.operator_input)
        self.assertEqual(2, fill.call_count)
        self.assertEqual([call(21, "settings-ok"), call(23, "settings-ok")], self.window.click.call_args_list)
        self.sequence.operator_input.assert_called_once()
        self.assertTrue(any("Number" in message and "读回 '4'" in message
                            for entry in emit.call_args_list for message in entry.args))

    @patch("builtins.print")
    def test_open_settings_can_be_completed_manually_after_ok_click_failure(self, _):
        self.window.popup.return_value = 21
        self.window.click.side_effect = WorkflowError("无法定位 settings-ok")
        self.sequence.operator_input.side_effect = ["CONTINUE", "CONTINUE"]
        with (
            patch("wd_xrf_helper.run_two.locate_fields", return_value={}),
            patch("wd_xrf_helper.run_two.fill_fields") as fill,
            patch("wd_xrf_helper.run_two.open_popup") as open_settings,
            patch("wd_xrf_helper.run_two.await_point_mode",
                  side_effect=[WorkflowError("仍有设置窗口"), None]) as idle,
            patch("wd_xrf_helper.run_two.focus_bruker") as focus,
        ):
            prepare_settings(self.window, "7973-3", 3, self.sequence.operator_input)
        open_settings.assert_not_called()
        self.assertEqual(2, fill.call_count)
        self.assertEqual([call(21, "settings-ok"), call(21, "settings-ok")], self.window.click.call_args_list)
        self.assertEqual(2, idle.call_count)
        focus.assert_called_once_with(10)

    @patch("builtins.print")
    def test_settings_commit_mismatch_gets_one_automatic_retry(self, _):
        with (
            patch("wd_xrf_helper.run_two.open_popup", side_effect=[21, 22, 23, 24]),
            patch("wd_xrf_helper.run_two.locate_fields", return_value={}),
            patch("wd_xrf_helper.run_two.fill_fields") as fill,
            patch("wd_xrf_helper.run_two.verify_fields", side_effect=[WorkflowError("Number 读回为 7"), None]),
            patch("wd_xrf_helper.run_two.await_point_mode"),
        ):
            prepare_settings(self.window, "7973-3", 3, self.sequence.operator_input)
        self.assertEqual(2, fill.call_count)
        self.assertEqual([call(21, "settings-ok"), call(23, "settings-ok"), call(24, "settings-ok")],
                         self.window.click.call_args_list)
        self.sequence.operator_input.assert_not_called()

    @patch("builtins.print")
    def test_uncertain_acquire_does_not_click_twice_and_manual_save_can_fill_missing_files(self, _):
        self.plan.directory.mkdir(parents=True)
        self.window.gui.IsWindowEnabled.return_value = True
        self.window.popup.return_value = None
        self.window.select_results.side_effect = WorkflowError("未选中结果")
        filenames = spectrum_filenames("7973-1", self.args.count)

        def observe(*_, trigger):
            trigger()
            raise WorkflowError("未观察到循环开始")

        def confirm(_):
            index = self.sequence.operator_input.call_count
            if index == 2:
                return "MANUAL-SAVE"
            saved = {3: filenames[:1], 4: filenames[1:]}
            for filename in saved.get(index, ()):
                path = self.plan.directory / filename
                path.write_text(f'<TRTSpectrum><ClassInstance Type="TRTSpectrum" Name="{path.stem}">'
                                '<Channels>1,2</Channels></ClassInstance></TRTSpectrum>', encoding="utf-8")
            return "CONTINUE"

        self.sequence.operator_input.side_effect = confirm
        with (
            patch("wd_xrf_helper.run_two.observe_cycle", side_effect=observe),
            patch("wd_xrf_helper.run_two.await_export", side_effect=WorkflowError("未验证写盘")),
            patch("wd_xrf_helper.run_two.wait_stable", side_effect=lambda read, *_: read()),
            patch("wd_xrf_helper.run_two.focus_bruker"),
        ):
            acquire_and_save(self.window, self.args, "7973-1", self.plan.directory, self.sequence.operator_input)
        self.window.click.assert_called_once_with(self.window.main, "acquire")
        self.window.select_results.assert_called_once_with(self.window.main)
        self.assertEqual(4, self.sequence.operator_input.call_count)
        self.assertEqual(sorted(filenames), sorted(path.name for path in self.plan.directory.iterdir()))

    @patch("builtins.print")
    def test_off_by_three_spectra_require_explicit_acceptance_and_recheck_before_clear(self, _):
        self.plan.directory.mkdir(parents=True)
        self.window.select_results.side_effect = WorkflowError("未选中结果")
        shifted = spectrum_filenames("7973-1", 3, first_number=4)

        def save_shifted(*_):
            if self.sequence.operator_input.call_count == 1:
                return "MANUAL-SAVE"
            if self.sequence.operator_input.call_count == 2:
                for name in shifted:
                    path = self.plan.directory / name
                    path.write_text(f'<TRTSpectrum><ClassInstance Type="TRTSpectrum" Name="{path.stem}">'
                                    '<Channels>1,2</Channels></ClassInstance></TRTSpectrum>', encoding="utf-8")
                return "CONTINUE"
            return "KEEP-NUMBERS"

        self.sequence.operator_input.side_effect = save_shifted
        with (
            patch("wd_xrf_helper.run_two.observe_cycle"),
            patch("wd_xrf_helper.run_two.await_export", side_effect=WorkflowError("编号不匹配")),
            patch("wd_xrf_helper.run_two.await_point_mode"),
            patch("wd_xrf_helper.run_two.wait_stable", side_effect=lambda read, *_: read()),
            patch("wd_xrf_helper.run_two.focus_bruker"),
        ):
            files = acquire_and_save(self.window, self.args, "7973-1", self.plan.directory,
                                     self.sequence.operator_input)
            self.assertEqual(4, files.first_number)
            clear_saved_results(self.window, self.args, self.plan.directory, "7973-1",
                                self.sequence.operator_input, files=files)
        self.assertEqual(3, self.sequence.operator_input.call_count)
        self.window.clear_results.assert_called_once_with(self.window.main)
        self.assertEqual(set(shifted), {path.name for path in self.plan.directory.iterdir()})

    @patch("builtins.print")
    def test_manual_open_of_save_dialog_still_exercises_automatic_export(self, _):
        self.plan.directory.mkdir(parents=True)
        self.window.popup.return_value = 44
        self.sequence.operator_input.return_value = "CONTINUE"
        with (
            patch("wd_xrf_helper.run_two.observe_cycle"),
            patch("wd_xrf_helper.run_two.await_point_mode"),
            patch("wd_xrf_helper.run_two.open_popup", side_effect=[33, WorkflowError("未定位 export-save")]),
            patch("wd_xrf_helper.run_two.focus_bruker") as focus,
            patch("wd_xrf_helper.run_two.save_spectra") as save,
            patch("wd_xrf_helper.run_two.verify_saved_spectra") as verify,
        ):
            acquire_and_save(self.window, self.args, "7973-1", self.plan.directory, self.sequence.operator_input)
        focus.assert_called_once_with(10, "光谱保存窗口")
        self.assertEqual((self.window, 44), save.call_args.args[:2])
        verify.assert_called_once_with(self.plan.directory, "7973-1", 3)
