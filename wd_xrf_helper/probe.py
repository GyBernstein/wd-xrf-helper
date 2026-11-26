"""Bounded, read-only inspection of a Windows process."""

from collections import deque
import subprocess
import sys
import time


def inspect(pid, backend, depth, limit, timeout, title, window_class=None, details=False, at_cursor=False):
    if sys.platform != "win32":
        print("错误：控件探测需要 Windows", file=sys.stderr)
        return 1
    command = [sys.executable, "-u", "-m", "wd_xrf_helper.probe",
               str(pid), backend, str(depth), str(limit), window_class or "",
               str(int(details)), str(int(at_cursor)), title or ""]
    try:
        return subprocess.run(command, timeout=timeout, check=False).returncode
    except subprocess.TimeoutExpired:
        print(f"探测达到 {timeout:g} 秒上限，已结束。可用 --window-title 缩小范围。",
              file=sys.stderr)
        return 124
    except KeyboardInterrupt:
        print("探测已取消。", file=sys.stderr)
        return 130


def print_tree(roots, pid, backend, depth, limit, emit=print, *, details=False):
    pending = deque((0, info) for info in roots)
    seen = set()
    count = 0
    while pending:
        level, info = pending.popleft()
        if info.process_id != pid:
            continue
        handle = info.handle
        runtime_id = getattr(info, "runtime_id", None) if backend == "uia" else None
        key = ("handle", handle) if handle else None
        if runtime_id:
            key = ("runtime", runtime_id)
        if key is not None:
            if key in seen:
                continue
            seen.add(key)
        if count == limit:
            emit(f"已达到输出上限（{limit} 项）。")
            return
        extra = [f"PID={pid}"] if level == 0 else []
        if handle:
            extra.append(f"hwnd=0x{handle:X}")
        if info.control_id is not None:
            extra.append(f"id={info.control_id}")
        auto_id = getattr(info, "automation_id", None)
        if auto_id:
            extra.append(f"automation_id={auto_id!r}")
        if details:
            extra.append(state_of(info))
        name = info.name or ""
        if not details:
            name = name[:160]
        emit(f"{'  ' * level}{info.class_name} name={name!r} {' '.join(extra)}")
        count += 1
        if level < depth:
            # Explore immediate children only, and never descend after filling the output budget.
            if count == limit:
                emit(f"已达到输出上限（{limit} 项）。")
                return
            pending.extendleft((level + 1, child) for child in reversed(info.children()))
    emit(f"探测结束，共 {count} 项。")


def state_of(info):
    box = info.rectangle
    return (f"visible={int(info.visible)} enabled={int(info.enabled)} "
            f"rect=({box.left},{box.top},{box.right},{box.bottom})")


def print_at_cursor(pid, limit):
    import win32api
    import win32gui
    from pywinauto.win32_element_info import HwndElementInfo

    print("请把鼠标移到目标按钮上，保持不动。3 秒后读取位置。", file=sys.stderr)
    time.sleep(3)
    x, y = win32api.GetCursorPos()
    handle = win32gui.WindowFromPoint((x, y))
    if not handle:
        raise RuntimeError("鼠标下方没有可读取的窗口")
    info = HwndElementInfo(handle)
    if info.process_id != pid:
        raise RuntimeError("鼠标下方窗口不属于指定 PID，请检查遮挡和 PID")
    print(f"cursor=({x},{y})")
    seen = set()
    while info is not None and info.process_id == pid and info.handle not in seen and len(seen) < limit:
        seen.add(info.handle)
        box = info.rectangle
        print(f"{info.class_name} name={(info.name or '')[:160]!r} hwnd=0x{info.handle:X} "
              f"offset=({x-box.left},{y-box.top}) {state_of(info)}")
        info = info.parent


def worker(pid, backend, depth, limit, window_class, details, at_cursor, title):
    try:
        from pywinauto.application import Application
    except ImportError:
        print('无法导入 pywinauto，请先运行 python -m pip install ".[windows]"。', file=sys.stderr)
        return 1
    try:
        if at_cursor:
            print_at_cursor(pid, limit)
            return 0
        app = Application(backend=backend).connect(process=pid)
        roots = [
            window.element_info for window in app.windows()
            if (not title or title.casefold() in window.window_text().casefold())
            and (not window_class or window.element_info.class_name.casefold() == window_class.casefold())
        ]
        if not roots:
            print("没有找到匹配窗口，请核对 PID、窗口标题和类名。", file=sys.stderr)
            return 1
        print_tree(roots, pid, backend, depth, limit, details=details)
    except Exception as exc:
        print(f"探测失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    _, pid, backend, depth, limit, window_class, details, at_cursor, title = sys.argv
    raise SystemExit(worker(int(pid), backend, int(depth), int(limit), window_class,
                            details == "1", at_cursor == "1", title))
