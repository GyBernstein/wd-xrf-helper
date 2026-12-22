"""Entry points for desktop operation, offline simulation and Windows inspection."""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys

from .actions import operate
from .core import Workflow, WorkflowError, load_batch
from .exports import archive_existing_point
from .probe import inspect
from .preset import preset
from .run_two import run_scan
from .simulation import simulate_point
from .watch_point import watch_point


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


def add_stage_options(parser, *, required=True):
    parser.add_argument("--actual-x", required=required, help="当前位置 X (mm)，扫描执行时可自动读取")
    parser.add_argument("--step-x", required=True, help="本次相对 X 步长 (mm)")
    parser.add_argument("--x-min", required=required, help="可选的 X 下限 (mm)")
    parser.add_argument("--x-max", required=required, help="可选的 X 上限 (mm)")
    parser.add_argument("--max-step", required=required, help="可选的单次 X 最大绝对步长 (mm)")


def add_scan_options(scan):
    scan.add_argument("--pid", required=True, type=int)
    scan.add_argument("--output-root", required=True, type=Path)
    scan.add_argument("--flat-output", action="store_true", help="直接保存到 --output-root，谱名前加料号")
    scan.add_argument("--material", required=True)
    scan.add_argument("--spectrum-base", required=True, help="不含点号的谱名基名，例如 7973")
    scan.add_argument("--first-number", type=int, default=1, help="首个测点的点号，例如 1 生成谱名 7973-1（默认 1）")
    scan.add_argument("--count", type=int, default=3, help="每点循环次数（默认 3）")
    scan.add_argument("--cycle-timeout", type=int, default=14400)
    scan.add_argument("--save-timeout", type=int, default=120)
    scan.add_argument("--save-search-root", type=Path, help="目录树失败时，使用 Bruker 当前目录并在此范围内归集")
    scan.add_argument("--apply", action="store_true", help="实际执行测量")
    scan.add_argument("--resume-results", action="store_true",
                      help="补存列表中已测完但未导出的首点，跳过本点采集后继续换点")
    scan.add_argument("--manual-save", action="store_true",
                     help="由操作员在 Bruker 导出并清空结果，工具核验落盘后继续换点")
    scan.add_argument("--manual-clear", action="store_true",
                     help="每点保存验证后，由操作员手动清空结果列表")
    scan.add_argument("--x-direction", choices=["decrease", "increase"], default="decrease",
                      help="按步长绝对值移动，默认 decrease 使 X 逐点减小")
    scan.add_argument("--manual-position", action="store_false", dest="auto_position",
                      help="每次移动后由操作员输入主界面实际 X")
    scan.add_argument("--mode", choices=("auto", "assist"), default="assist",
                      help="auto 核验失败即停止，assist 核验失败时允许人工接管")
    scan.add_argument("--no-archive", action="store_false", dest="archive",
                      help="按 Bruker 原文件名直接保存，省略料号和点位归档目录")
    add_stage_options(scan, required=False)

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
    probe.add_argument("--window-class", help="只探测指定类名的窗口，精确匹配")
    probe.add_argument("--details", action="store_true", help="显示可见、启用和控件矩形")
    probe.add_argument("--at-cursor", action="store_true", help="3 秒后读取鼠标下方 Win32 控件及父窗口")
    settings = commands.add_parser("preset", help="预览或填写已打开的 Point Mode 采集参数")
    settings.add_argument("--pid", required=True, type=int)
    settings.add_argument("--spectrum-name", required=True)
    settings.add_argument("--count", required=True, type=int)
    settings.add_argument("--apply", action="store_true", help="填写输入框；仍由操作员确认对话框")
    watch = commands.add_parser("watch-point", help="监视单点循环与 .spx 导出")
    watch.add_argument("--pid", required=True, type=int)
    watch.add_argument("--spectrum-name", required=True)
    watch.add_argument("--count", required=True, type=int)
    watch.add_argument("--export-dir", required=True, type=Path)
    watch.add_argument("--start-timeout", type=int, default=90, help="等待启动秒数（默认 90）")
    watch.add_argument("--cycle-timeout", type=int, default=14400, help="等待整组退出秒数（默认 14400）")
    watch.add_argument("--save-timeout", type=int, default=600, help="等待人工保存秒数（默认 600）")
    watch.add_argument("--click-acquire", action="store_true",
                       help="在操作员确认已到位并核对参数后，按日志布局自动点击一次 Acquire")
    actions = commands.add_parser("point-action", help="预览或执行一次 Point Mode 界面动作")
    point_actions = actions.add_subparsers(dest="action", required=True)
    for name in ("settings", "acquire", "stage-open", "stage-go", "stage-read", "select-all",
                 "export-arrow", "export-save", "save-point"):
        action = point_actions.add_parser(name)
        action.add_argument("--pid", required=True, type=int)
        action.add_argument("--apply", action="store_true", help="执行一次；省略时只预览")
        if name == "stage-go":
            add_stage_options(action)
        if name == "save-point":
            action.add_argument("--output-root", required=True, type=Path)
            action.add_argument("--flat-output", action="store_true", help="直接保存到 --output-root")
            action.add_argument("--material", required=True)
            action.add_argument("--spectrum-name", required=True)
            action.add_argument("--count", required=True, type=int)
            action.add_argument("--save-timeout", type=int, default=120)
            action.add_argument("--save-search-root", type=Path)
    add_scan_options(commands.add_parser("run-two-points", help="只测首点和移动一步后的第二点"))
    scan = commands.add_parser("run-scan", help="从人工定位的首点按固定 X 步长测到指定总距离")
    add_scan_options(scan)
    scan.add_argument("--distance-mm", required=True, help="首点到终点的正距离 (mm)")
    commands.add_parser("scan-ui", help="打开总距离测量参数窗口")
    archive = commands.add_parser("archive-point", help="仅补归档已导出的一个点，不连接 Bruker")
    archive.add_argument("--output-root", required=True, type=Path)
    archive.add_argument("--material", required=True)
    archive.add_argument("--point", required=True, help="点位名，例如 7973-1")
    archive.add_argument("--count", type=int, required=True)
    archive.add_argument("--apply", action="store_true", help="执行移动，省略时只核验并预览")
    args = parser.parse_args()
    if args.command == "inspect" and (
        args.pid <= 0 or not 0 <= args.depth <= 20 or args.max_controls <= 0 or args.timeout <= 0
    ):
        probe.error("PID、输出项数和超时必须为正数，深度必须为 0–20")
    if args.command == "inspect" and args.at_cursor and (
        args.backend != "win32" or args.window_title or args.window_class
    ):
        probe.error("--at-cursor 只支持 win32，且不能同时按标题或类名过滤")
    try:
        if args.command == "archive-point":
            with instance_lock():
                archive_existing_point(args.output_root, args.material, args.point, args.count, apply=args.apply)
            return 0
        if args.command in ("run-two-points", "run-scan"):
            with instance_lock():
                run_scan(args, getattr(args, "distance_mm", None))
            return 0
        if args.command == "scan-ui":
            from .scan_dialog import scan_parameters

            with instance_lock():
                scan_args = scan_parameters()
                if scan_args is not None:
                    run_scan(scan_args, scan_args.distance_mm, from_dialog=True)
            return 0
        if args.command == "point-action":
            if args.pid <= 0 or (args.action == "save-point" and args.save_timeout <= 0):
                raise WorkflowError("PID 和超时必须为正数")
            operate(args)
            return 0
        if args.command == "watch-point":
            watch_point(args.pid, args.spectrum_name, args.count, args.export_dir,
                        args.start_timeout, args.cycle_timeout, args.save_timeout, args.click_acquire)
            return 0
        if args.command == "preset":
            return preset(args.pid, args.spectrum_name, args.count, args.apply)
        if args.command == "inspect":
            return inspect(args.pid, args.backend, args.depth, args.max_controls,
                           args.timeout, args.window_title, args.window_class,
                           args.details, args.at_cursor)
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
    except KeyboardInterrupt:
        print("操作已取消。", file=sys.stderr)
        return 130
    except (OSError, ValueError, TypeError, KeyError, ImportError, RuntimeError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
