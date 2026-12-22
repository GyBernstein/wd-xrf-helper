from contextlib import nullcontext
from datetime import date
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from wd_xrf_helper.actions import (
    ANCHORS, OperatorWindow, anchor_point, calculate_stage_target, export_directory,
    find_red_cross, move_stage, operate, planned_export_directory, popup_panel_point, save_folder_item, save_spectra,
    focus_control, ok_caption_center, selected_names, verify_saved_spectra,
)
from wd_xrf_helper.core import WorkflowError, decimal
from wd_xrf_helper.exports import archive_directory, archive_existing_point, archive_saved_group
from wd_xrf_helper.watch_point import SpectrumFiles


class PointActionsTest(unittest.TestCase):
    def test_rebases_acquire_to_toolbar_and_rejects_unfamiliar_layout(self):
        rect = (571, 465, 1081, 516)
        self.assertEqual((845, 496), anchor_point(ANCHORS["acquire"], rect))
        self.assertEqual((856, 508), anchor_point(ANCHORS["acquire"], (582, 477, 1092, 528)))
        self.assertIsNone(anchor_point(ANCHORS["acquire"], (571, 465, 900, 516)))

    def test_settings_ok_locates_the_footer_across_widths_and_rejects_ambiguity(self):
        window = Mock()
        window.children.return_value = [13, 14]
        window.match_lineage.side_effect = lambda handle, _: handle in (13, 14)
        window.gui.GetParent.return_value = 12
        for width in (359, 366, 389, 479, 535, 539, 540, 541, 543, 554, 800, 1300, 396):
            with self.subTest(width=width):
                rects = {13: (778, 1341, 778 + width, 1374), 14: (778, 1000, 778 + width, 1033),
                         12: (774, 456, 782 + width, 1377)}
                window.gui.GetWindowRect.side_effect = rects.__getitem__
                handle, (x, y) = OperatorWindow.locate(window, 4, "settings-ok")
                self.assertEqual(13, handle)
                self.assertTrue(930 <= x <= 950 and 1353 <= y <= 1357)
        rects[4] = (773, 455, 1179, 1380)
        rects[13] = rects[14]
        with self.assertRaisesRegex(WorkflowError, "0 个候选"):
            OperatorWindow.locate(window, 4, "settings-ok")
        rects[13] = rects[14] = (778, 1341, 1174, 1374)
        with self.assertRaisesRegex(WorkflowError, "2 个候选"):
            OperatorWindow.locate(window, 4, "settings-ok")

    @patch("builtins.print")
    def test_settings_ok_clicks_the_caption_on_both_reported_wide_footers(self, _):
        window = Mock()
        window.children.return_value = [13, 14, 15]
        window.match_lineage.return_value = True
        window.gui.GetParent.return_value = 12
        window.locate.side_effect = lambda root, action: OperatorWindow.locate(window, root, action)
        window.popup.return_value = None

        def pixel(x, y):
            return 0x222222 if 923 <= x <= 939 and 1354 <= y <= 1361 else 0xEEEEEE

        # Point 10 (write and verify), point 11, then the Count=100 run.
        for right in (1313, 1317, 1321, 1332):
            rects = {4: (773, 455, right + 5, 1380), 12: (774, 456, right + 4, 1377),
                     13: (778, 1341, right, 1374), 14: (778, 1158, right, 1346),
                     15: (778, 1048, right, 1158)}
            window.gui.GetWindowRect.side_effect = rects.__getitem__
            window.click_at.reset_mock()
            with self.subTest(right=right), patch(
                    "wd_xrf_helper.actions.screen_pixels", return_value=nullcontext(pixel)):
                OperatorWindow.click(window, 4, "settings-ok")
                window.click_at.assert_called_once_with(4, 13, (931, 1357))

    def test_wide_settings_probe_uses_left_column_and_checks_ownership(self):
        window = Mock()
        window.children.return_value = []
        window.match_lineage.return_value = True
        window.gui.WindowFromPoint.return_value = 13
        window.gui.GetParent.side_effect = {13: 12, 12: 4}.__getitem__
        window.gui.GetWindowRect.side_effect = {
            4: (773, 455, 1605, 1380), 12: (774, 456, 1604, 1377),
            13: (778, 1341, 1600, 1374)}.__getitem__
        self.assertEqual((13, (932, 1357)), OperatorWindow.locate(window, 4, "settings-ok"))
        window.gui.WindowFromPoint.assert_called_once_with((932, 1356))
        window.gui.GetParent.side_effect = {13: 12, 12: 5}.__getitem__
        with self.assertRaisesRegex(WorkflowError, "0 个候选"):
            OperatorWindow.locate(window, 4, "settings-ok")

    def test_wide_footer_can_have_a_centered_caption_but_must_span_its_parent(self):
        rect = (778, 1341, 1478, 1374)
        self.assertEqual((1128, 1357), ok_caption_center(
            rect, lambda x, y: 0 if 1120 <= x <= 1136 and 1353 <= y <= 1361 else 0xEEEEEE))
        self.assertIsNone(popup_panel_point("settings-ok", rect, (774, 456, 1600, 1377)))
        self.assertIsNone(popup_panel_point("settings-ok", (778, 1158, 1478, 1374), (774, 456, 1482, 1377)))

    def test_ok_caption_stays_left_aligned_on_a_wider_form(self):
        rect = (778, 1341, 1257, 1374)
        def caption(x, y):
            return 0x222222 if 923 <= x <= 939 and 1354 <= y <= 1361 else 0xEEEEEE

        self.assertEqual((931, 1357), ok_caption_center(rect, caption))
        self.assertIsNone(ok_caption_center(rect, lambda x, y: 0xEEEEEE))
        self.assertIsNone(ok_caption_center(rect, lambda x, y: 0 if x == 1020 else caption(x, y)))

    @patch("builtins.print")
    def test_ok_retries_only_inside_the_same_visible_footer(self, _):
        window = Mock()
        window.locate.return_value = (13, (932, 1357))
        window.gui.GetWindowRect.return_value = (778, 1341, 1257, 1374)
        with (
            patch("wd_xrf_helper.actions.screen_pixels", return_value=nullcontext(lambda *_: 0xEEEEEE)),
            patch("wd_xrf_helper.actions.wait_stable", side_effect=lambda read, *_: read()),
        ):
            window.popup.return_value = None
            OperatorWindow.click(window, 4, "settings-ok")
            window.click_at.assert_called_once_with(4, 13, (932, 1357))
            window.click_at.reset_mock()
            window.popup.return_value = 4
            OperatorWindow.click(window, 4, "settings-ok")
            self.assertEqual([(932, 1357), (950, 1357)], [c.args[2] for c in window.click_at.call_args_list])

    def test_export_save_uses_the_first_spectrum_save_from_the_new_probe(self):
        root, panel = (2125, 570, 2313, 1156), (2126, 571, 2311, 1154)
        self.assertEqual((2167, 676), popup_panel_point("export-save", panel, root))
        self.assertEqual((2170, 676), popup_panel_point(
            "export-save", (2126, 571, 2326, 1154), (2125, 570, 2328, 1156)))
        self.assertEqual((2170, 695), popup_panel_point(
            "export-save", (2126, 590, 2325, 1173), (2125, 589, 2326, 1175)))
        self.assertIsNone(popup_panel_point("export-save", (2126, 590, 2325, 873), (2125, 589, 2326, 875)))
        self.assertEqual((2155, 670), popup_panel_point(
            "export-save", (2116, 571, 2294, 1119), (2115, 570, 2296, 1121)))
        self.assertIsNone(popup_panel_point("export-save", (2126, 620, 2311, 1154), root))
        window = Mock()
        window.children.return_value = []
        window.match_lineage.return_value = True
        window.gui.WindowFromPoint.return_value = 2
        window.gui.GetParent.return_value = 1
        window.gui.GetWindowRect.side_effect = {1: root, 2: panel}.__getitem__
        self.assertEqual((2, (2167, 676)), OperatorWindow.locate(window, 1, "export-save"))

    @patch("builtins.print")
    def test_stage_read_is_independent_and_never_sends_input(self, _):
        window = Mock()
        window.running.return_value = False
        window.stage_position.return_value = ("129.64", "75.10", "111.43")
        with (
            patch("wd_xrf_helper.actions.OperatorWindow", return_value=window),
            patch("wd_xrf_helper.actions.time.sleep"),
        ):
            operate(SimpleNamespace(pid=123, action="stage-read", apply=True))
        window.stage_position.assert_called_once()
        window.click.assert_not_called()
        window.stage_fields.assert_not_called()

    def test_stage_close_uses_the_new_footer_probe(self):
        self.assertEqual((385, 885), anchor_point(ANCHORS["stage-close"], (156, 849, 609, 912)))

    def test_save_targets_upper_button_in_the_observed_footer(self):
        dialog = (70, 30, 2490, 1350)
        panel = (2209, 1179, 2482, 1342)
        self.assertEqual((2397, 1232), popup_panel_point("save-confirm", panel, dialog))
        self.assertIsNone(popup_panel_point("save-confirm", (1900, 1179, 2173, 1342), dialog))

    def test_setting_uses_keyboard_then_tab_in_the_verified_edit_control(self):
        window = Mock()
        edit = Mock(handle=31)
        edit.window_text.return_value = "1"
        window.gui.GetWindowRect.return_value = (10, 20, 180, 44)
        window.has_focus.return_value = False
        with patch("wd_xrf_helper.actions.wait_stable", side_effect=lambda read, *_: read() or None):
            with self.assertRaisesRegex(WorkflowError, "焦点"):
                OperatorWindow.type_setting(window, 4, edit, "1")
        window.keyboard.send_keys.assert_not_called()
        window.has_focus.return_value = True
        edit.window_text.side_effect = ["7", "1"]
        with patch("wd_xrf_helper.actions.wait_stable", side_effect=lambda read, *_: read() or None):
            OperatorWindow.type_setting(window, 4, edit, "1")
        window.click_at.assert_called_with(4, 31, (20, 32))
        self.assertEqual([("^a",), ("1",), ("{HOME}+{END}",), ("1",), ("{TAB}",)],
                         [entry.args for entry in window.keyboard.send_keys.call_args_list])

    def test_spectrum_name_preserves_input_case_when_supported_and_accepts_casefold_readback(self):
        window = Mock()
        edit = Mock(handle=31)
        edit.window_text.return_value = "rb23002-7973-1"
        window.gui.GetClassName.return_value = "TFlatEdit.UnicodeClass"
        window.gui.GetWindowRect.return_value = (10, 20, 180, 44)
        window.has_focus.return_value = True
        with patch("wd_xrf_helper.actions.wait_stable", side_effect=lambda read, *_: read() or None):
            OperatorWindow.type_setting(window, 4, edit, "RB23002-7973-1")
        self.assertEqual(True, window.keyboard.send_keys.call_args_list[1].kwargs["vk_packet"])
        self.assertEqual(("{TAB}",), window.keyboard.send_keys.call_args.args)

    def test_save_tree_navigates_by_exact_drive_and_directory_components(self):
        def node(handle, label, *children):
            item = Mock(elem=handle)
            item.text.return_value = label
            item.children.return_value = list(children)
            return item

        folder = node(8, "1")
        point = node(7, "POINT", node(9, "10"), folder)
        drive = node(5, "DATA (D:)", node(6, "DATA", point))
        desktop = node(1, "Desktop", node(2, "This PC", node(3, "Local Disk (C:)"), drive))
        tree = Mock()
        tree.roots.return_value = [desktop, node(10, "DATA (D:)")]
        self.assertIs(folder, save_folder_item(tree, r"D:\DATA\POINT\1"))
        with self.assertRaisesRegex(WorkflowError, "0 个候选"):
            save_folder_item(tree, r"D:\DATA\POINT\11")

    def test_foreground_accepts_the_observed_point_mode_owner_but_checks_enabled(self):
        window = Mock(main=1)
        window.gui.GetForegroundWindow.return_value = 2
        window.gui.GetParent.return_value = 2
        window.gui.GetClassName.return_value = "TModeSelectForm.UnicodeClass"
        window.gui.IsWindowEnabled.return_value = True
        OperatorWindow.check_foreground(window, 1)
        window.gui.IsWindowEnabled.return_value = False
        with self.assertRaisesRegex(WorkflowError, "目标启用=False"):
            OperatorWindow.check_foreground(window, 1)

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

    def test_save_accepts_only_the_expected_stems_when_extensions_are_hidden(self):
        names = [f"T002-7973-1 {i}" for i in (1, 2, 3)]
        expected = {name.lower() + ".spx" for name in names}
        self.assertEqual(names, selected_names(" ".join(f'"{name}"' for name in names), expected))
        self.assertEqual([names[0]], selected_names(names[0], {"t002-7973-1 1.spx"}))
        for invalid in ("T002-7973-1 1.txt", "T002-7973-1 1.spx.spx", "T002-7973-2 1"):
            with self.assertRaises(WorkflowError):
                selected_names(invalid, {"t002-7973-1 1.spx"})

    def test_save_selection_rejects_missing_foreign_and_duplicate_files(self):
        expected = {"7973-1 1.spx", "7973-1 2.spx"}
        self.assertEqual(["7973-1 1.spx", "7973-1 2.spx"],
                         selected_names('"7973-1 1.spx""7973-1 2.spx"', expected))
        for text in ('"7973-1 1.spx"', '"7973-1 1.spx""7973-2 2.spx"',
                     '"7973-1 1.spx""7973-1 1.spx"', '"..\\7973-1 1.spx""7973-1 2.spx"'):
            with self.subTest(text=text), self.assertRaises(WorkflowError):
                selected_names(text, expected)

    @patch("builtins.print")
    def test_save_selects_target_folder_and_restores_only_original_basenames(self, _):
        names = ["7973-1 1.spx", "7973-1 2.spx"]
        with tempfile.TemporaryDirectory() as folder:
            expected = export_directory(folder, "RB23001")
            window = Mock()
            window.popup.return_value = None
            window.gui.GetWindowText.return_value = ""
            window.wrap.return_value.window_text.return_value = "Bruker Nano spectra (*.spx)"
            window.children.side_effect = ([12], [13])
            field = window.edit.return_value
            basenames = "".join(f'"{name}"' for name in names)
            field.window_text.side_effect = (basenames, "", basenames)
            args = SimpleNamespace(pid=123, output_root=folder, material="RB23001", spectrum_name="7973-1",
                                   count=2, save_timeout=5, apply=True, flat_output=False)

            def click(*_):
                for name in names:
                    (expected / name).write_bytes(b"test")

            window.click.side_effect = click
            with patch("wd_xrf_helper.actions.wait_stable", side_effect=lambda read, *_: read()):
                save_spectra(window, 4, args)
            window.select_save_folder.assert_called_once_with(4, expected)
            field.set_edit_text.assert_called_once_with(basenames)
            window.click.assert_called_once_with(4, "save-confirm")

    @patch("builtins.print")
    def test_save_search_moves_only_a_new_verified_group(self, _):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            target = root / "target"
            source = root / "current"
            target.mkdir()
            source.mkdir()
            unrelated = source / "old.spx"
            unrelated.write_text("old", encoding="utf-8")
            window = Mock()
            window.popup.return_value = None
            window.wrap.return_value.window_text.return_value = "Bruker Nano spectra (*.spx)"
            window.children.return_value = [13]
            window.edit.return_value.window_text.return_value = "7973-1 1.spx"
            window.select_save_folder.side_effect = WorkflowError("目录树未响应")
            args = SimpleNamespace(pid=123, output_root=target, material="RB23001", spectrum_name="7973-1",
                                   count=1, save_timeout=5, apply=True, flat_output=True, save_search_root=root)
            spectrum = source / "7973-1 1.spx"
            spectrum.write_text("old same name", encoding="utf-8")
            with self.assertRaisesRegex(WorkflowError, "备用搜索范围已有"):
                save_spectra(window, 4, args)
            window.click.assert_not_called()
            spectrum.unlink()

            def write(*_):
                spectrum.write_text('<TRTSpectrum><ClassInstance Type="TRTSpectrum" Name="7973-1 1">'
                                    '<Channels>1,2</Channels></ClassInstance></TRTSpectrum>', encoding="utf-8")

            window.click.side_effect = write
            with patch("wd_xrf_helper.actions.wait_stable", side_effect=lambda read, *_: read()):
                save_spectra(window, 4, args)
            verify_saved_spectra(target, "7973-1", 1)
            self.assertFalse(spectrum.exists())
            self.assertTrue(unrelated.is_file())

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

    def test_focus_control_detaches_even_when_setfocus_fails(self):
        user = Mock()
        user.SetFocus.side_effect = RuntimeError("focus failed")
        with (
            patch("ctypes.WinDLL", create=True, return_value=user),
            patch("threading.get_native_id", return_value=50),
            self.assertRaisesRegex(RuntimeError, "focus failed"),
        ):
            focus_control(31, 72)
        self.assertEqual([(50, 72, True), (50, 72, False)],
                         [call.args for call in user.AttachThreadInput.call_args_list])

    def grid_window(self):
        window = OperatorWindow.__new__(OperatorWindow)
        window.main, window.pid, window.thread_id = 4, 15, 72
        window.gui, window.process, window.keyboard = Mock(), Mock(), Mock()
        window.gui.GetWindowRect.return_value = (613, 1289, 1797, 1368)
        window.gui.GetClassName.side_effect = {41: "TRTSpcChart.UnicodeClass", 4: "TMainClientForm.UnicodeClass",
                                               42: "TFlatEdit.UnicodeClass", 6: "ConsoleWindowClass"}.__getitem__
        window.gui.WindowFromPoint.return_value = 31
        window.gui.GetForegroundWindow.return_value = 4
        window.gui.IsChild.return_value = True
        window.process.GetWindowThreadProcessId.return_value = (72, 15)
        window.running = Mock(return_value=False)
        window.result_grid = Mock(return_value=31)
        window.focused_handle = Mock(return_value=41)
        window.mouse = Mock()
        return window

    @patch("builtins.print")
    @patch("wd_xrf_helper.actions.time.sleep")
    @patch("wd_xrf_helper.actions.wait_stable", side_effect=lambda read, *_: read() or None)
    def test_console_foreground_and_active_first_row_recover_on_second_row(self, *_):
        window = self.grid_window()
        window.gui.GetForegroundWindow.return_value = 6

        def foreground(handle):
            window.gui.GetForegroundWindow.return_value = handle

        def click(button, coords):
            if coords[1] == 1320:
                window.focused_handle.return_value = 31

        window.gui.SetForegroundWindow.side_effect = foreground
        window.mouse.click.side_effect = click
        with patch("wd_xrf_helper.actions.focus_control") as force:
            window.select_results(4)
        window.gui.SetForegroundWindow.assert_called_once_with(4)
        self.assertEqual(2, window.mouse.click.call_count)
        force.assert_not_called()
        window.keyboard.send_keys.assert_called_once_with("^a")

    @patch("builtins.print")
    @patch("wd_xrf_helper.actions.time.sleep")
    @patch("wd_xrf_helper.actions.wait_stable", side_effect=lambda read, *_: read() or None)
    def test_chart_focus_reassigned_and_verified_before_ctrl_a(self, *_):
        window = self.grid_window()
        with patch("wd_xrf_helper.actions.focus_control",
                   side_effect=lambda handle, _: setattr(window.focused_handle, "return_value", handle)) as force:
            window.select_results(4)
        force.assert_called_once_with(31, 72)
        window.keyboard.send_keys.assert_called_once_with("^a")

    @patch("builtins.print")
    @patch("wd_xrf_helper.actions.wait_stable", side_effect=lambda read, *_: read() or None)
    def test_never_send_ctrl_a_to_chart_edit_or_obscured_grid(self, *_):
        for focus, hit, retries in ((41, 31, 1), (42, 31, 0), (41, 6, 0)):
            window = self.grid_window()
            window.focused_handle.return_value = focus
            window.gui.WindowFromPoint.return_value = hit
            with patch("wd_xrf_helper.actions.focus_control") as force, self.assertRaises(WorkflowError):
                window.select_results(4)
            self.assertEqual(retries, force.call_count)
            window.keyboard.send_keys.assert_not_called()

    @patch("builtins.print")
    def test_clear_with_long_list_scrollbar(self, _):
        window = Mock()
        window.result_grid.return_value = 2
        window.locate.return_value = (3, None)
        window.gui.GetParent.side_effect = {2: 4, 4: 5, 5: 6, 6: 7, 7: 8, 3: 8}.__getitem__
        window.gui.GetWindowRect.side_effect = {2: (613, 1289, 1797, 1368), 3: (1818, 516, 1863, 1371),
                                                4: (613, 1289, 1797, 1368)}.__getitem__
        window.running.return_value = False
        window.result_name_ink.side_effect = [160, 0]
        with (
            patch("wd_xrf_helper.actions.screen_pixels", return_value=nullcontext(window.get_pixel)),
            patch("wd_xrf_helper.actions.find_red_cross", return_value=(1840, 1298)),
            patch("wd_xrf_helper.actions.wait_stable", side_effect=lambda read, *_: read() or None),
        ):
            OperatorWindow.clear_results(window, 1)
        window.click_at.assert_called_once_with(1, 3, (1840, 1298))
        window.gui.GetParent.side_effect = {2: 4, 4: 5, 5: 6, 6: 7, 7: 8, 3: 9}.__getitem__
        with self.assertRaisesRegex(WorkflowError, "间距=21"):
            OperatorWindow.clear_results(window, 1)
        window.click_at.assert_called_once()

    def test_dim_cross_with_scrollbar_and_multiple_candidates(self):
        centers = [(1470, 1038)]

        def pixel(x, y):
            for cx, cy in centers:
                if abs(x - cx) == abs(y - cy) <= 3:
                    return 0x0E05A0
            return 0xEEEEEE

        self.assertEqual((1470, 1038), find_red_cross(pixel, 1472, 1030, y_bounds=(1018, 1044)))
        centers.append((1470, 1021))
        self.assertIsNone(find_red_cross(pixel, 1472, 1038, bottom_anchor=1021))

    def test_caption_samples_text_only_and_ignores_obstruction(self):
        window = Mock()
        window.gui.GetWindowRect.return_value = (571, 465, 1081, 516)
        window.gui.WindowFromPoint.return_value = 42
        with patch("wd_xrf_helper.actions.screen_pixels", return_value=nullcontext(
                lambda x, y: 0 if y == 495 else 0xEEEEEE)):
            self.assertEqual(72, len(OperatorWindow.acquire_caption(window, 42)))
            window.gui.WindowFromPoint.return_value = 13
            self.assertIsNone(OperatorWindow.acquire_caption(window, 42))

    def test_red_x_detector_rejects_a_red_square(self):
        x, y = 35, 100

        def red_cross(cx, cy):
            dx, dy = abs(cx - x), abs(cy - y)
            return 255 if max(dx, dy) <= 5 and abs(dx - dy) <= 1 else 0

        self.assertEqual((x, y), find_red_cross(red_cross, x + 6, y))
        self.assertIsNone(find_red_cross(lambda *_: 255, x, y))

    @patch("builtins.print")
    def test_clear_checks_red_cross_disappears_even_when_grid_remains_visible(self, _):
        window = Mock()
        window.result_grid.return_value = 2
        window.locate.return_value = (3, None)
        window.gui.GetWindowRect.side_effect = {2: (606, 1280, 2121, 1367), 3: (2125, 516, 2170, 1371)}.__getitem__
        window.gui.WindowFromPoint.return_value = 3
        window.gui.GetDC.return_value = 1
        window.running.return_value = False
        window.result_name_ink.return_value = None
        with (
            patch("wd_xrf_helper.actions.screen_pixels", side_effect=lambda *_: nullcontext(window.get_pixel)),
            patch("wd_xrf_helper.actions.find_red_cross", return_value=(2145, 1296)),
            patch("wd_xrf_helper.actions.wait_stable", side_effect=lambda read, *_: read() or None),
        ):
            window.get_pixel.return_value = 0xFFFFFFFF
            with self.assertRaisesRegex(WorkflowError, "未能确认"):
                OperatorWindow.clear_results(window, 1)
            window.get_pixel.return_value = 0xEEEEEE
            OperatorWindow.clear_results(window, 1)
        window.click_at.assert_called_with(1, 3, (2145, 1296))

    @patch("builtins.print")
    def test_clear_accepts_blank_name_cells_when_the_red_cross_stays_visible(self, _):
        window = Mock()
        window.result_grid.return_value = 2
        window.locate.return_value = (3, None)
        window.gui.GetWindowRect.side_effect = {2: (606, 1280, 2121, 1367), 3: (2125, 516, 2170, 1371)}.__getitem__
        window.running.return_value = False
        window.result_name_ink.side_effect = [90, 0]
        window.get_pixel.return_value = 255
        with (
            patch("wd_xrf_helper.actions.screen_pixels", return_value=nullcontext(window.get_pixel)),
            patch("wd_xrf_helper.actions.find_red_cross", return_value=(2145, 1296)),
            patch("wd_xrf_helper.actions.wait_stable", side_effect=lambda read, *_: read() or None),
        ):
            OperatorWindow.clear_results(window, 1)
            window.result_name_ink.side_effect = [90, 85]
            window.get_pixel.return_value = 0xEEEEEE
            with self.assertRaisesRegex(WorkflowError, "90 → 85"):
                OperatorWindow.clear_results(window, 1)
        self.assertEqual(2, window.click_at.call_count)
        window.click_at.assert_called_with(1, 3, (2145, 1296))

    def test_grid_sample_handles_short_empty_row_and_obstruction(self):
        window = Mock()
        window.gui.GetWindowRect.return_value = (613, 1289, 2121, 1307)
        window.gui.WindowFromPoint.return_value = 2
        with patch("wd_xrf_helper.actions.screen_pixels", return_value=nullcontext(lambda *_: 0xDADADA)):
            self.assertEqual(0, OperatorWindow.result_name_ink(window, 2))
            window.gui.WindowFromPoint.return_value = 3
            self.assertIsNone(OperatorWindow.result_name_ink(window, 2))

    @patch("builtins.print")
    def test_recover_stranded_flat_files_only_for_requested_point(self, _):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            other = root / "t005-7973-2 1.spx"
            other.write_bytes(b"unrelated")
            for cycle in (1, 2):
                path = root / f"t005-7973-1 {cycle}.spx"
                path.write_text(f'<TRTSpectrum><ClassInstance Type="TRTSpectrum" Name="{path.stem}">'
                                '<Channels>1</Channels></ClassInstance></TRTSpectrum>', encoding="utf-8")
            archive_existing_point(root, "T005", "7973-1", 2)
            self.assertTrue(path.exists())
            with self.assertRaises(WorkflowError):
                archive_existing_point(root, "T005", "7973-1", 3, apply=True)
            with patch("wd_xrf_helper.exports.wait_stable", side_effect=lambda read, *_: read()):
                archive_existing_point(root, "T005", "7973-1", 2, apply=True)
            self.assertFalse(path.exists())
            self.assertTrue((root / "T005/7973-1/7973-1-2.spx").is_file())
            self.assertEqual(b"unrelated", other.read_bytes())
            with self.assertRaisesRegex(WorkflowError, "已存在"):
                archive_existing_point(root, "T005", "7973-1", 2, apply=True)

    def test_archive_renames_files_and_preserves_the_internal_spectrum_name(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            files = SpectrumFiles(root, "RB23002-7973-1", 2)
            originals = {}
            for cycle in (1, 2):
                path = root / f"rb23002-7973-1 {cycle}.spx"
                data = (f'<TRTSpectrum><ClassInstance Type="TRTSpectrum" Name="{path.stem}">'
                        '<Channels>1,2</Channels></ClassInstance></TRTSpectrum>').encode()
                path.write_bytes(data)
                originals[cycle] = data
            destination = archive_directory(root, "RB23002", "7973-1")
            archive_saved_group(files, destination)
            self.assertEqual(root / "RB23002" / "7973-1", destination)
            for cycle, expected in originals.items():
                self.assertEqual(expected, (destination / f"7973-1-{cycle}.spx").read_bytes())
            self.assertEqual({}, files.current_files())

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
        with patch("wd_xrf_helper.actions.wait_stable", side_effect=lambda read, *_: read()):
            move_stage(window, 4, args, verified_x=decimal("119.37"))
        x.set_edit_text.assert_called_once_with("119.872")
        window.click.assert_called_once_with(4, "stage-go")
