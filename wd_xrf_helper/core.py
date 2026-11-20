"""Persistent, supervised Point Mode workflow."""

import csv
import hashlib
import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path


class WorkflowError(ValueError):
    pass


def identifier(value):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}", value):
        raise WorkflowError("标识须为 1–32 位字母、数字、下划线或连字符")
    if re.fullmatch(r"CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]", value, re.I):
        raise WorkflowError("标识不能使用 Windows 保留名称")
    return value


def decimal(value):
    try:
        number = Decimal(str(value))
    except InvalidOperation as exc:
        raise WorkflowError("坐标必须是十进制数") from exc
    if not number.is_finite() or abs(number) > 100000 or number.as_tuple().exponent < -8:
        raise WorkflowError("坐标超出支持的数值精度")
    return number


def load_batch(spec_path, simulated=False):
    spec_path = Path(spec_path).resolve()
    spec = json.loads(spec_path.read_text(encoding="utf-8-sig"))
    sample = identifier(spec["sample_id"])
    method = spec["measurement_method"].strip()
    count = spec.get("cycle_count", 100)
    if type(count) is not int or not 1 <= count <= 100 or not method:
        raise WorkflowError("循环次数应为 1–100，测量方法必填")
    stage = spec["stage"]
    fields = ("xmin", "xmax", "ymin", "ymax", "z", "xy_tolerance", "z_tolerance")
    limits = {key: decimal(stage[key]) for key in fields}
    precision = stage["precision"]
    if type(precision) is not int or not 0 <= precision <= 8:
        raise WorkflowError("坐标精度应为 0–8")
    if (limits["xmin"] >= limits["xmax"] or limits["ymin"] >= limits["ymax"]
            or limits["xy_tolerance"] < 0 or limits["z_tolerance"] < 0):
        raise WorkflowError("坐标范围或公差无效")
    points = []
    seen, coordinates = set(), set()
    with (spec_path.parent / spec["points_csv"]).open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        headers = set(reader.fieldnames or ())
        if not {"point_id", "x_mm", "y_mm"} <= headers or len(headers) != len(reader.fieldnames):
            raise WorkflowError("点表必须包含唯一列名 point_id,x_mm,y_mm")
        for row in reader:
            if None in row or not all(row.get(key) for key in ("point_id", "x_mm", "y_mm")):
                raise WorkflowError(f"点表第 {reader.line_num} 行缺少字段或存在多余列")
            key = identifier(row["point_id"].strip())
            x, y = decimal(row["x_mm"]), decimal(row["y_mm"])
            unit = Decimal(1).scaleb(-precision)
            if x != x.quantize(unit) or y != y.quantize(unit):
                raise WorkflowError(f"{key} 无法按载台配置精度表示")
            if not (limits["xmin"] <= x <= limits["xmax"] and limits["ymin"] <= y <= limits["ymax"]):
                raise WorkflowError(f"{key} 超出已确认的点位范围")
            if key.casefold() in seen:
                raise WorkflowError(f"重复点号 {key}")
            if (x, y) in coordinates and spec.get("allow_repeated_coordinates") is not True:
                raise WorkflowError(f"{key} 使用重复坐标，请核对点表")
            seen.add(key.casefold())
            coordinates.add((x, y))
            points.append({"point_id": key, "x_mm": format(x.quantize(unit), "f"),
                           "y_mm": format(y.quantize(unit), "f"), "remark": row.get("remark") or ""})
    if not points:
        raise WorkflowError("点表为空")
    suffix = ".simulation.json" if simulated else spec["project_extension"]
    mode = spec.get("output_mode", "project")
    if mode not in {"project", "project_and_export"} or not re.fullmatch(r"\.[A-Za-z0-9]+(?:\.[A-Za-z0-9]+)?", suffix):
        raise WorkflowError("保存模式或项目扩展名无效")
    run = datetime.now(timezone.utc).strftime("%Y%m%d_") + uuid.uuid4().hex[:12]
    root = (spec_path.parent / spec["output_root"]).resolve() / ("simulation" if simulated else "live") / run
    return {"run_id": run, "sample_id": sample, "method": method, "count": count, "points": points,
            "stage": {k: str(v) for k, v in limits.items()} | {"precision": precision},
            "project": str(root / (sample + suffix)), "mode": mode, "simulated": simulated}


def file_evidence(path):
    path = Path(path)
    if not path.is_file():
        return None
    with path.open("rb") as handle:
        before = path.stat()
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
        after = path.stat()
    if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
        raise WorkflowError("文件仍在变化，请等待原生保存结束")
    if not after.st_size:
        raise WorkflowError("产物为空")
    return {"path": str(path), "size": after.st_size, "mtime_ns": after.st_mtime_ns, "sha256": digest}


SCHEMA = """
CREATE TABLE IF NOT EXISTS run(id TEXT PRIMARY KEY, spec TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS attempt(
  run_id TEXT NOT NULL REFERENCES run(id), ordinal INTEGER NOT NULL, number INTEGER NOT NULL,
  state TEXT NOT NULL, detail TEXT NOT NULL, PRIMARY KEY(run_id, ordinal, number));
CREATE UNIQUE INDEX IF NOT EXISTS committed_point ON attempt(run_id, ordinal) WHERE state='COMMITTED';
CREATE TABLE IF NOT EXISTS event(
  id INTEGER PRIMARY KEY, run_id TEXT NOT NULL, ordinal INTEGER NOT NULL, number INTEGER NOT NULL,
  stamp TEXT NOT NULL, prior TEXT, state TEXT NOT NULL, action TEXT NOT NULL, evidence TEXT NOT NULL,
  FOREIGN KEY(run_id, ordinal, number) REFERENCES attempt(run_id, ordinal, number));
"""


class Workflow:
    def __init__(self, database):
        self.db = sqlite3.connect(database)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    def create(self, spec):
        project = Path(spec["project"])
        project.parent.mkdir(parents=True, exist_ok=False)
        with self.db:
            self.db.execute("INSERT INTO run VALUES(?,?)", (spec["run_id"], json.dumps(spec)))
            self._insert(spec["run_id"], 0, 1)

    def _insert(self, run, ordinal, number):
        self.db.execute("INSERT INTO attempt VALUES(?,?,?,'QUEUED','{}')", (run, ordinal, number))
        self._event(run, ordinal, number, None, "QUEUED", "queue", {})

    def _event(self, run, ordinal, number, old, new, action, evidence):
        self.db.execute("INSERT INTO event VALUES(NULL,?,?,?,?,?,?,?,?)",
                        (run, ordinal, number, datetime.now(timezone.utc).isoformat(), old, new,
                         action, json.dumps(evidence, ensure_ascii=False)))

    def runs(self):
        return [json.loads(row["spec"]) for row in self.db.execute("SELECT spec FROM run ORDER BY rowid DESC")]

    def current(self, run):
        row = self.db.execute(
            "SELECT * FROM attempt WHERE run_id=? ORDER BY ordinal DESC, number DESC LIMIT 1",
            (run,)).fetchone()
        spec = self.db.execute("SELECT spec FROM run WHERE id=?", (run,)).fetchone()
        if row is None or spec is None:
            raise WorkflowError("找不到批次")
        spec = json.loads(spec["spec"])
        point = spec["points"][row["ordinal"]]
        prefix = f"B{run.split('_')[-1]}_{spec['sample_id']}_{point['point_id']}_A{row['number']:02d}"
        return dict(row) | {"detail": json.loads(row["detail"]), "spec": spec, "point": point, "prefix": prefix}

    def _transition(self, current, state, action, **evidence):
        updated = current["detail"] | evidence
        key = (current["run_id"], current["ordinal"], current["number"])
        result = self.db.execute(
            "UPDATE attempt SET state=?,detail=? WHERE run_id=? AND ordinal=? AND number=? AND state=?",
            (state, json.dumps(updated, ensure_ascii=False), *key, current["state"]))
        if result.rowcount != 1:
            raise WorkflowError("尝试状态已变更，请刷新")
        self._event(*key, current["state"], state, action, evidence)

    def _at(self, run, *states):
        current = self.current(run)
        if current["state"] not in states:
            raise WorkflowError(f"当前阶段不允许该动作：{current['state']}")
        return current

    def configure(self, run, operator):
        current = self._at(run, "QUEUED")
        with self.db:
            self._transition(current, "CONFIGURED", "confirm_settings", operator=operator)

    def request_move(self, run, operator):
        current = self._at(run, "CONFIGURED")
        with self.db:
            self._transition(current, "MOVE_REQUESTED", "move_intent", operator=operator)

    def _position(self, current, coordinates):
        x, y, z = map(decimal, coordinates)
        stage, point = current["spec"]["stage"], current["point"]
        tolerance = decimal(stage["xy_tolerance"])
        if (abs(x - decimal(point["x_mm"])) > tolerance or abs(y - decimal(point["y_mm"])) > tolerance
                or abs(z - decimal(stage["z"])) > decimal(stage["z_tolerance"])):
            raise WorkflowError("实际坐标超出本点或 Z 的公差")
        return [str(x), str(y), str(z)]

    def confirm_position(self, run, operator, coordinates):
        current = self._at(run, "MOVE_REQUESTED", "REVIEW_REQUIRED")
        if current["state"] == "REVIEW_REQUIRED" and current["detail"].get("review_from") != "MOVE_REQUESTED":
            raise WorkflowError("当前待核对环节不是定位")
        actual = self._position(current, coordinates)
        with self.db:
            self._transition(current, "POSITIONED", "confirm_position", operator=operator, actual=actual)

    def request_acquisition(self, run, operator, coordinates, baseline):
        current = self._at(run, "POSITIONED")
        actual = self._position(current, coordinates)
        with self.db:
            self._transition(current, "START_REQUESTED", "acquire_intent", operator=operator,
                             baseline=list(baseline), actual=actual)

    def observe_running(self, run, operator):
        current = self._at(run, "START_REQUESTED", "REVIEW_REQUIRED")
        if current["state"] == "REVIEW_REQUIRED" and current["detail"].get("review_from") not in {
                "START_REQUESTED", "ACQUIRING"}:
            raise WorkflowError("当前待核对环节不是采集")
        with self.db:
            self._transition(current, "ACQUIRING", "observe_busy", operator=operator)

    def defer_spectrum_verification(self, run, operator):
        current = self._at(run, "ACQUIRING")
        with self.db:
            self._transition(current, "ACQUIRED", "observe_finished", operator=operator, spectra_pending=True)

    def confirm_spectra(self, run, operator, spectra, from_disk=False):
        current = self._saving(run) if from_disk else self._at(run, "ACQUIRING", "REVIEW_REQUIRED")
        if from_disk and not current["detail"].get("spectra_pending"):
            raise WorkflowError("当前尝试未标记谱数待落盘核对")
        if not from_disk and current["state"] == "REVIEW_REQUIRED" and current["detail"].get("review_from") not in {
                "START_REQUESTED", "ACQUIRING"}:
            raise WorkflowError("当前待核对环节不是采集")
        prefix = current["prefix"]
        canonical = [name.strip().casefold() for name in spectra if name.strip()]
        escaped = re.escape(prefix.casefold())
        pattern = re.compile(rf"{escaped}[ _-]?(\d+)")
        matches = [pattern.fullmatch(name) for name in canonical]
        count = current["spec"]["count"]
        baseline = {name.strip().casefold() for name in current["detail"].get("baseline", [])}
        numbers = sorted(int(match[1]) for match in matches if match)
        if (len(canonical) != count or len(set(canonical)) != count or baseline.intersection(canonical)
                or len(numbers) != count or numbers != list(range(numbers[0], numbers[0] + count))):
            raise WorkflowError("本点光谱未通过核验：请检查数量、前缀、连续编号与采集前基线")
        with self.db:
            self._transition(current, "SAVING" if from_disk else "ACQUIRED", "confirm_spectra",
                             operator=operator, spectra_pending=False, spectra=[name.strip() for name in spectra if name.strip()])

    def request_save(self, run, operator):
        current = self._at(run, "ACQUIRED", "REVIEW_REQUIRED")
        if current["state"] == "REVIEW_REQUIRED" and current["detail"].get("review_from") != "ACQUIRED":
            raise WorkflowError("当前待核对环节不是已采集待保存")
        spec = current["spec"]
        project = Path(spec["project"])
        export = project.parent / "exports" / current["point"]["point_id"] / f"A{current['number']:02d}"
        baseline = file_evidence(project)
        known = self.db.execute(
            "SELECT evidence FROM event WHERE run_id=? AND action='verify_project' ORDER BY id DESC LIMIT 1",
            (run,)).fetchone()
        if known:
            expected = json.loads(known["evidence"])["project_evidence"]
            if baseline != expected:
                raise WorkflowError("项目与最近核验的文件不一致，请先核对磁盘项目")
        elif baseline or current["ordinal"] != 0:
            raise WorkflowError("项目文件与批次首存状态不一致，请核对路径")
        if spec["mode"] == "project_and_export" and export.exists():
            raise WorkflowError("本次导出目标已存在，请核对冲突")
        with self.db:
            self._transition(current, "SAVING", "save_intent", operator=operator,
                             project_before=baseline, export_dir=str(export))

    def _saving(self, run):
        current = self._at(run, "SAVING", "REVIEW_REQUIRED")
        if current["state"] == "REVIEW_REQUIRED" and current["detail"].get("review_from") != "SAVING":
            raise WorkflowError("当前待核对环节不是保存")
        return current

    def verify_project(self, run, operator):
        current = self._saving(run)
        evidence = file_evidence(current["spec"]["project"])
        if not evidence:
            raise WorkflowError("指定位置没有项目文件")
        if evidence["sha256"] == (current["detail"].get("project_before") or {}).get("sha256"):
            raise WorkflowError("项目仍是保存前的版本")
        with self.db:
            self._transition(current, "SAVING", "verify_project", operator=operator, project_evidence=evidence)

    def commit(self, run, operator, exports=()):
        current = self._saving(run)
        detail, spec = current["detail"], current["spec"]
        if len(detail.get("spectra", [])) != spec["count"]:
            raise WorkflowError("本点独立光谱未核验")
        evidence = detail.get("project_evidence")
        if not evidence or evidence != file_evidence(spec["project"]):
            raise WorkflowError("请先在 Bruker 核验当前磁盘项目，再确认项目保存")
        export_evidence = []
        if spec["mode"] == "project_and_export":
            directory = Path(detail["export_dir"]).resolve()
            actual = {Path(path).resolve() for path in exports}
            if not actual or any(directory not in path.parents for path in actual):
                raise WorkflowError("请确认本次尝试目录内的导出文件")
            export_evidence = [file_evidence(path) for path in sorted(actual)]
            if any(item is None for item in export_evidence):
                raise WorkflowError("部分导出文件不存在")
        next_index = current["ordinal"] + 1
        with self.db:
            self._transition(current, "COMMITTED", "commit", operator=operator, exports=export_evidence)
            if next_index < len(spec["points"]):
                self._insert(run, next_index, 1)

    def pause(self, run, reason):
        current = self.current(run)
        if current["state"] not in {"COMMITTED", "REVIEW_REQUIRED"}:
            with self.db:
                self._transition(current, "REVIEW_REQUIRED", "pause", review_from=current["state"], reason=reason)

    def recover(self):
        for spec in self.runs():
            current = self.current(spec["run_id"])
            if current["state"] not in {"QUEUED", "COMMITTED", "REVIEW_REQUIRED"}:
                self.pause(spec["run_id"], "程序重启，核对 Bruker 当前状态后再继续")

    def resume_prepare(self, run, operator):
        current = self._at(run, "REVIEW_REQUIRED")
        if current["detail"].get("review_from") not in {"QUEUED", "CONFIGURED", "POSITIONED"}:
            raise WorkflowError("请先在实机核对此动作的结果")
        with self.db:
            self._transition(current, "QUEUED", "resume_prepare", operator=operator)

    def remeasure(self, run, operator):
        current = self._at(run, "REVIEW_REQUIRED")
        with self.db:
            self._transition(current, "ABANDONED", "new_attempt", operator=operator)
            self._insert(run, current["ordinal"], current["number"] + 1)

    def manifest(self, run, destination):
        current = self.current(run)
        rows = self.db.execute("SELECT * FROM attempt WHERE run_id=? ORDER BY ordinal,number", (run,))
        columns = ("point_id", "target_x_mm", "target_y_mm", "actual_x_mm", "actual_y_mm", "actual_z_mm",
                   "attempt", "expected", "observed", "state", "project", "exports", "operator", "last_update")
        with Path(destination).open("x", newline="", encoding="utf-8-sig") as handle:
            writer = csv.writer(handle)
            writer.writerow(columns)
            for row in rows:
                point = current["spec"]["points"][row["ordinal"]]
                detail = json.loads(row["detail"])
                timestamp = self.db.execute(
                    "SELECT stamp FROM event WHERE run_id=? AND ordinal=? AND number=? ORDER BY id DESC LIMIT 1",
                    (run, row["ordinal"], row["number"])).fetchone()["stamp"]
                operator = detail.get("operator", "")
                if operator.lstrip().startswith(("=", "+", "-", "@")):
                    operator = "'" + operator
                writer.writerow((point["point_id"], point["x_mm"], point["y_mm"],
                                 *detail.get("actual", ("", "", "")), row["number"],
                                 current["spec"]["count"], len(detail.get("spectra", [])), row["state"],
                                 (detail.get("project_evidence") or {}).get("path", ""),
                                 " | ".join(item["path"] for item in detail.get("exports", [])),
                                 operator, timestamp))
