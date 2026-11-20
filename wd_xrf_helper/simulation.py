"""Deterministic fake Bruker results for offline use."""

import json
import os
from pathlib import Path

from .core import WorkflowError


def simulate_point(workflow, run):
    current = workflow.current(run)
    spec = current["spec"]
    if not spec["simulated"] or current["state"] != "QUEUED":
        raise WorkflowError("仅可在模拟批次的待执行点模拟")
    point, operator = current["point"], "SIMULATOR"
    actual = [point["x_mm"], point["y_mm"], spec["stage"]["z"]]
    project = Path(spec["project"])
    old = json.loads(project.read_text(encoding="utf-8")) if project.exists() else []
    workflow.configure(run, operator)
    workflow.request_move(run, operator)
    workflow.confirm_position(run, operator, actual)
    workflow.request_acquisition(run, operator, actual, old)
    workflow.observe_running(run, operator)
    names = [f"{current['prefix']}_{number:03d}" for number in range(1, spec["count"] + 1)]
    workflow.confirm_spectra(run, operator, names)
    workflow.request_save(run, operator)
    partial = project.parent / (project.name + ".tmp")
    with partial.open("x", encoding="utf-8") as handle:
        json.dump(old + names, handle)
    os.replace(partial, project)
    workflow.verify_project(run, operator)
    exports = []
    if spec["mode"] == "project_and_export":
        export_dir = Path(workflow.current(run)["detail"]["export_dir"])
        export_dir.mkdir(parents=True)
        export = export_dir / "spectra.simulation.json"
        export.write_text(json.dumps(names), encoding="utf-8")
        exports.append(export)
    workflow.commit(run, operator, exports)
