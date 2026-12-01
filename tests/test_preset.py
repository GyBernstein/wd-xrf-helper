from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from wd_xrf_helper.core import WorkflowError
from wd_xrf_helper.preset import INTEGER_CLASS, NAME_CLASS, fill_fields, locate_fields


def field(text, handle=1):
    control = Mock(handle=handle)
    control.window_text.return_value = text
    control.is_visible.return_value = True
    control.is_enabled.return_value = True
    control.set_edit_text.side_effect = lambda value: setattr(control.window_text, "return_value", value)
    return control


class PresetTest(unittest.TestCase):
    def test_count_is_above_pause_even_if_enumerated_second(self):
        name = field("7973", 1)
        number = field("8", 2)
        count = field("3", 3)
        pause = field("0", 4)
        frame = Mock(handle=5)
        panel = Mock(handle=6)
        for control, top in ((count, 10), (pause, 30)):
            control.parent.return_value = panel
            control.rectangle.return_value = SimpleNamespace(top=top, bottom=top + 10, left=20)
        panel.children.return_value = [pause, count]
        frame.descendants.side_effect = lambda class_name: {NAME_CLASS: [name], INTEGER_CLASS: [number]}[class_name]
        dialog = Mock()
        dialog.descendants.side_effect = lambda class_name: {"TObjectNameFrame": [frame], "TPanel": [panel]}[class_name]
        self.assertEqual({"Name": name, "Number": number, "Count": count, "Pause": pause},
                         locate_fields(dialog))

    @patch("builtins.print")
    def test_preview_and_apply_leave_pause_unchanged(self, _):
        fields = {"Name": field("7973"), "Count": field("5"), "Number": field("8"), "Pause": field("0")}
        fill_fields(fields, "7973-2", 3, False, 12, lambda: 12)
        for control in fields.values():
            control.set_edit_text.assert_not_called()
        fill_fields(fields, "7973-2", 3, True, 12, lambda: 12)
        fields["Pause"].set_edit_text.assert_not_called()
        self.assertEqual(["7973-2", "3", "1", "0"], [ctrl.window_text() for ctrl in fields.values()])

    @patch("builtins.print")
    def test_background_popup_blocks_writes(self, _):
        fields = {"Name": field("7973"), "Count": field("3"), "Number": field("1")}
        with self.assertRaisesRegex(WorkflowError, "前台"):
            fill_fields(fields, "7973-2", 3, True, 12, lambda: 13)
        fields["Name"].set_edit_text.assert_not_called()

    @patch("builtins.print")
    def test_each_point_resets_cycle_number_even_if_already_displaying_one(self, _):
        fields = {"Name": field("7973-1"), "Count": field("3"), "Number": field("1")}
        fill_fields(fields, "7973-2", 3, True, 12, lambda: 12)
        fields["Name"].set_edit_text.assert_called_once_with("7973-2")
        fields["Number"].set_edit_text.assert_called_once_with("1")
