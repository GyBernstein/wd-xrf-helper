"""Measure a fixed-step X scan from the operator-positioned first point."""

from argparse import Namespace
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
import re
import time

from .actions import (
    EXPORT, SAVE, STAGE, OperatorWindow, calculate_stage_target, move_stage,
    planned_export_directory, save_spectra, verify_saved_spectra,
)
from .core import WorkflowError, decimal
from .preset import SETTINGS_CLASS, fill_fields, locate_fields, verify_fields
from .watch_point import (
    SpectrumFiles, await_export, observe_cycle, spectrum_filenames, validate_point_options, wait_stable,
)


@dataclass(frozen=True)
class ScanPlan:
    spectrum_base: str
    first_number: int
    start_x: Decimal
    step_x: Decimal
    moves: int
    directory: Path

    def name_at(self, index):
        return f"{self.spectrum_base}-{self.first_number + index}"

    def x_at(self, index):
        return self.start_x + index * self.step_x


def plan_scan(args, total_distance=None):
    if args.first_number <= 0 or not args.spectrum_base:
        raise WorkflowError("起始点号必须为正数，谱名前缀不能为空")
    start, next_x = calculate_stage_target(args.actual_x, args.step_x, args.x_min, args.x_max, args.max_step)
    step = next_x - start
    moves = 1
    if total_distance is not None:
        distance = decimal(total_distance)
        if distance <= 0:
            raise WorkflowError("总测量距离必须大于零")
        if step != step.quantize(decimal("0.001")):
            raise WorkflowError("固定步长必须能用载台支持的三位小数表示")
        quotient, remainder = divmod(distance, abs(step))
        if remainder:
            raise WorkflowError("总测量距离必须是步长绝对值的整数倍")
        moves = int(quotient)
    directory = planned_export_directory(args)
    if directory.resolve() != directory:
        raise WorkflowError("日期或料号目录通过链接重定向，请选择普通目录")
    plan = ScanPlan(args.spectrum_base, args.first_number, start, step, moves, directory)
    if not decimal(args.x_min) <= plan.x_at(moves) <= decimal(args.x_max):
        raise WorkflowError("终点 X 超出现场确认的范围，请核对距离和步长方向")
    for index in (0, moves):
        validate_point_options(args.pid, plan.name_at(index), args.count, args.cycle_timeout, args.save_timeout)
    if directory.exists():
        # Inspect the directory once even when the plan contains many points.
        pattern = re.compile(rf"{re.escape(plan.spectrum_base)}-([1-9][0-9]*) [0-9]+\.spx", re.IGNORECASE | re.ASCII)
        for path in directory.iterdir():
            match = pattern.fullmatch(path.name)
            if match and plan.first_number <= int(match[1]) <= plan.first_number + moves:
                raise WorkflowError(f"导出目录已有计划内光谱：{path.name}。请使用新点号或新目录")
    return plan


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
    filenames = spectrum_filenames(name, args.count)
    print(f"开始测点 {name}（{args.count} 次）。期望文件：{filenames[0]} 到 {filenames[-1]}。", flush=True)
    observe_cycle(window, 15, args.cycle_timeout, trigger=lambda: window.click(window.main, "acquire"))
    if wait_stable(lambda: window.gui.IsWindowEnabled(window.main), 8, 0.5) is None:
        raise WorkflowError("采集窗口退出后主窗口未恢复，请核对是否有中断或弹窗")

    if args.manual_save:
        await_export(window, files, args.save_timeout)
        if wait_stable(lambda: window.gui.IsWindowEnabled(window.main), 8, 0.5) is None:
            raise WorkflowError("文件已写盘。请确认 Bruker 保存窗口退出后再换点")
        return

    # Use the row selection confirmed on site: click a result, then Ctrl+A.
    window.select_results(window.main)
    menu = open_popup(window, window.main, "export-arrow", EXPORT)
    dialog = open_popup(window, menu, "export-save", SAVE, ("SAVE", "SAVE SPECTRUM"))
    options = Namespace(**(vars(args) | {"spectrum_name": name}))
    save_spectra(window, dialog, options, directory=directory)


def prepare_settings(window, name, count):
    for write in (True, False):
        dialog = open_popup(window, window.main, "settings", SETTINGS_CLASS)
        controls = locate_fields(window.wrap(dialog))
        fields = {label: window.edit(control.handle) for label, control in controls.items()}
        if write:
            fill_fields(fields, name, count, True, dialog, window.gui.GetForegroundWindow,
                        report_manual_confirmation=False)
        else:
            # Reopen after OK to check what Bruker committed, not just the edit buffer.
            verify_fields(fields, name, count)
        window.click(dialog, "settings-ok")
        if wait_stable(lambda: not window.popup(SETTINGS_CLASS) and window.gui.IsWindowEnabled(window.main),
                       8, 0.5) is None:
            raise WorkflowError("配置确认后未恢复 POINT MODE，请核对本次设置")


def clear_between_points(window, args, directory, name, confirm):
    verify_saved_spectra(directory, name, args.count)
    if not args.manual_save and not args.manual_clear:
        try:
            window.clear_results(window.main)
            if wait_stable(lambda: not window.result_grid(window.main)
                           and window.gui.IsWindowEnabled(window.main), 3, 0.5):
                print("本点光谱列表已清空，准备换点。", flush=True)
                return
        except WorkflowError as exc:
            print(f"自动清空未确认：{exc}", flush=True)
    print("本点光谱已核验。请在 Bruker 核对结果区，必要时点红色 × 清空已保存的结果。", flush=True)
    try:
        if confirm("确认列表为空后输入 CLEAR，其他输入停止：").strip().upper() != "CLEAR":
            raise WorkflowError("仍待确认结果列表已清空，载台保持原位")
    except EOFError as exc:
        raise WorkflowError("仍待确认结果列表已清空，载台保持原位") from exc
    focus_bruker()
    window.check_foreground(window.main)


def confirm_stage_x(previous_actual, target, confirm):
    print("在 Bruker 确认载台已停止、Y/Z 正常，关闭 Stage 弹窗，并读取主界面的实际 X。", flush=True)
    try:
        readback = decimal(confirm(f"请输入到位后的实际 X（目标 {target:.3f} mm）：").strip())
    except EOFError as exc:
        raise WorkflowError("没有收到实际到位确认，上一点结果已保存") from exc
    target_error = abs(readback - target)
    if target_error > decimal("0.01") or target_error >= abs(readback - previous_actual):
        raise WorkflowError("实际 X 偏差过大或无法区分上一个点与目标点，上一点结果已保存")
    return readback


def execute_scan(window, args, plan, confirm=input):
    for action in ("acquire", "settings", "stage-open"):
        window.locate(window.main, action)
    if window.running():
        raise WorkflowError("请等当前循环结束，再开始测量")
    plan.directory.mkdir(parents=True, exist_ok=True)
    focus_bruker()
    actual_x = plan.start_x
    for index in range(plan.moves + 1):
        name = plan.name_at(index)
        print(f"测点 {index + 1}/{plan.moves + 1}：{name}，计划 X={plan.x_at(index):.3f} mm。", flush=True)
        if index:
            previous_name = plan.name_at(index - 1)
            clear_between_points(window, args, plan.directory, previous_name, confirm)
            print(f"{previous_name} 已保存并核验，准备移动到 {name}。", flush=True)
            stage = open_popup(window, window.main, "stage-open", STAGE, ("CONFIGURATION STAGE",))
            motion = Namespace(**(vars(args) | {"actual_x": plan.x_at(index - 1)}))
            move_stage(window, stage, motion, verified_x=actual_x)
            actual_x = confirm_stage_x(actual_x, plan.x_at(index), confirm)
            focus_bruker()
        prepare_settings(window, name, args.count)
        acquire_and_save(window, args, name, plan.directory)

    verify_saved_spectra(plan.directory, plan.name_at(plan.moves), args.count)
    print(f"全部 {plan.moves + 1} 点已保存并核验，结果目录：{plan.directory}", flush=True)


def run_scan(args, total_distance=None):
    plan = plan_scan(args, total_distance)
    print(f"测量计划：{plan.name_at(0)} → {plan.name_at(plan.moves)}，共 {plan.moves + 1} 点，每点 {args.count} 次。")
    print(f"X：{plan.start_x:.3f} → {plan.x_at(plan.moves):.3f} mm，移动 {plan.moves} 次，"
          f"步长 {plan.step_x:.3f} mm，总距离 {abs(plan.step_x) * plan.moves:.3f} mm。")
    print(f"导出：{plan.directory}")
    if not args.apply:
        print("预览完成。按现场规程确认初始设置后，加 --apply 开始。")
        return
    print("请确认 Bruker 已启用循环和自动编号，首点已由操作员定位，采集结果区已清空。"
          "程序从当前位置测第一点，并为每点设置谱名、次数和 Number=1。")
    execute_scan(OperatorWindow(args.pid), args, plan)

