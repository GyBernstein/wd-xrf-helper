"""Tk parameter dialog for the existing fixed-step scan."""

from argparse import Namespace
from pathlib import Path
import sys

from .core import WorkflowError, decimal, identifier
from .preset import MAIN_CLASS
from .run_two import scan_moves
from .watch_point import validate_point_options


def scan_distance(step, distance, points):
    count = int(points) if points else None
    if count is not None and count < 2:
        raise WorkflowError("测量点数至少为 2，包含首点")
    if not distance and count is None:
        raise WorkflowError("请输入总距离或测量点数")
    length = decimal(distance) if distance else abs(decimal(step)) * (count - 1)
    planned = scan_moves(step, length) + 1
    if count is not None and planned != count:
        raise WorkflowError("测量点数应等于总距离除以步长再加 1")
    return length


def point_mode_pid():
    import win32gui
    import win32process

    pids = set()

    def collect(handle, _):
        if (win32gui.IsWindowVisible(handle) and win32gui.GetClassName(handle) == MAIN_CLASS
                and win32gui.GetWindowText(handle).strip().casefold() == "point mode"):
            pids.add(win32process.GetWindowThreadProcessId(handle)[1])
        return True

    win32gui.EnumWindows(collect, None)
    return str(next(iter(pids))) if len(pids) == 1 else ""


def scan_parameters():
    if sys.platform != "win32":
        raise WorkflowError("总距离测量窗口需要 Windows")
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    root = tk.Tk()
    root.title("Bruker 总距离测量")
    root.resizable(False, False)
    panel = ttk.Frame(root, padding=20)
    panel.grid()
    panel.columnconfigure(1, weight=1)
    values = {}
    fields = (
        ("material", "料号", ""),
        ("output", "保存目录", r"D:\DATA\POINT\1"),
        ("step", "步长（mm）", "5"),
        ("distance", "总测量距离（mm）", ""),
        ("points", "测量点数（含首点）", ""),
        ("first", "起始文件编号", "1"),
        ("base", "谱名基名", "7973"),
        ("count", "每点采集次数", "3"),
        ("pid", "Bruker PID", point_mode_pid()),
    )
    for row, (key, label, initial) in enumerate(fields):
        ttk.Label(panel, text=label).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=4)
        values[key] = tk.StringVar(value=initial)
        entry = ttk.Entry(panel, textvariable=values[key], width=33)
        entry.grid(row=row, column=1, sticky="ew", pady=4)
        if row == 0:
            entry.focus_set()

    def browse():
        folder = filedialog.askdirectory(parent=root, initialdir=values["output"].get(), mustexist=True)
        if folder:
            values["output"].set(folder)

    ttk.Button(panel, text="浏览…", command=browse).grid(row=1, column=2, padx=(8, 0))
    mode = tk.StringVar(value="全自动")
    ttk.Label(panel, text="运行模式").grid(row=9, column=0, sticky="w", padx=(0, 12), pady=4)
    ttk.Combobox(panel, textvariable=mode, values=("全自动", "人工接管测试"),
                 state="readonly").grid(row=9, column=1, sticky="ew", pady=4)
    ttk.Label(panel, text="总距离与测量点数任选一项。每步减小 X，执行时从 Stage 读取起点。",
              wraplength=405).grid(row=10, column=0, columnspan=3, sticky="w", pady=(12, 4))
    ttk.Label(panel, text="全自动遇到核验失败即停止。人工接管测试可按 PowerShell 提示继续。",
              wraplength=405).grid(row=11, column=0, columnspan=3, sticky="w")
    ttk.Label(panel, text="执行前请在 Bruker 定位首点并确认样品的移动路径。",
              wraplength=405).grid(row=12, column=0, columnspan=3, sticky="w", pady=(4, 0))
    resume = tk.BooleanVar(value=False)
    ttk.Checkbutton(panel, text="补存当前点后继续（首点已测完、未保存，载台未移动）",
                    variable=resume).grid(row=13, column=0, columnspan=3, sticky="w", pady=(8, 0))
    result = None

    def accept():
        nonlocal result
        data = {key: var.get().strip() for key, var in values.items()}
        try:
            material = identifier(data["material"])
            directory = Path(data["output"])
            if not data["output"] or not directory.is_dir():
                raise WorkflowError("请选择已存在的保存目录")
            length = scan_distance(data["step"], data["distance"], data["points"])
            pid = int(data["pid"] or point_mode_pid() or "0")
            first, count = int(data["first"]), int(data["count"])
            if first < 1 or not data["base"]:
                raise WorkflowError("请输入正数起始编号和谱名基名")
            validate_point_options(pid, f"{material}-{data['base']}-{first}", count, 120)
        except (ValueError, OSError) as exc:
            messagebox.showerror("请检查参数", str(exc), parent=root)
            return
        search_root = Path(r"D:\DATA")
        result = Namespace(pid=pid, output_root=directory, flat_output=True, material=material,
                           spectrum_base=data["base"], first_number=first, count=count,
                           distance_mm=length, actual_x=None, step_x=data["step"],
                           x_direction="decrease", x_min=None, x_max=None, max_step=None,
                           save_search_root=search_root if search_root.is_dir() else None,
                           cycle_timeout=14400, save_timeout=120, apply=True,
                           auto_position=True, manual_save=False, manual_clear=False, archive=True,
                           resume_results=resume.get(),
                           mode="auto" if mode.get() == "全自动" else "assist")
        root.destroy()

    buttons = ttk.Frame(panel)
    buttons.grid(row=14, column=0, columnspan=3, sticky="e", pady=(14, 0))
    ttk.Button(buttons, text="取消", command=root.destroy).pack(side="left", padx=(0, 8))
    ttk.Button(buttons, text="执行", command=accept).pack(side="left")
    root.mainloop()
    return result
