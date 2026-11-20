import subprocess
import unittest
from unittest.mock import Mock, patch

from wd_xrf_helper import probe


class Element:
    class_name = "TPanel"
    control_id = 3
    process_id = 12

    def __init__(self, name, handle, children=(), runtime_id=None):
        self.name = name
        self.handle = handle
        self.runtime_id = runtime_id
        self.children = Mock(return_value=children)


class ProbeTest(unittest.TestCase):
    def test_does_not_descend_and_skips_aliases(self):
        field = Element("field", 2)
        duplicate = Element("duplicate", 2)
        root = Element("root", 1, [field, duplicate])
        foreign = Element("foreign", 3)
        foreign.process_id = 99
        output = []
        probe.print_tree([root, foreign], 12, "win32", 1, 10, output.append)
        self.assertEqual(3, len(output))
        self.assertIn("name='field'", output[1])
        field.children.assert_not_called()
        foreign.children.assert_not_called()

    def test_output_limit_stops_before_another_windows_call(self):
        child = Element("child", 2)
        root = Element("root", 1, [child])
        output = []
        probe.print_tree([root], 12, "win32", 3, 1, output.append)
        root.children.assert_not_called()
        self.assertIn("上限", output[-1])

    def test_uia_runtime_ids_distinguish_nodes_sharing_a_handle(self):
        first = Element("first", 1, runtime_id=(1, 1))
        second = Element("second", 1, runtime_id=(1, 2))
        output = []
        probe.print_tree([first, first, second], 12, "uia", 0, 10, output.append)
        self.assertEqual(3, len(output))
        self.assertIn("name='second'", output[1])

    def test_watchdog_returns_timeout_code(self):
        with (
            patch.object(probe.sys, "platform", "win32"),
            patch.object(probe.sys, "stderr"),
            patch.object(probe.subprocess, "run", side_effect=subprocess.TimeoutExpired("probe", 5)) as run,
        ):
            result = probe.inspect(12, "win32", 1, 10, 5, "Demo")
        self.assertEqual(124, result)
        self.assertEqual(5, run.call_args.kwargs["timeout"])
        self.assertEqual("Demo", run.call_args.args[0][-1])
