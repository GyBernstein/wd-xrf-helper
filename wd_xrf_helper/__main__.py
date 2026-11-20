"""Entry points for desktop operation, offline simulation and Windows inspection."""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys

from .core import Workflow, WorkflowError, load_batch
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


def inspect(pid, backend):
    if os.name != "nt":
        raise WorkflowError("控件探测需要 Windows")
    from pywinauto.application import Application
    app = Application(backend=backend).connect(process=pid)
    for window in app.windows():
        print(f"PID={pid}  {window.window_text()!r}")
        app.window(handle=window.handle).print_control_identifiers(depth=5)


def main():
    parser = argparse.ArgumentParser(description="Bruker Point Mode 辅助工具")
    parser.add_argument("--database", type=Path, default=default_data() / "workflow.sqlite3")
    commands = parser.add_subparsers(dest="command")
    simulation = commands.add_parser("simulate", help="用模拟产物跑完一个批次")
    simulation.add_argument("batch", type=Path)
    probe = commands.add_parser("inspect", help="只读探测指定 Bruker 进程")
    probe.add_argument("--pid", required=True, type=int)
    probe.add_argument("--backend", choices=["uia", "win32"], required=True)
    args = parser.parse_args()
    try:
        if args.command == "inspect":
            inspect(args.pid, args.backend)
            return 0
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
