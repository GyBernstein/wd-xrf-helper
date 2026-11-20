"""Entry points for desktop operation, offline simulation and Windows inspection."""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys

from .core import Workflow, WorkflowError, load_batch
from .probe import inspect
from .simulation import simulate_point


def default_data():
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "WD-XRF-Helper"
    return Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "wd-xrf-helper"


@contextmanager
def instance_lock():
    lockfile = default_data() / "instance.lock"
    lockfile.parent.mkdir(parents=True, exist_ok=True)
    with lockfile.open("a+b") as handle:
        if not handle.tell():
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise WorkflowError("此账号下已有一个运行实例") from exc
        yield


def main():
    parser = argparse.ArgumentParser(description="Bruker Point Mode 辅助工具")
    parser.add_argument("--database", type=Path, default=default_data() / "workflow.sqlite3")
    commands = parser.add_subparsers(dest="command")
    simulation = commands.add_parser("simulate", help="用模拟产物跑完一个批次")
    simulation.add_argument("batch", type=Path)
    probe = commands.add_parser("inspect", help="只读探测指定 Bruker 进程")
    probe.add_argument("--pid", required=True, type=int)
    probe.add_argument("--backend", choices=["uia", "win32"], required=True)
    probe.add_argument("--depth", type=int, default=3, help="子控件层数，默认为 3")
    probe.add_argument("--max-controls", type=int, default=120, help="最大输出项数（含窗口），默认为 120")
    probe.add_argument("--timeout", type=int, default=15, help="总体探测超时秒数，默认为 15")
    probe.add_argument("--window-title", help="只探测标题包含此文字的窗口，不区分大小写")
    args = parser.parse_args()
    if args.command == "inspect" and (
        args.pid <= 0 or not 0 <= args.depth <= 20 or args.max_controls <= 0 or args.timeout <= 0
    ):
        probe.error("PID、输出项数和超时必须为正数，深度必须为 0–20")
    try:
        if args.command == "inspect":
            return inspect(args.pid, args.backend, args.depth, args.max_controls,
                           args.timeout, args.window_title)
        database = args.database.resolve()
        database.parent.mkdir(parents=True, exist_ok=True)
        with instance_lock():
            if args.command == "simulate":
                workflow = Workflow(database)
                try:
                    spec = load_batch(args.batch, simulated=True)
                    workflow.create(spec)
                    run = spec["run_id"]
                    while workflow.current(run)["state"] != "COMMITTED":
                        simulate_point(workflow, run)
                    manifest = Path(spec["project"]).parent / "manifest.csv"
                    workflow.manifest(run, manifest)
                    print(json.dumps({"run": run, "points": len(spec["points"]), "manifest": str(manifest)},
                                     ensure_ascii=False))
                finally:
                    workflow.close()
            else:
                from .desktop import run_desktop
                run_desktop(database)
    except (OSError, ValueError, TypeError, KeyError, ImportError, RuntimeError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
