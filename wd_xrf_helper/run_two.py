"""Run two supervised points from an operator-configured first point."""

from argparse import Namespace
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
import time

from .actions import EXPORT, SAVE, STAGE, OperatorWindow, calculate_stage_target, export_directory, move_stage, save_spectra
from .core import WorkflowError, decimal
from .preset import SETTINGS_CLASS, fill_fields, locate_fields
from .watch_point import SpectrumFiles, await_export, observe_cycle, validate_point_options, wait_stable


@dataclass(frozen=True)
class TwoPointPlan:
    names: tuple
    target_x: Decimal
    directory: Path


def plan_two_points(args):
    names = (f"{args.spectrum_base}-{args.first_number}", f"{args.spectrum_base}-{args.first_number + 1}")
    if args.first_number <= 0 or not args.spectrum_base:
        raise WorkflowError("起始点号必须为正数，谱名前缀不能为空")
    for name in names:
        validate_point_options(args.pid, name, args.count, args.cycle_timeout, args.save_timeout)
    _, target = calculate_stage_target(args.actual_x, args.step_x, args.x_min, args.x_max, args.max_step)
    directory = export_directory(args.output_root, args.material)
    if directory.resolve() != directory:
        raise WorkflowError("日期或料号目录通过链接重定向，请选择普通目录")
    if directory.exists():
        for name in names:
            SpectrumFiles(directory, name, args.count).verify_empty()
    return TwoPointPlan(names, target, directory)


def open_popup(window, parent, action, popup_class, titles=()):
    if window.popup(popup_class, titles):
        raise WorkflowError(f"{popup_class} 已经打开，请核对当前步骤")
    window.click(parent, action)
    result = wait_stable(lambda: window.popup(popup_class, titles), 6, 0)
    if result is None:
        raise WorkflowError(f"{action} 后未观察到预期窗口")
    return result


def focus_bruker():
    print("请在 4 秒内切回 Bruker 的 POINT MODE 主窗口。", flush=True)
    time.sleep(4)


def acquire_and_save(window, args, name, directory):
    files = SpectrumFiles(directory, name, args.count)
    files.verify_empty()
    print(f"开始测点 {name}（{args.count} 次）。", flush=True)
    observe_cycle(window, 15, args.cycle_timeout, trigger=lambda: window.click(window.main, "acquire"))
    if wait_stable(lambda: window.gui.IsWindowEnabled(window.main), 8, 0.5) is None:
        raise WorkflowError("采集窗口退出后主窗口未恢复，请核对是否有中断或弹窗")

    if args.manual_save:
        await_export(window, files, args.save_timeout)
        if wait_stable(lambda: window.gui.IsWindowEnabled(window.main), 8, 0.5) is None:
            raise WorkflowError("文件已写盘。请确认 Bruker 保存窗口退出后再换点")
        return

    # Selection is a toggle in this Bruker build. Verify the actual filenames
    # in the Save dialog before the native Save button can be clicked.
    window.click(window.main, "select-all")
    menu = open_popup(window, window.main, "export-arrow", EXPORT)
    dialog = open_popup(window, menu, "export-save", SAVE, ("SAVE", "SAVE SPECTRUM"))
    options = Namespace(**(vars(args) | {"spectrum_name": name}))
    save_spectra(window, dialog, options, directory=directory)


def prepare_second_settings(window, name, count):
    dialog = open_popup(window, window.main, "settings", SETTINGS_CLASS)
    controls = locate_fields(window.wrap(dialog))
    fields = {label: window.edit(control.handle) for label, control in controls.items()}
    fill_fields(fields, name, count, True, dialog, window.gui.GetForegroundWindow,
                report_manual_confirmation=False)
    window.click(dialog, "settings-ok")
    if wait_stable(lambda: not window.popup(SETTINGS_CLASS) and window.gui.IsWindowEnabled(window.main),
                   8, 0.5) is None:
        raise WorkflowError("配置确认后未恢复 POINT MODE，请核对本次设置")


def execute_two(window, args, plan, confirm=input):
    for action in ("acquire", "settings", "stage-open"):
        window.locate(window.main, action)
    if window.running():
        raise WorkflowError("请等当前循环结束，再开始两点试跑")
    plan.directory.mkdir(parents=True, exist_ok=True)
    focus_bruker()
    acquire_and_save(window, args, plan.names[0], plan.directory)
    print(f"第一点 {plan.names[0]} 已保存并核验，准备换点。", flush=True)
    stage = open_popup(window, window.main, "stage-open", STAGE, ("CONFIGURATION STAGE",))
    move_stage(window, stage, args)

    print("在 Bruker 确认载台已停止、Y/Z 正常，关闭 Stage 弹窗，并读取主界面的实际 X。", flush=True)
    try:
        readback = decimal(confirm(f"请输入到位后的实际 X（目标 {plan.target_x:.3f} mm）：").strip())
    except EOFError as exc:
        raise WorkflowError("没有收到实际到位确认；第一点已保存") from exc
    target_error = abs(readback - plan.target_x)
    if target_error > decimal("0.01") or target_error >= abs(readback - decimal(args.actual_x)):
        raise WorkflowError("实际 X 偏差过大或无法区分首点与第二点；第一点已保存")
    focus_bruker()
    prepare_second_settings(window, plan.names[1], args.count)
    acquire_and_save(window, args, plan.names[1], plan.directory)
    print(f"两点均已保存并核验，结果目录：{plan.directory}", flush=True)


def run_two_points(args):
    plan = plan_two_points(args)
    print(f"试跑计划：{plan.names[0]} → {plan.names[1]}，每点 {args.count} 次。")
    print(f"X：{args.actual_x} → {plan.target_x:.3f} mm。导出：{plan.directory}")
    if not args.apply:
        print("预览完成。按现场规程确认初始设置后，加 --apply 开始。")
        return
    print("请确认首点已配置为计划谱名和次数、Number=1，且循环和自动编号已启用。")
    if not args.manual_save:
        print("请确认光谱全选框未勾选。")
    execute_two(OperatorWindow(args.pid), args, plan)
