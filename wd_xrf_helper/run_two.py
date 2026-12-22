"""Measure a fixed-step X scan from the operator-positioned first point."""

from argparse import Namespace
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
import re
import time

from .actions import (
    EXPORT, SAVE, SAVE_TITLES, STAGE, OperatorWindow, calculate_stage_target, move_stage,
    planned_export_directory, save_spectra, verify_saved_spectra,
)
from .core import WorkflowError, decimal, identifier
from .exports import archive_directory, archive_saved_group, verified_group
from .preset import FIRST_CYCLE_NUMBER, SETTINGS_CLASS, fill_fields, locate_fields, verify_fields
from .watch_point import (
    SpectrumFiles, await_export, observe_cycle, observe_single, spectrum_filenames, validate_point_options, wait_stable,
)

STAGE_TITLES = ("CONFIGURATION STAGE",)
POSITION_TOLERANCE = Decimal("0.01")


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


def scan_moves(step, total_distance):
    step = abs(decimal(step))
    if not step or step != step.quantize(Decimal("0.001")):
        raise WorkflowError("步长必须大于零，且最多三位小数")
    distance = decimal(total_distance)
    if distance <= 0:
        raise WorkflowError("总测量距离必须大于零")
    quotient, remainder = divmod(distance, step)
    if remainder:
        raise WorkflowError("总测量距离必须是步长绝对值的整数倍")
    return int(quotient)


def plan_scan(args, total_distance=None):
    if args.first_number <= 0 or not args.spectrum_base:
        raise WorkflowError("起始点号必须为正数，谱名前缀不能为空")
    magnitude = abs(decimal(args.step_x))
    step = magnitude if args.x_direction == "increase" else -magnitude
    start, _ = calculate_stage_target(args.actual_x, step, args.x_min, args.x_max,
                                      args.max_step if args.max_step is not None else magnitude)
    moves = 1 if total_distance is None else scan_moves(step, total_distance)
    directory = planned_export_directory(args)
    if directory.resolve() != directory:
        raise WorkflowError("日期或料号目录通过链接重定向，请选择普通目录")
    base = f"{identifier(args.material)}-{args.spectrum_base}" if args.flat_output else args.spectrum_base
    plan = ScanPlan(base, args.first_number, start, step, moves, directory)
    endpoint = decimal(plan.x_at(moves))
    if args.x_min is not None and not decimal(args.x_min) <= endpoint <= decimal(args.x_max):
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
    if getattr(args, "archive", False):
        root = Path(args.output_root)
        for number in range(plan.first_number, plan.first_number + moves + 1):
            path = archive_directory(root, args.material, f"{args.spectrum_base}-{number}")
            if path.exists():
                raise WorkflowError(f"归档目录已有该点位：{path}。请使用新点号或新目录")
    return plan


def open_popup(window, parent, action, popup_class, titles=()):
    if window.popup(popup_class, titles):
        raise WorkflowError(f"{popup_class} 已经打开，请核对当前步骤")
    window.click(parent, action)
    result = wait_stable(lambda: window.popup(popup_class, titles), 6, 0)
    if result is None:
        raise WorkflowError(f"{action} 后未观察到预期窗口")
    return result


def focus_bruker(seconds=4, target="POINT MODE 主窗口"):
    print(f"请在 {seconds} 秒内切回 Bruker 的 {target}。", flush=True)
    time.sleep(seconds)


def operator_input(confirm, prompt):
    try:
        answer = confirm(prompt).strip()
    except EOFError as exc:
        raise WorkflowError("未收到人工确认，停止后续自动操作") from exc
    if answer.upper() == "STOP":
        raise WorkflowError("操作员已停止后续自动操作")
    return answer


def manual_step(step, instructions, confirm, verify, *, error=None, token="CONTINUE", alternatives=None):
    if confirm is None:
        raise WorkflowError(f"全自动已停止，{step}：{error or '需要人工处理'}") from error
    if error is not None:
        print(f"{step}需要人工接管：{error}", flush=True)
    print(instructions, flush=True)
    checks = {token: verify, **(alternatives or {})}
    choices = " / ".join(checks)
    while True:
        answer = operator_input(confirm, f"完成后回到 PowerShell 输入 {choices}，输入 STOP 停止：").upper()
        if answer not in checks:
            continue
        try:
            result = checks[answer]()
        except Exception as exc:
            print(f"{step}还未通过核对：{exc}。请检查后再确认。", flush=True)
        else:
            print(f"{step}已确认。", flush=True)
            return result


def await_point_mode(window, closed_popup=None):
    def ready():
        return (not window.running()
                and window.gui.IsWindowEnabled(window.main)
                and (closed_popup is None or not window.popup(closed_popup)))

    if wait_stable(ready, 8, 0.5) is None:
        raise WorkflowError("POINT MODE 尚未恢复空闲，请检查循环采集状态和弹窗")


def recover_save(window, files, confirm, error):
    def verify(use_recorded_numbers=False):
        await_point_mode(window, SAVE)
        group = files.recorded_group() if use_recorded_numbers else files
        if wait_stable(group.snapshot, 8, 2) is None:
            missing = ", ".join(sorted(group.missing)[:5])
            raise WorkflowError(f"缺少光谱文件（例如 {missing}）" if missing else "光谱文件尚未写完或不可读")
        verify_saved_spectra(group.directory, group.name, group.count, first_number=group.first_number)
        if group.first_number != files.first_number:
            last = group.first_number + group.count - 1
            print(f"{group.name} 已人工确认保留 Bruker 原编号 {group.first_number}–{last}。", flush=True)
        return group

    return manual_step(f"{files.name} 保存",
                       f"请核对 {files.directory} 下本点的 {files.count} 个 .spx。已保存的文件无需再次导出。"
                       "目录内没有本点文件时，点一条光谱、按 Ctrl+A，在双向箭头菜单选 Spectrum → Save。"
                       "已有部分文件时仅补导缺失的光谱。关闭保存弹窗后确认。"
                       "若 Bruker 生成的编号从 4 等其他数字开始，请按原谱名导出。"
                       "确认是本点的完整一组后，可用 KEEP-NUMBERS 保留原编号并继续试跑。",
                       confirm, verify, error=error, alternatives={"KEEP-NUMBERS": lambda: verify(True)})


def open_save_dialog(window, name, confirm):
    try:
        window.select_results(window.main)
        menu = open_popup(window, window.main, "export-arrow", EXPORT)
        return open_popup(window, menu, "export-save", SAVE, SAVE_TITLES)
    except Exception as exc:
        error = exc

    def visible_save_dialog():
        dialog = window.popup(SAVE, SAVE_TITLES)
        if not dialog or window.running():
            raise WorkflowError("尚未检测到光谱保存窗口，请确认已选择 Spectrum → Save")
        return dialog

    dialog = manual_step(f"{name} 打开保存窗口",
                         "请在 Bruker 点一条本点光谱并按 Ctrl+A。打开双向箭头菜单，选 Spectrum → Save。"
                         "停留在光谱保存窗口，输入 CONTINUE 让程序接手。"
                         "若要自行完成导出，输入 MANUAL-SAVE。",
                         confirm, visible_save_dialog, error=error, alternatives={"MANUAL-SAVE": lambda: None})
    if dialog:
        focus_bruker(10, "光谱保存窗口")
    return dialog


def acquire_and_save(window, args, name, directory, confirm=input):
    files = SpectrumFiles(directory, name, args.count)
    files.verify_empty()
    filenames = spectrum_filenames(name, args.count)
    print(f"开始测点 {name}（{args.count} 次）。期望文件：{filenames[0]} 到 {filenames[-1]}。", flush=True)
    try:
        if args.count == 1:
            observe_single(window, 15, args.cycle_timeout)
        else:
            observe_cycle(window, 15, args.cycle_timeout, trigger=lambda: window.click(window.main, "acquire"))
        await_point_mode(window)
    except Exception as exc:
        manual_step(f"{name} 采集",
                    "请在 Bruker 核对本点状态。仅在确认本点从未启动时，手动点击一次 Acquire。"
                    f"正在采集时等待整组结束。确认结果列表有本点的 {args.count} 条光谱后再确认。",
                    confirm, lambda: await_point_mode(window), error=exc)
        if not args.manual_save:
            focus_bruker(10)

    return save_current_results(window, args, files, confirm)


def save_current_results(window, args, files, confirm):
    """Export the visible group without touching acquisition parameters or Acquire."""
    name, directory = files.name, files.directory
    dialog = None if args.manual_save else open_save_dialog(window, name, confirm)
    try:
        if not dialog:
            await_export(window, files, args.save_timeout)
            await_point_mode(window, SAVE)
        else:
            # The operator may have switched focus while confirming. Use the visible dialog again.
            dialog = window.popup(SAVE, SAVE_TITLES)
            if not dialog:
                raise WorkflowError("光谱保存窗口已关闭，请核对当前结果")
            options = Namespace(**(vars(args) | {"spectrum_name": name}))
            save_spectra(window, dialog, options, directory=directory)
        verify_saved_spectra(directory, name, args.count)
    except Exception as exc:
        files = recover_save(window, files, confirm, exc)
        focus_bruker(10)
    return files


def prepare_settings(window, name, count, confirm=input):
    for attempt in range(2):
        try:
            for write in (True, False):
                dialog = window.popup(SETTINGS_CLASS) or open_popup(window, window.main, "settings", SETTINGS_CLASS)
                controls = locate_fields(window.wrap(dialog))
                fields = {label: window.edit(control.handle) for label, control in controls.items()}
                if write:
                    fill_fields(fields, name, count, True, dialog, window.gui.GetForegroundWindow,
                                report_manual_confirmation=False,
                                type_value=lambda control, value: window.type_setting(dialog, control, value))
                else:
                    verify_fields(fields, name, count)
                window.click(dialog, "settings-ok")
                await_point_mode(window, SETTINGS_CLASS)
        except Exception as exc:
            error = exc
            if attempt == 0:
                print(f"{name} 采集设置未通过，自动重试一次：{exc}", flush=True)
        else:
            print(f"{name} 采集设置已提交并重新核对，Number={FIRST_CYCLE_NUMBER}。", flush=True)
            return
    manual_step(f"{name} 采集设置",
                "请在 Bruker 使用已打开的采集设置窗口，或通过 Acquire 旁的小三角打开。"
                f"确认循环采集和自动编号已启用，设置 Name={name}、Count={count}、"
                f"手动键入 Number={FIRST_CYCLE_NUMBER}，按 Tab 后点 OK。"
                "重新打开核对这三项，正确后点 OK 返回主窗口。",
                confirm, lambda: await_point_mode(window, SETTINGS_CLASS), error=error)
    focus_bruker(10)


def clear_saved_results(window, args, directory, name, confirm, *, files=None, archive_to=None):
    files = files or SpectrumFiles(directory, name, args.count)
    if archive_to is not None:
        # Verify the complete source AND destination before touching the result grid.
        archive_saved_group(files, archive_to)
        print(f"{name} 已归档至 {archive_to}。", flush=True)
    else:
        try:
            verify_saved_spectra(directory, name, args.count, first_number=files.first_number)
        except Exception as exc:
            recover_save(window, files, confirm, exc)
            focus_bruker(10)

    error = None
    if not args.manual_save and not args.manual_clear:
        try:
            window.restore_main_focus()
            window.clear_results(window.main)
            await_point_mode(window)
            print(f"{name} 已保存并核验，光谱列表已清空。", flush=True)
            return
        except Exception as exc:
            error = exc
    manual_step(f"{name} 清空结果",
                "本点光谱已核验。请在 Bruker 核对结果区，必要时点红色 × 清空已保存的结果。",
                confirm, lambda: await_point_mode(window), error=error, token="CLEAR")
    focus_bruker(10)


def position_next_point(window, args, start, previous_actual, target, confirm):
    switch_seconds = 4
    readback = None
    closed_for_readback = False
    error = None
    try:
        # Open the same dialog as for the first point. Its fields are the baseline
        # only before editing. The target field cannot confirm a completed move.
        window.restore_main_focus()
        print(f"打开 Stage 读取当前坐标，目标 X={target:.3f} mm。", flush=True)
        stage = open_popup(window, window.main, "stage-open", STAGE, STAGE_TITLES)
        max_step = args.max_step if args.max_step is not None else abs(decimal(args.step_x))
        motion = Namespace(**(vars(args) | {"actual_x": start, "max_step": max_step}))
        before = move_stage(window, stage, motion, verified_x=previous_actual)
        if getattr(args, "auto_position", False):
            # The modal Stage window can cover the device status row.
            def ready_to_read():
                popup = window.popup(STAGE, STAGE_TITLES)
                return (popup,) if window.gui.IsWindowEnabled(popup or window.main) else None

            ready = wait_stable(ready_to_read, 12, 0.3)
            if ready is None:
                raise WorkflowError("移动后 Stage 窗口仍然禁用")
            stage = ready[0]
            if stage:
                window.click(stage, "stage-close")
            await_point_mode(window, STAGE)
            window.restore_main_focus()
            closed_for_readback = True
            last_position = None

            def arrived():
                nonlocal error, last_position
                try:
                    current = window.stage_position()
                except WorkflowError as exc:
                    # UI can still be repainting after Close. Retry reads only.
                    error = exc
                    return None
                error = None
                if current and current != last_position:
                    print(f"Stage 状态行 X={current[0]}，Y={current[1]}，Z={current[2]} mm。", flush=True)
                    last_position = current
                return (current and abs(current[0] - target) <= POSITION_TOLERANCE
                        and abs(current[0] - target) < abs(current[0] - previous_actual)
                        and all(abs(a - b) <= POSITION_TOLERANCE for a, b in zip(current[1:], before[1:]))
                        and current)

            try:
                position = wait_stable(arrived, 20, 1)
                if position:
                    readback = position[0]
            except Exception as exc:
                error = exc
                print(f"到位状态未能自动读取：{exc}", flush=True)
    except Exception as exc:
        error = exc
        if confirm is None:
            raise WorkflowError(f"全自动已停止，载台移动或关闭 Stage 异常：{exc}") from exc
        switch_seconds = 10
        print(f"载台移动需要人工接管：{exc}", flush=True)
        print(f"请在 Bruker 核对载台状态和实际位置。若已移动，先等待到位；"
              f"仅在确认尚未移动、X 仍在上一点 {previous_actual:.3f} mm，且符合移动范围、步长和路径要求时，"
              f"手动在 Stage 中将 X 设为 {target:.3f} mm，保持 Y/Z 并点击一次 Go!。", flush=True)
    if readback is not None and closed_for_readback:
        print(f"载台到位已自动确认，X={readback} mm。", flush=True)
        return readback
    if readback is None:
        if confirm is None:
            raise WorkflowError(f"全自动已停止，未能确认实际到位 X={target:.3f} mm："
                                f"{error or '实际 X/Y/Z 未稳定匹配'}") from error
        print("在 Bruker 确认载台已停止、Y/Z 正常，读取主界面 Stage 行的实际 X。可先保持 Stage 弹窗打开。",
              flush=True)
    needs_switch = readback is None
    while readback is None:
        answer = operator_input(confirm, f"请输入到位后的实际 X（目标 {target:.3f} mm），或输入 STOP：")
        try:
            readback = decimal(answer)
            target_error = abs(readback - target)
            if target_error > POSITION_TOLERANCE or target_error >= abs(readback - previous_actual):
                raise WorkflowError("实际 X 偏差过大或无法区分上一个点与目标点")
        except Exception as exc:
            readback = None
            switch_seconds = 10
            print(f"到位还未通过核对：{exc}。上一点结果已保存，请核对载台后重新输入。", flush=True)

    try:
        if needs_switch:
            stage = window.popup(STAGE, STAGE_TITLES)
            focus_bruker(switch_seconds, "Stage 弹窗" if stage else "POINT MODE 主窗口")
        stage = window.popup(STAGE, STAGE_TITLES)
        if stage:
            window.click(stage, "stage-close")
        await_point_mode(window, STAGE)
        print(f"载台到位已确认，X={readback} mm，Stage 已关闭。", flush=True)
    except Exception as exc:
        manual_step("关闭 Stage", "若 Stage 仍然打开，请点击 Close 返回 POINT MODE 主窗口。", confirm,
                    lambda: await_point_mode(window, STAGE), error=exc)
        focus_bruker(10)
    return readback


def execute_scan(window, args, plan, confirm=input, *, focus=True):
    if getattr(args, "mode", "assist") == "auto":
        confirm = None
    resume = getattr(args, "resume_results", False)
    if window.running():
        if resume:
            raise WorkflowError("仍在采集，不能补存当前点")
        manual_step("启动前检查", "请等待当前循环结束，保存需要保留的结果并清空结果列表。",
                    confirm, lambda: await_point_mode(window))
    plan.directory.mkdir(parents=True, exist_ok=True)
    if focus:
        focus_bruker()
    actual_x = plan.start_x
    for index in range(plan.moves + 1):
        name = plan.name_at(index)
        print(f"测点 {index + 1}/{plan.moves + 1}：{name}，计划 X={plan.x_at(index):.3f} mm。", flush=True)
        if index:
            motion = Namespace(**(vars(args) | {"step_x": plan.step_x}))
            actual_x = position_next_point(window, motion, plan.x_at(index - 1), actual_x, plan.x_at(index), confirm)
        if resume and index == 0:
            await_point_mode(window)
            files = SpectrumFiles(plan.directory, name, args.count)
            files.verify_empty()
            print(f"补存 {name} 的 {args.count} 条现有光谱，跳过首点参数设置和 Acquire。", flush=True)
            saved = save_current_results(window, args, files, confirm)
            verified_group(saved, expected_x=plan.start_x)
        else:
            prepare_settings(window, name, args.count, confirm)
            saved = acquire_and_save(window, args, name, plan.directory, confirm)
        folder = None
        if getattr(args, "archive", False):
            point = f"{args.spectrum_base}-{plan.first_number + index}"
            folder = archive_directory(Path(args.output_root), args.material, point)
        clear_saved_results(window, args, plan.directory, name, confirm, files=saved, archive_to=folder)

    result_root = Path(args.output_root).resolve() / args.material if getattr(args, "archive", False) else plan.directory
    print(f"全部 {plan.moves + 1} 点已保存并核验，结果目录：{result_root}", flush=True)


def read_start_x(window, confirm=input):
    try:
        stage = window.popup(STAGE, STAGE_TITLES)
        if stage:
            window.click(stage, "stage-close")
            await_point_mode(window, STAGE)
        window.restore_main_focus()
        stage = open_popup(window, window.main, "stage-open", STAGE, STAGE_TITLES)
        field = window.stage_fields(stage)[0]

        def read_x():
            text = field.window_text().strip()
            return (decimal(text),) if text else None

        readback = wait_stable(read_x, 4, 0.5)
        if readback is None:
            raise WorkflowError("未读到稳定的 Stage X")
        window.click(stage, "stage-close")
        await_point_mode(window, STAGE)
        window.restore_main_focus()
        print(f"从 Stage 读取首点实际 X={readback[0]} mm。", flush=True)
        return readback[0]
    except Exception as exc:
        if confirm is None:
            raise WorkflowError(f"全自动已停止，无法自动读取首点 X：{exc}") from exc
        print(f"无法自动读取首点 X：{exc}", flush=True)
        print("请在 Bruker 核对首点位置，读取实际 X，关闭 Stage 后回到 PowerShell。", flush=True)
        while True:
            answer = operator_input(confirm, "请输入首点实际 X，或输入 STOP：")
            try:
                x = decimal(answer)
                await_point_mode(window, STAGE)
                focus_bruker(10)
                return x
            except WorkflowError as error:
                print(error, flush=True)


def run_scan(args, total_distance=None, *, confirm=input, from_dialog=False):
    mode = getattr(args, "mode", "assist")
    if mode == "auto":
        if args.manual_save or args.manual_clear or not args.auto_position:
            raise WorkflowError("全自动模式需要启用自动保存、清空和到位确认")
        confirm = None
    window = None
    if args.actual_x is None:
        if not args.apply:
            raise WorkflowError("省略 --actual-x 时，执行后在 Bruker 读取首点 X。离线预览可提供 --actual-x")
        window = OperatorWindow(args.pid)
        if not from_dialog:
            focus_bruker()
        args = Namespace(**(vars(args) | {"actual_x": read_start_x(window, confirm)}))
    plan = plan_scan(args, total_distance)
    print(f"运行模式：{'全自动' if mode == 'auto' else '人工接管测试'}。")
    print(f"测量计划：{plan.name_at(0)} → {plan.name_at(plan.moves)}，共 {plan.moves + 1} 点，每点 {args.count} 次。")
    print(f"X：{plan.start_x:.3f} → {plan.x_at(plan.moves):.3f} mm，移动 {plan.moves} 次，"
          f"步长 {plan.step_x:.3f} mm，总距离 {abs(plan.step_x) * plan.moves:.3f} mm。")
    print(f"导出：{plan.directory}")
    if getattr(args, "archive", False):
        print(f"归档：{Path(args.output_root).resolve() / args.material}/点位/点位-次数.spx")
    if getattr(args, "resume_results", False):
        print("补存模式，保留当前结果列表。程序将先保存并核验当前点，再换点采集。")
    if not args.apply:
        print("预览完成。按现场规程确认初始设置后，加 --apply 开始。")
        return
    if not getattr(args, "resume_results", False):
        print("请确认 Bruker 已启用循环和自动编号，首点已由操作员定位，采集结果区已清空。"
              "程序从当前位置测第一点，并为每点设置谱名、次数和 Number=1。")
    execute_scan(window or OperatorWindow(args.pid), args, plan, confirm, focus=window is None)

