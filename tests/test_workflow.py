import json
from pathlib import Path
import tempfile
import unittest

from wd_xrf_helper.core import Workflow, WorkflowError, load_batch
from wd_xrf_helper.simulation import simulate_point


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        example = Path(__file__).resolve().parents[1] / "examples"
        batch = json.loads((example / "batch.json").read_text(encoding="utf-8"))
        self.batch = self.root / "batch.json"
        self.batch.write_text(json.dumps(batch), encoding="utf-8")
        (self.root / "points.csv").write_bytes((example / "points.csv").read_bytes())
        self.database = self.root / "queue.sqlite3"
        self.workflow = Workflow(self.database)
        self.addCleanup(lambda: self.workflow.close())
        self.spec = load_batch(self.batch, simulated=True)
        self.run = self.spec["run_id"]
        self.project = Path(self.spec["project"])
        self.workflow.create(self.spec)

    def start(self):
        workflow = self.workflow
        current = workflow.current(self.run)
        point = current["point"]
        actual = [point["x_mm"], point["y_mm"], self.spec["stage"]["z"]]
        workflow.configure(self.run, "operator")
        workflow.request_move(self.run, "operator")
        with self.assertRaisesRegex(WorkflowError, "公差"):
            workflow.confirm_position(self.run, "operator", ("20", "20", "20"))
        workflow.confirm_position(self.run, "operator", actual)
        workflow.request_acquisition(self.run, "operator", actual, [])
        workflow.observe_running(self.run, "operator")
        return [f"{current['prefix']}_{i}" for i in range(1, 4)]

    def reopen(self):
        self.workflow.close()
        self.workflow = Workflow(self.database)
        self.workflow.recover()

    def test_two_points_and_exports(self):
        simulate_point(self.workflow, self.run)
        self.assertEqual("P002", self.workflow.current(self.run)["point"]["point_id"])
        simulate_point(self.workflow, self.run)
        self.assertEqual("COMMITTED", self.workflow.current(self.run)["state"])
        spectra = json.loads(self.project.read_text())
        self.assertEqual(6, len(set(spectra)))
        manifest = self.root / "manifest.csv"
        self.workflow.manifest(self.run, manifest)
        self.assertEqual(3, len(manifest.read_text(encoding="utf-8-sig").splitlines()))

    def test_rejects_incomplete_duplicate_and_gapped_spectra(self):
        names = self.start()
        for bad in (names[:2], [names[0], names[0], names[2]], [*names[:2], names[2][:-1] + "4"]):
            with self.assertRaisesRegex(WorkflowError, "核验"):
                self.workflow.confirm_spectra(self.run, "operator", bad)
        self.assertEqual("ACQUIRING", self.workflow.current(self.run)["state"])

    def test_restart_does_not_replay_acquisition(self):
        names = self.start()
        self.reopen()
        self.assertEqual("REVIEW_REQUIRED", self.workflow.current(self.run)["state"])
        with self.assertRaises(WorkflowError):
            self.workflow.request_acquisition(self.run, "operator", (), [])
        self.workflow.confirm_spectra(self.run, "operator", names)
        self.assertEqual("ACQUIRED", self.workflow.current(self.run)["state"])

    def test_restart_after_project_save_recovers_only_export(self):
        names = self.start()
        self.workflow.confirm_spectra(self.run, "operator", names)
        self.workflow.request_save(self.run, "operator")
        self.project.write_text(json.dumps(names), encoding="utf-8")
        self.reopen()
        self.workflow.verify_project(self.run, "operator")
        with self.assertRaisesRegex(WorkflowError, "导出"):
            self.workflow.commit(self.run, "operator")
        export = Path(self.workflow.current(self.run)["detail"]["export_dir"]) / "point.json"
        export.parent.mkdir(parents=True)
        export.write_text(json.dumps(names), encoding="utf-8")
        self.workflow.commit(self.run, "operator", [export])
        self.assertEqual("P002", self.workflow.current(self.run)["point"]["point_id"])

    def test_deferred_spectrum_count_still_gates_commit(self):
        names = self.start()
        self.workflow.defer_spectrum_verification(self.run, "operator")
        self.workflow.request_save(self.run, "operator")
        self.project.write_text(json.dumps(names), encoding="utf-8")
        self.workflow.verify_project(self.run, "operator")
        with self.assertRaisesRegex(WorkflowError, "独立光谱"):
            self.workflow.commit(self.run, "operator")
        self.workflow.confirm_spectra(self.run, "operator", names, from_disk=True)
        self.assertEqual(names, self.workflow.current(self.run)["detail"]["spectra"])

    def test_unchanged_project_cannot_commit_second_point(self):
        simulate_point(self.workflow, self.run)
        names = self.start()
        self.workflow.confirm_spectra(self.run, "operator", names)
        self.workflow.request_save(self.run, "operator")
        with self.assertRaisesRegex(WorkflowError, "保存前"):
            self.workflow.verify_project(self.run, "operator")

    def test_no_implicit_sample_id_coercion(self):
        spec = json.loads(self.batch.read_text())
        spec["sample_id"] = "COM1"
        self.batch.write_text(json.dumps(spec))
        with self.assertRaisesRegex(WorkflowError, "保留名称"):
            load_batch(self.batch, simulated=True)


if __name__ == "__main__":
    unittest.main()
