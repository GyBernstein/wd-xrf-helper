"""Observe one operator-started Point Mode cycle and its exported spectra."""

import re
import sys
import time
from pathlib import Path

from .core import WorkflowError
from .preset import FIRST_CYCLE_NUMBER, MAIN_CLASS, unique


CYCLIC_CLASS = "TCyclicMeasurementForm.UnicodeClass"
POLL_SECONDS = 0.25


class PointModeWindow:
    def __init__(self, pid):
        if sys.platform != "win32":
            raise WorkflowError("采集状态监视需要 Windows")
        import pywintypes
        import win32gui
        import win32process

        self.win_error = pywintypes.error
        self.gui = win32gui
        self.process = win32process
        self.pid = pid
        self.main, _ = self.snapshot()
        self.thread_id = self.process.GetWindowThreadProcessId(self.main)[0]

    def snapshot(self):
        main, cycling = [], []

        def observe(handle, _):
            try:
                if not self.gui.IsWindowVisible(handle):
                    return True
                if self.process.GetWindowThreadProcessId(handle)[1] != self.pid:
                    return True
                window_class = self.gui.GetClassName(handle)
                if window_class == CYCLIC_CLASS:
                    cycling.append(handle)
                elif (window_class == MAIN_CLASS
                      and self.gui.GetWindowText(handle).strip().casefold() == "point mode"):
                    main.append(handle)
            except self.win_error:
                if self.gui.IsWindow(handle):
                    raise
            return True

        self.gui.EnumWindows(observe, None)
        main_handle = unique(main, "POINT MODE 主窗口")
        if len(cycling) > 1:
            raise WorkflowError("发现多个可见的循环采集窗口")
        return main_handle, bool(cycling)

    def running(self):
        main_handle, cycling = self.snapshot()
        if (main_handle != self.main
                or self.process.GetWindowThreadProcessId(main_handle)[0] != self.thread_id):
            raise WorkflowError("Bruker 窗口已变更，请核对当前循环")
        return cycling


def spectrum_filenames(point_name, count, *, first_number=FIRST_CYCLE_NUMBER):
    return tuple(f"{point_name} {cycle}.spx" for cycle in range(first_number, first_number + count))


class SpectrumFiles:
    def __init__(self, directory, name, count, *, first_number=FIRST_CYCLE_NUMBER):
        self.directory = Path(directory).resolve(strict=True)
        if not self.directory.is_dir():
            raise WorkflowError("导出路径必须是现有目录")
        self.name, self.count, self.first_number = name, count, first_number
        self.pattern = re.compile(rf"{re.escape(name)} ([0-9]+)\.spx", re.IGNORECASE | re.ASCII)
        self.expected = {filename.casefold() for filename in spectrum_filenames(name, count, first_number=first_number)}
        self.missing = self.expected.copy()

    def point_files(self):
        found = {}
        for path in self.directory.iterdir():
            if not self.pattern.fullmatch(path.name):
                continue
            key = path.name.casefold()
            if key in found:
                raise WorkflowError(f"发现重名光谱：{path.name}")
            if path.is_symlink() or not path.is_file():
                raise WorkflowError(f"目标不是常规光谱文件：{path.name}")
            found[key] = path
        return found

    def current_files(self):
        found = self.point_files()
        if unexpected := found.keys() - self.expected:
            path = found[min(unexpected)]
            raise WorkflowError(f"发现超出本点编号范围的文件：{path.name}")
        return found

    def verify_empty(self):
        if self.point_files():
            raise WorkflowError("导出目录已有本点光谱，请换一个目录或核对谱名后再开始")

    def recorded_group(self):
        found = self.point_files()
        if len(found) != self.count:
            raise WorkflowError(f"本点需要 {self.count} 个 .spx，目录有 {len(found)} 个")
        first = min(int(self.pattern.fullmatch(path.name)[1]) for path in found.values())
        if first < FIRST_CYCLE_NUMBER:
            raise WorkflowError("光谱组内编号必须为正数")
        group = SpectrumFiles(self.directory, self.name, self.count, first_number=first)
        if found.keys() != group.expected:
            raise WorkflowError("本点保存的光谱编号不连续")
        return group

    def snapshot(self):
        current = self.current_files()
        self.missing = self.expected - current.keys()
        if self.missing:
            return None
        stamps = []
        for path in sorted(current.values(), key=lambda item: item.name.casefold()):
            try:
                with path.open("rb") as stream:
                    if not stream.read(1):
                        return None
                    info = path.stat()
            except (FileNotFoundError, PermissionError):
                return None
            stamps.append((path, info.st_size, info.st_mtime_ns))
        return tuple(stamps)


def wait_stable(read, seconds, stable_seconds, *, clock=time.monotonic, sleep=time.sleep):
    deadline = clock() + seconds
    previous = None
    changed_at = None
    while clock() < deadline:
        value = read()
        now = clock()
        if now >= deadline:
            break
        if not value or value != previous:
            changed_at = now
        if value and now - changed_at >= stable_seconds:
            return value
        previous = value
        sleep(min(POLL_SECONDS, deadline - now))
    return None


def observe_single(window, start_timeout, cycle_timeout, emit=print):
    """Some M4 versions skip the cyclic progress dialog at Count=1."""
    if window.running():
        raise WorkflowError("已有采集正在运行")
    window.check_foreground(window.main)
    toolbar, _ = window.locate(window.main, "acquire")
    left, top, _, _ = window.gui.GetWindowRect(toolbar)
    # Keep hover effects and tooltips out of both reference and measurement.
    park = (left + 5, top + 5)
    window.mouse.move(coords=park)
    idle = wait_stable(lambda: window.acquire_caption(toolbar), 3, 0.5)
    if not idle or len(idle) < 20:
        raise WorkflowError("无法读取空闲 Acquire 按钮，未启动单次采集")
    if window.result_present() is not False:
        raise WorkflowError("单次采集前结果列表非空或被遮挡，未点击 Acquire")
    window.click(window.main, "acquire")
    window.mouse.move(coords=park)
    cyclic = False

    def started():
        nonlocal cyclic
        if window.running():
            cyclic = True
        if cyclic:
            return "循环窗口"
        caption = window.acquire_caption(toolbar)
        if caption is not None and len(caption ^ idle) >= len(idle) * 0.45:
            return "Acquire 按钮变化"
        return None

    signal = wait_stable(started, start_timeout, 0.5)
    if not signal:
        raise WorkflowError("未观察到循环窗口或 Acquire 按钮持续变化，无法确认单次采集启动，不重发 Acquire")
    emit(f"已观察到单次采集开始（{signal}），等待空闲和新光谱。", flush=True)

    def finished():
        nonlocal cyclic
        if window.running():
            cyclic = True
            return False
        if not window.gui.IsWindowEnabled(window.main):
            return False
        if not cyclic:
            caption = window.acquire_caption(toolbar)
            if caption is None or len(caption ^ idle) > len(idle) * 0.10:
                return False
        return window.result_present() is True

    if not wait_stable(finished, cycle_timeout, 1.5):
        raise WorkflowError("单次采集超时，未确认采集结束且出现新光谱，保留结果")
    emit("单次采集结束，已观察到新增光谱，继续核对谱名。", flush=True)


def observe_cycle(window, start_timeout, cycle_timeout, emit=print, *, trigger=None):
    if window.running():
        raise WorkflowError("已有循环在运行，请在下一次点击 Acquire 前启动监视")
    if trigger is None:
        emit("监视已就绪。请在 Bruker 手动核对参数并点击一次 Acquire。", flush=True)
    else:
        trigger()
    if wait_stable(window.running, start_timeout, 0) is None:
        raise WorkflowError("超时，未观察到循环采集窗口出现")
    emit("已观察到循环采集开始。", flush=True)
    if wait_stable(lambda: not window.running(), cycle_timeout, 1) is None:
        raise WorkflowError("超时，循环采集窗口尚未稳定退出")


def monitor_point(window, files, start_timeout, cycle_timeout, save_timeout, emit=print, *, trigger=None):
    files.verify_empty()
    observe_cycle(window, start_timeout, cycle_timeout, emit, trigger=trigger)
    await_export(window, files, save_timeout, emit)


def await_export(window, files, save_timeout, emit=print):
    emit(f"循环窗口已退出。请在 Bruker 核对结果并导出本点全部 .spx 到 {files.directory}", flush=True)

    def read_export():
        if window.running():
            raise WorkflowError("保存核对期间又出现循环采集窗口，请核对本点状态")
        return files.snapshot()

    results = wait_stable(read_export, save_timeout, 2)
    if results is None:
        if files.missing:
            missing = ", ".join(sorted(files.missing)[:8])
            raise WorkflowError(f"保存核验超时，仍缺少 {len(files.missing)} 个文件（示例：{missing}）")
        raise WorkflowError("保存核验超时，文件仍在写入、为空或暂不可读")
    emit(f"核验通过：{len(results)} 个本点新 .spx 文件，可读且大小与修改时间已稳定。", flush=True)


def validate_point_options(pid, name, count, *timeouts):
    if (pid <= 0 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name)
            or not 1 <= count <= 100 or min(timeouts) <= 0):
        raise WorkflowError("请输入正确的 PID、谱名前缀、1–100 次采集和正数超时")


def watch_point(pid, name, count, directory, start_timeout, cycle_timeout, save_timeout, click_acquire=False):
    validate_point_options(pid, name, count, start_timeout, cycle_timeout, save_timeout)
    files = SpectrumFiles(directory, name, count)
    if not click_acquire:
        monitor_point(PointModeWindow(pid), files, start_timeout, cycle_timeout, save_timeout)
        return

    from .actions import OperatorWindow
    window = OperatorWindow(pid)
    window.locate(window.main, "acquire")

    def trigger():
        print("请在 4 秒内切回 POINT MODE。工具将按一次 Acquire。", flush=True)
        time.sleep(4)
        files.verify_empty()
        window.click(window.main, "acquire")

    monitor_point(window, files, start_timeout, cycle_timeout, save_timeout, trigger=trigger)
