from datetime import date
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from wd_xrf_helper.actions import (
    ANCHORS, OperatorWindow, anchor_point, calculate_stage_target, export_directory,
    find_red_cross, move_stage, operate, planned_export_directory, save_spectra,
    selected_names, verify_saved_spectra,
)
from wd_xrf_helper.core import WorkflowError, decimal


class PointActionsTest(unittest.TestCase):
    def test_rebases_acquire_to_toolbar_and_rejects_unfamiliar_layout(self):
        rect = (571, 465, 1081, 516)
        self.assertEqual((845, 496), anchor_point(ANCHORS["acquire"], rect))
        self.assertEqual((856, 508), anchor_point(ANCHORS["acquire"], (582, 477, 1092, 528)))
        self.assertIsNone(anchor_point(ANCHORS["acquire"], (571, 465, 900, 516)))

    def test_settings_ok_uses_the_hit_point_for_each_observed_panel_width(self):
        window = Mock()
        window.children.return_value = [13]
        window.match_lineage.return_value = True
        for right, point in ((1144, (939, 1356)), (1174, (947, 1353))):
            with self.subTest(right=right):
                window.gui.GetWindowRect.return_value = (778, 1341, right, 1374)
                self.assertEqual((13, point), OperatorWindow.locate(window, 4, "settings-ok"))
        window.gui.GetWindowRect.return_value = (778, 1341, 1168, 1374)
        with self.assertRaisesRegex(WorkflowError, "0 个候选"):
            OperatorWindow.locate(window, 4, "settings-ok")
        window.children.return_value = [13, 14]
        window.gui.GetWindowRect.side_effect = [(778, 1341, 1144, 1374), (778, 1341, 1174, 1374)]
        with self.assertRaisesRegex(WorkflowError, "2 个候选"):
            OperatorWindow.locate(window, 4, "settings-ok")

    def test_click_rejects_obscured_control(self):
        window = Mock()
        window.running.return_value = False
        window.locate.return_value = (1, (845, 496))
        window.click_at.side_effect = lambda root, handle, point: OperatorWindow.click_at(window, root, handle, point)
        window.gui.WindowFromPoint.return_value = 2
        with self.assertRaisesRegex(WorkflowError, "遮挡"):
            OperatorWindow.click(window, 4, "acquire")
        window.mouse.click.assert_not_called()
        window.gui.WindowFromPoint.return_value = 1
        OperatorWindow.click(window, 4, "acquire")
        window.mouse.click.assert_called_once_with(button="left", coords=(845, 496))

    def test_stage_target_checks_range_and_max_step(self):
        start, target = calculate_stage_target("118.872", "-0.5", "118", "120", "0.5")
        self.assertEqual("-0.500", str(target - start))
        with self.assertRaisesRegex(WorkflowError, "范围"):
            calculate_stage_target("118.872", "0.5", "118", "119", "0.5")
        with self.assertRaisesRegex(WorkflowError, "单次上限"):
            calculate_stage_target("118.872", "0.5", "118", "120", "0.1")

    @patch("builtins.print")
    def test_stage_only_clicks_go_after_x_readback_and_unchanged_y_z(self, _):
        window = Mock()
        x, y, z = window.stage_fields.return_value = [Mock(), Mock(), Mock()]
        x.window_text.side_effect = ("118.872", "119.372")
        y.window_text.side_effect = ("79.344", "79.345")
        z.window_text.return_value = "112.509"
        args = SimpleNamespace(actual_x="118.872", step_x="0.5", x_min="118",
                               x_max="120", max_step="0.5", apply=True)
        with self.assertRaisesRegex(WorkflowError, "Y/Z"):
            move_stage(window, 4, args)
        x.set_edit_text.assert_called_once_with("119.372")
        y.set_edit_text.assert_not_called()
        z.set_edit_text.assert_not_called()
        window.click.assert_not_called()

    def test_date_material_path_and_component_validation(self):
        with tempfile.TemporaryDirectory() as folder:
            today = date(2026, 11, 30)
            self.assertEqual(Path(folder).resolve() / "261130" / "RB23001",
                             export_directory(folder, "RB23001", today))
            with self.assertRaises(WorkflowError):
                export_directory(folder, "../outside", today)

    def test_save_selection_rejects_missing_foreign_and_duplicate_files(self):
        expected = {"7973-1 1.spx", "7973-1 2.spx"}
        self.assertEqual(["7973-1 1.spx", "7973-1 2.spx"],
                         selected_names('"7973-1 1.spx""7973-1 2.spx"', expected))
        for text in ('"7973-1 1.spx"', '"7973-1 1.spx""7973-2 2.spx"',
                     '"7973-1 1.spx""7973-1 1.spx"', '"..\\7973-1 1.spx""7973-1 2.spx"'):
            with self.subTest(text=text), self.assertRaises(WorkflowError):
                selected_names(text, expected)

    @patch("builtins.print")
    def test_save_writes_checked_paths_for_all_spectra(self, _):
        names = ["7973-1 1.spx", "7973-1 2.spx"]
        with tempfile.TemporaryDirectory() as folder:
            expected = export_directory(folder, "RB23001")
            window = Mock()
            window.popup.return_value = None
            window.gui.GetWindowText.return_value = ""
            window.wrap.return_value.window_text.return_value = "Bruker Nano spectra (*.spx)"
            window.children.side_effect = ([12], [13])
            field = window.edit.return_value
            paths = "".join(f'"{expected / name}"' for name in names)
            field.window_text.side_effect = ('"7973-1 1.spx""7973-1 2.spx"', paths)
            args = SimpleNamespace(pid=123, output_root=folder, material="RB23001", spectrum_name="7973-1",
                                   count=2, save_timeout=5, apply=True, flat_output=False)

            def click(*_):
                for name in names:
                    (expected / name).write_bytes(b"test")

            window.click.side_effect = click
            with patch("wd_xrf_helper.actions.wait_stable", side_effect=lambda read, *_: read()):
                save_spectra(window, 4, args)
            field.set_edit_text.assert_called_once_with(paths)
            window.click.assert_called_once_with(4, "save-confirm")

    @patch("builtins.print")
    def test_applied_export_finds_popup_after_switching_back(self, _):
        window = Mock()
        window.running.return_value = False
        window.locate.return_value = (1, (20, 20))
        order = Mock()
        order.attach_mock(window.popup, "popup")
        order.attach_mock(window.click, "click")
        with (
            patch("wd_xrf_helper.actions.OperatorWindow", return_value=window),
            patch("wd_xrf_helper.actions.time.sleep", order.switch),
            patch("wd_xrf_helper.actions.wait_stable", side_effect=lambda read, *_: read()),
        ):
            window.popup.side_effect = [11, 12]
            operate(SimpleNamespace(pid=123, action="export-save", apply=True))
        self.assertEqual(["switch", "popup", "click", "popup"], [call[0] for call in order.mock_calls])
        window.click.assert_called_once_with(11, "export-save")

    def test_ctrl_a_only_after_a_result_row_has_focus(self):
        window = Mock()
        window.result_row.return_value = (31, (400, 10))
        with (
            patch("wd_xrf_helper.actions.wait_stable", side_effect=lambda read, *_: read()),
            patch("wd_xrf_helper.actions.time.sleep"),
        ):
            window.has_focus.return_value = None
            with self.assertRaisesRegex(WorkflowError, "未取得焦点"):
                OperatorWindow.select_results(window, 4)
            window.keyboard.send_keys.assert_not_called()
            window.has_focus.return_value = True
            OperatorWindow.select_results(window, 4)
        window.click_at.assert_called_with(4, 31, (400, 10))
        window.keyboard.send_keys.assert_called_once_with("^a")

    def test_red_x_detector_rejects_a_red_square(self):
        x, y = 35, 100

        def red_cross(cx, cy):
            dx, dy = abs(cx - x), abs(cy - y)
            return 255 if max(dx, dy) <= 5 and abs(dx - dy) <= 1 else 0

        self.assertEqual((x, y), find_red_cross(red_cross, x + 6, y))
        self.assertIsNone(find_red_cross(lambda *_: 255, x, y))

    def test_direct_directory_keeps_existing_files_and_requires_valid_spx_for_clear(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            args = SimpleNamespace(output_root=root, flat_output=True, material="RB23001")
            self.assertEqual(root, planned_export_directory(args))
            spx = root / "7973-1 1.spx"
            spx.write_text("not an SPX", encoding="utf-8")
            with self.assertRaisesRegex(WorkflowError, "SPX"):
                verify_saved_spectra(root, "7973-1", 1)
            spx.write_text('<TRTSpectrum><ClassInstance Type="TRTSpectrum" Name="7973-1 1">'
                           '<Channels>1,2,3</Channels></ClassInstance></TRTSpectrum>', encoding="utf-8")
            verify_saved_spectra(root, "7973-1", 1)
            self.assertTrue(spx.exists())

    @patch("builtins.print")
    def test_planned_target_stays_fixed_when_verified_x_is_rounded(self, _):
        window = Mock()
        x, y, z = window.stage_fields.return_value = [Mock(), Mock(), Mock()]
        x.window_text.side_effect = ("119.370", "119.872")
        y.window_text.return_value = "79.344"
        z.window_text.return_value = "112.509"
        args = SimpleNamespace(actual_x="119.372", step_x="0.5", x_min="118",
                               x_max="120", max_step="0.510", apply=True)
        move_stage(window, 4, args, verified_x=decimal("119.37"))
        x.set_edit_text.assert_called_once_with("119.872")
        window.click.assert_called_once_with(4, "stage-go")
