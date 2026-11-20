"""Bounded, read-only inspection of a Windows process."""

from collections import deque
import subprocess
import sys


def inspect(pid, backend, depth, limit, timeout, title):
    if sys.platform != "win32":
        print("错误：控件探测需要 Windows", file=sys.stderr)
        return 1
    command = [sys.executable, "-u", "-m", "wd_xrf_helper.probe",
               str(pid), backend, str(depth), str(limit), title or ""]
    try:
        return subprocess.run(command, timeout=timeout, check=False).returncode
    except subprocess.TimeoutExpired:
        print(f"探测达到 {timeout:g} 秒上限，已结束。可用 --window-title 缩小范围。",
              file=sys.stderr)
        return 124
    except KeyboardInterrupt:
        print("探测已取消。", file=sys.stderr)
        return 130


def print_tree(roots, pid, backend, depth, limit, emit=print):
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
        name = (info.name or '')[:160]
        emit(f"{'  ' * level}{info.class_name} name={name!r} {' '.join(extra)}")
        count += 1
        if level < depth:
            # Explore immediate children only, and never descend after filling the output budget.
            if count == limit:
                emit(f"已达到输出上限（{limit} 项）。")
                return
            pending.extendleft((level + 1, child) for child in reversed(info.children()))
    emit(f"探测结束，共 {count} 项。")


def worker(pid, backend, depth, limit, title):
    try:
        from pywinauto.application import Application
    except ImportError:
        print('无法导入 pywinauto，请先运行 python -m pip install ".[windows]"。', file=sys.stderr)
        return 1
    try:
        app = Application(backend=backend).connect(process=pid)
        roots = [
            window.element_info for window in app.windows()
            if not title or title.casefold() in window.window_text().casefold()
        ]
        if not roots:
            print("没有找到匹配窗口，请核对 PID 和窗口标题。", file=sys.stderr)
            return 1
        print_tree(roots, pid, backend, depth, limit)
    except Exception as exc:
        print(f"探测失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    _, pid, backend, depth, limit, title = sys.argv
    raise SystemExit(worker(int(pid), backend, int(depth), int(limit), title))
