from contextlib import nullcontext
from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock, patch

from wd_xrf_helper.actions import OperatorWindow
from wd_xrf_helper.core import WorkflowError
from wd_xrf_helper.stage_digits import _TEMPLATES, read_stage_digits


def rendered_row(text):
    """Synthetic status line with separate characters and the measured font height."""
    points = {}
    left = 5
    for char in text:
        if char in _TEMPLATES:
            for i, value in enumerate(_TEMPLATES[char]):
                points[left + i % 8, 3 + i // 8] = 235 - 15 * value
            left += 10
        elif char == "m":
            for x in range(11):
                for y in range(3, 10):
                    if y == 3 or x % 5 == 0:
                        points[left + x, 3 + y] = 0
            left += 13
        else:
            for y in ((3, 4, 8, 9) if char == ":" else (8, 9)):
                points[left, 3 + y] = 0
            left += 4
    return lambda x, y: points.get((x, y), 235) * 0x010101


class StageDigitsTest(TestCase):
    def test_reads_full_status_and_rejects_partial_or_invalid_rows(self):
        rect = (0, 0, 377, 21)
        for x in ("200.00", "198.00", "196.00", "123.45"):
            row = rendered_row(f"X:{x}mmY:87.95mmZ:106.05mm")
            self.assertEqual(tuple(map(Decimal, (x, "87.95", "106.05"))), read_stage_digits(rect, row))
        for label in ("", "X:19800mmY:87.95mmZ:106.05mm", "X:198.00mmY:87.95mm",
                      "Y:198.00mmX:87.95mmZ:106.05mm"):
            self.assertIsNone(read_stage_digits(rect, rendered_row(label)))
        self.assertIsNone(read_stage_digits(rect, lambda *_: 0xFFFFFFFF))

    def test_native_status_match_precedes_windows_ocr_and_checks_occlusion(self):
        window = Mock(main=1)
        window.locate.return_value = (33, (166, 280))
        window.gui.GetWindowRect.return_value = (9, 209, 2552, 290)
        window.gui.WindowFromPoint.return_value = 33
        window.stage_accessible_position.return_value = None
        row = rendered_row("X:198.00mmY:87.95mmZ:106.05mm")
        with (
            patch("wd_xrf_helper.actions.screen_pixels",
                  return_value=nullcontext(lambda x, y: row(x - 183, y - 268))),
            patch("wd_xrf_helper.actions.read_stage_strip") as ocr,
        ):
            self.assertEqual(Decimal("198.00"), OperatorWindow.stage_position(window)[0])
            window.gui.WindowFromPoint.return_value = 7
            with self.assertRaisesRegex(WorkflowError, "遮挡"):
                OperatorWindow.stage_position(window)
        ocr.assert_not_called()
