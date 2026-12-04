"""Supervised, one-shot Point Mode actions using the measured Win32 layout."""

import ctypes
from dataclasses import dataclass
from datetime import date
from pathlib import Path
import re
import time
import xml.etree.ElementTree as ET

from .core import WorkflowError, decimal, identifier
from .preset import SETTINGS_CLASS, unique
from .watch_point import PointModeWindow, SpectrumFiles, spectrum_filenames, validate_point_options, wait_stable


STAGE = "TStageControlSettingsForm.UnicodeClass"
SAVE = "TRTOpenSaveDialog.UnicodeClass"
SAVE_TITLES = ("SAVE", "SAVE SPECTRUM")
EXPORT = "TSpectrumExportImportMenuForm.UnicodeClass"
RESULT_GRID = ("TRTMultiGrid.UnicodeClass", "TScrollGridFrame", "TPanel",
               "TPanel", "TPanel", "TSpectrumMeasureFrame")


@dataclass(frozen=True)
class Anchor:
    # Class path from the hit control to its nearest named frame.
    lineage: tuple
    offset: tuple
    width: tuple
    height: tuple


ANCHORS = {
    "acquire": Anchor(("TPanel", "TPanel", "TSpectrumMeasureFrame"), (274, 31), (510, 510), (51, 51)),
    "settings": Anchor(("TPanel", "TPanel", "TSpectrumMeasureFrame"), (319, 33), (510, 510), (51, 51)),
    "stage-open": Anchor(("TRTMultiGrid.UnicodeClass", "TPanel", "THardwareMeasureFrame"),
                         (157, 71), (2535, 2543), (81, 81)),
    "stage-go": Anchor(("TPanel", "TPanel", "TPanel", STAGE), (357, 317), (440, 440), (525, 525)),
    "stage-close": Anchor(("TPanel", "TPanel", STAGE), (229, 36), (453, 453), (63, 63)),
    "export-arrow": Anchor(("TPanel", "TSpectrumMeasureFrame"), (9, 54), (45, 45), (823, 855)),
    "save-confirm": Anchor(("TPanel", "TPanel", "TPanel", "TPanel", SAVE),
                           (158, 51), (273, 273), (163, 163)),
}

POPUP_PANELS = {"settings-ok": ("TPanel", "TPanel", SETTINGS_CLASS), "export-save": ("TPanel", EXPORT)}

def anchor_point(anchor, rect):
    left, top, right, bottom = rect
    if not (anchor.width[0] <= right - left <= anchor.width[1]
            and anchor.height[0] <= bottom - top <= anchor.height[1]):
        return None
    dx, dy = anchor.offset
    if not (0 <= dx < right - left and 0 <= dy < bottom - top):
        return None
    return left + dx, top + dy


def popup_panel_point(action, rect, parent):
    left, top, right, bottom = rect
    p_left, p_top, p_right, p_bottom = parent
    width, height = right - left, bottom - top
    if not (width > 0 and height > 0 and p_top <= top
            and 0 <= left - p_left <= 8 and 0 <= p_right - right <= 8
            and 0 <= p_bottom - bottom <= 8):
        return None
    if action == "settings-ok":
        # The full-width footer below Spectrum is the only short panel aligned with the bottom.
        if 0.027 <= height / (p_bottom - p_top) <= 0.045:
            return left + round(width * 0.43), top + height // 2
    elif 0 <= top - p_top <= 8 and 0.30 <= width / height <= 0.34:
        # Spectrum → Save is the first Save entry. The other Save entries sit lower.
        return left + round(width * 0.22), top + round(height * 0.18)
    return None


class OperatorWindow(PointModeWindow):
    def __init__(self, pid):
        # Initialize DPI handling the same way as the original Win32 probe.
        from pywinauto import keyboard, mouse, win32functions, win32structures
        from pywinauto.controls.hwndwrapper import HwndWrapper
        from pywinauto.controls.win32_controls import EditWrapper

        self.keyboard = keyboard
        self.mouse = mouse
        self.win32functions = win32functions
        self.win32structures = win32structures
        self.get_pixel = ctypes.WinDLL("gdi32").GetPixel
        self.get_pixel.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        self.get_pixel.restype = ctypes.c_uint
        self.edit = EditWrapper
        self.wrap = HwndWrapper
        super().__init__(pid)

    def popup(self, class_name, titles=()):
        found = []

        def collect(handle, _):
            if (self.gui.IsWindowVisible(handle)
                    and self.gui.GetClassName(handle) == class_name
                    and self.process.GetWindowThreadProcessId(handle)[1] == self.pid
                    and (not titles or self.gui.GetWindowText(handle).strip().upper() in titles)):
                found.append(handle)
            return True

        self.gui.EnumWindows(collect, None)
        if not found:
            return None
        return unique(found, class_name)

    def children(self, root, class_name):
        found = []

        def collect(handle, _):
            if (self.gui.IsWindowVisible(handle) and self.gui.IsWindowEnabled(handle)
                    and self.gui.GetClassName(handle) == class_name
                    and self.process.GetWindowThreadProcessId(handle)[1] == self.pid):
                found.append(handle)
            return True

        self.gui.EnumChildWindows(root, collect, None)
        return found

    def match_lineage(self, handle, classes):
        for name in classes:
            if not handle or self.gui.GetClassName(handle) != name:
                return False
            handle = self.gui.GetParent(handle)
        return True

    def locate(self, root, action):
        anchor = ANCHORS.get(action)
        lineage = anchor.lineage if anchor else POPUP_PANELS[action]
        candidates, seen = [], []
        for handle in self.children(root, lineage[0]):
            if self.match_lineage(handle, lineage):
                rect = self.gui.GetWindowRect(handle)
                seen.append(rect)
                if anchor:
                    point = anchor_point(anchor, rect)
                else:
                    parent = self.gui.GetWindowRect(self.gui.GetParent(handle))
                    point = popup_panel_point(action, rect, parent)
                if point is not None:
                    candidates.append((handle, point))
        if not candidates and not anchor:
            # A transient popup may be drawable before the control enumeration catches up.
            left, top, right, bottom = self.gui.GetWindowRect(root)
            if action == "settings-ok":
                guess = (left + round((right - left) * 0.43), bottom - round((bottom - top) * 0.026))
            else:
                guess = (left + round((right - left) * 0.22), top + round((bottom - top) * 0.18))
            handle = self.gui.WindowFromPoint(guess)
            if self.match_lineage(handle, lineage):
                parent = self.gui.GetParent(handle)
                if (parent if action == "export-save" else self.gui.GetParent(parent)) == root:
                    rect = self.gui.GetWindowRect(handle)
                    point = popup_panel_point(action, rect, self.gui.GetWindowRect(parent))
                    if point is not None:
                        candidates.append((handle, point))
        label = f"{action} 的布局锚点"
        if len(candidates) != 1:
            label += f"；窗口={self.gui.GetWindowRect(root)}，同类面板={seen[:10]}"
        return unique(candidates, label)

    def check_foreground(self, root):
        foreground = self.gui.GetForegroundWindow()
        owned_menu = (foreground == self.main and self.gui.GetClassName(root) == EXPORT
                      and self.gui.GetParent(root) == self.main)
        if (foreground != root and not owned_menu) or not self.gui.IsWindowEnabled(root):
            raise WorkflowError("目标 Bruker 窗口不在前台或当前禁用")

    def result_grid(self, root):
        grids = [handle for handle in self.children(root, RESULT_GRID[0])
                 if self.match_lineage(handle, RESULT_GRID)]
        if not grids:
            return None
        return unique(grids, "光谱结果列表")

    def result_row(self, root):
        grid = self.result_grid(root)
        if not grid:
            raise WorkflowError("找不到可见的光谱列表，请先完成本点采集")
        left, top, right, bottom = self.gui.GetWindowRect(grid)
        if right - left < 420 or bottom - top < 18:
            raise WorkflowError("光谱结果列表范围与现场布局不一致")
        # First data row, using the counts column away from the editable name.
        return grid, (left + 270, top + 10)

    def focused_handle(self):
        info = self.win32structures.GUITHREADINFO()
        info.cbSize = ctypes.sizeof(info)
        if not self.win32functions.GetGUIThreadInfo(self.thread_id, ctypes.byref(info)):
            raise WorkflowError("无法读取结果列表的键盘焦点")
        return info.hwndFocus

    def has_focus(self, handle):
        return self.focused_handle() == handle

    def type_setting(self, root, control, value):
        left, top, right, bottom = self.gui.GetWindowRect(control.handle)
        self.click_at(root, control.handle, (left + min(10, (right - left) // 2), (top + bottom) // 2))
        self.check_foreground(root)
        if not self.has_focus(control.handle):
            raise WorkflowError("采集设置输入框未取得焦点")
        # Normal edit and focus events commit Delphi spin-edit values.
        self.keyboard.send_keys("{HOME}+{END}" + value, vk_packet=False)
        self.check_foreground(root)
        if not self.has_focus(control.handle) or control.window_text() != value:
            raise WorkflowError(f"采集设置键入后未读到 {value!r}")
        self.keyboard.send_keys("{TAB}")

    def select_results(self, root):
        grid, point = self.result_row(root)
        self.click_at(root, grid, point)
        if wait_stable(lambda: self.has_focus(grid), 1, 0) is None:
            # A second click on a different non-editable cell can focus the grid.
            self.click_at(root, grid, (point[0] + 120, point[1]))
            if wait_stable(lambda: self.has_focus(grid), 2, 0) is None:
                focus = self.focused_handle()
                kind = self.gui.GetClassName(focus) if focus else "无"
                raise WorkflowError(f"光谱列表未取得焦点（当前 {kind}），请选中一条结果后按 Ctrl+A")
        self.check_foreground(root)
        if not self.has_focus(grid):
            raise WorkflowError("结果列表焦点已变化，未发送 Ctrl+A")
        self.keyboard.send_keys("^a")
        time.sleep(0.3)
        if not self.has_focus(grid):
            raise WorkflowError("全选后光谱列表焦点发生变化，请核对选中结果")

    def clear_results(self, root):
        self.check_foreground(root)
        grid = self.result_grid(root)
        if not grid:
            return
        panel, _ = self.locate(root, "export-arrow")
        _, top, right, _ = self.gui.GetWindowRect(grid)
        panel_left, panel_top, panel_right, panel_bottom = self.gui.GetWindowRect(panel)
        if not (0 <= panel_left - right <= 10 and panel_top <= top + 4
                and top + 15 < panel_bottom and panel_right - panel_left == 45):
            raise WorkflowError("红色 × 所在区域与现场布局不一致")
        dc = self.gui.GetDC(0)
        try:
            point = find_red_cross(lambda x, y: self.get_pixel(int(dc), x, y),
                                   panel_left + 22, top + 10)
        finally:
            self.gui.ReleaseDC(0, dc)
        if point is None:
            raise WorkflowError("未唯一识别到结果列表右侧的红色 ×")
        self.click_at(root, panel, point)
        # Check the icon in its normal state, after moving off the hover area.
        self.mouse.move(coords=(point[0] - 45, point[1]))

        def cleared():
            self.check_foreground(root)
            if not self.result_grid(root):
                return True
            if self.gui.WindowFromPoint(point) != panel:
                return False
            dc = self.gui.GetDC(0)
            try:
                x, y = point
                colors = (self.get_pixel(int(dc), px, py)
                          for px in range(x - 6, x + 7) for py in range(y - 6, y + 7))
                return all(color != 0xFFFFFFFF and not is_red(color) for color in colors)
            finally:
                self.gui.ReleaseDC(0, dc)

        if wait_stable(cleared, 3, 0.5) is None:
            raise WorkflowError("点击红色 × 后未能确认列表清空")

    def click(self, root, action):
        # The custom popup may become visible just before Delphi lays out its inner panel.
        if action in POPUP_PANELS:
            error = None

            def locate_panel():
                nonlocal error
                try:
                    return self.locate(root, action)
                except WorkflowError as exc:
                    error = exc
                    return None

            result = wait_stable(locate_panel, 2, 0)
            if result is None:
                raise error or WorkflowError(f"{action} 未能定位")
            handle, point = result
        else:
            handle, point = self.locate(root, action)
        self.click_at(root, handle, point)

    def click_at(self, root, handle, point):
        if self.running():
            raise WorkflowError("循环采集窗口仍可见，未执行点击")
        self.check_foreground(root)
        # A point in a custom-drawn button should resolve to the exact probed container.
        if self.gui.WindowFromPoint(point) != handle:
            raise WorkflowError("点击位置与日志中的容器不匹配，或已被其他窗口遮挡")
        self.check_foreground(root)
        self.mouse.click(button="left", coords=point)

    def stage_fields(self, root):
        fields = self.children(root, "TFlatSpinEditFloat.UnicodeClass")
        panel = self.locate(root, "stage-go")[0]
        fields = [handle for handle in fields if self.gui.GetParent(handle) == panel]
        if len(fields) != 3:
            raise WorkflowError("无法在同一载台面板定位 X/Y/Z 三个输入框")
        fields.sort(key=lambda handle: self.gui.GetWindowRect(handle)[1])
        boxes = [self.gui.GetWindowRect(handle) for handle in fields]
        if len({box[0] for box in boxes}) != 1 or any(a[3] > b[1] for a, b in zip(boxes, boxes[1:])):
            raise WorkflowError("载台 X/Y/Z 布局与日志不一致")
        return [self.edit(handle) for handle in fields]


def is_red(value):
    return value != 0xFFFFFFFF and (value & 255) > 175 and (
        (value >> 8) & 255) < 110 and ((value >> 16) & 255) < 110


def find_red_cross(pixel, guess_x, guess_y):
    diagonal = ((0, 0), (-4, -4), (4, -4), (-4, 4), (4, 4))
    off_diagonal = ((0, -4), (0, 4), (-4, 0), (4, 0))
    hits = []
    for y in range(guess_y - 4, guess_y + 5):
        for x in range(guess_x - 12, guess_x + 13):
            if (all(is_red(pixel(x + dx, y + dy)) for dx, dy in diagonal)
                    and not any(is_red(pixel(x + dx, y + dy)) for dx, dy in off_diagonal)):
                hits.append((x, y))
    if not hits or max(x for x, _ in hits) - min(x for x, _ in hits) > 3 or (
            max(y for _, y in hits) - min(y for _, y in hits) > 3):
        return None
    return hits[len(hits) // 2]


def calculate_stage_target(current, step, minimum, maximum, max_step):
    start, advance, low, high, limit = map(decimal, (current, step, minimum, maximum, max_step))
    target = start + advance
    if low >= high or limit <= 0 or not advance or abs(advance) > limit:
        raise WorkflowError("X 步长为零、超过单次上限，或 X 范围无效")
    if not (low <= start <= high and low <= target <= high):
        raise WorkflowError("当前位置或目标超出现场确认的 X 范围")
    if target != target.quantize(decimal("0.001")):
        raise WorkflowError("目标 X 无法按现场控件的三位小数设置")
    return start, target


def move_stage(window, root, args, *, verified_x=None):
    start, target = calculate_stage_target(args.actual_x, args.step_x, args.x_min, args.x_max, args.max_step)
    fields = window.stage_fields(root)
    initial = tuple(field.window_text().strip() for field in fields)
    for readback in initial:
        decimal(readback)
    displayed_x = decimal(initial[0])
    current_x = start if verified_x is None else verified_x
    if abs(displayed_x - current_x) > decimal("0.01"):
        raise WorkflowError("弹窗 X 与人工核对的当前实际 X 相差超过 0.01 mm")
    if (not decimal(args.x_min) <= displayed_x <= decimal(args.x_max)
            or abs(target - displayed_x) > decimal(args.max_step)):
        raise WorkflowError("按载台当前值计算的移动超出 X 范围或单次步长上限")
    print(f"载台 X：当前 {displayed_x} mm，计划 {target:.3f} mm，Y/Z = {initial[1]} / {initial[2]} mm。")
    if not args.apply:
        return
    window.check_foreground(root)
    fields[0].set_edit_text(f"{target:.3f}")
    updated = tuple(field.window_text().strip() for field in fields)
    if decimal(updated[0]) != target or updated[1:] != initial[1:]:
        raise WorkflowError("X 读回或 Y/Z 校验失败，未点击 Go!")
    window.click(root, "stage-go")
    print("已点击一次 Go!。请在 Bruker 核对实际到位。")


def export_directory(prefix, material, today=None):
    root = Path(prefix).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise WorkflowError("保存前缀必须是现有目录")
    stamp = (today or date.today()).strftime("%y%m%d")
    # Preserve material case, but restrict all user-supplied path components.
    return root / stamp / identifier(material)


def planned_export_directory(args):
    if not args.flat_output:
        return export_directory(args.output_root, args.material)
    root = Path(args.output_root).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise WorkflowError("保存目录必须是现有目录")
    return root


def verify_saved_spectra(directory, name, count, *, first_number=1):
    files = SpectrumFiles(directory, name, count, first_number=first_number)
    files_found = files.current_files()
    if files_found.keys() != files.expected:
        raise WorkflowError(f"测点 {name} 的文件不完整，保留结果列表")
    for path in files_found.values():
        try:
            root = ET.parse(path).getroot()
        except (ET.ParseError, OSError) as exc:
            raise WorkflowError(f"{path.name} 无法读成 SPX，保留结果列表") from exc
        data = root.find("./ClassInstance[@Type='TRTSpectrum']")
        if root.tag != "TRTSpectrum" or data is None or not (data.findtext("Channels") or "").strip():
            raise WorkflowError(f"{path.name} 缺少 Bruker 光谱或通道数据，保留结果列表")
        native_name = data.get("Name", "")
        if native_name.casefold() != path.stem.casefold():
            raise WorkflowError(f"{path.name} 的 SPX 内部谱名为 {native_name!r}，请按原谱名导出，保留结果列表")


def selected_names(text, expected):
    value = text.strip()
    if value.startswith('"'):
        if not re.fullmatch(r'(?:\s*"[^"\\/:]+"\s*)+', value):
            raise WorkflowError("保存窗口中的光谱文件名列表格式无法识别")
        names = re.findall(r'"([^"]+)"', value)
    else:
        names = [value]
    if len(names) != len(expected) or {item.casefold() for item in names} != expected:
        sample = ", ".join(names[:6])[:240] or "空"
        missing = ", ".join(sorted(expected - {item.casefold() for item in names})[:5])
        raise WorkflowError(f"保存已停止。预期 {len(expected)} 条，选中 {sum(bool(n) for n in names)} 条"
                            f"（示例：{sample}）。缺少：{missing or '无'}。请检查 Ctrl+A 和采集次数")
    return names


def save_spectra(window, root, args, *, directory=None):
    validate_point_options(args.pid, args.spectrum_name, args.count, args.save_timeout)
    if directory is None:
        directory = planned_export_directory(args)
    if not directory.is_relative_to(Path(args.output_root).expanduser().resolve(strict=True)):
        raise WorkflowError("目标目录不在指定保存前缀内")
    if directory.resolve() != directory:
        raise WorkflowError("日期或料号目录通过链接重定向，请选择普通目录")
    if directory.exists():
        SpectrumFiles(directory, args.spectrum_name, args.count).verify_empty()
    kind = unique(window.children(root, "TFlatComboBox.UnicodeClass"), "保存文件格式")
    if "(*.spx)" not in window.wrap(kind).window_text().casefold():
        raise WorkflowError("请先在 Bruker 选择 .spx 光谱格式")
    field = window.edit(unique(window.children(root, "TFlatEdit.UnicodeClass"), "保存文件名"))
    expected = {name.casefold() for name in spectrum_filenames(args.spectrum_name, args.count)}
    original_names = field.window_text().strip()
    names = selected_names(original_names, expected)
    print(f"保存目录：{directory}；文件 {len(names)} 个，首个：{names[0]}")
    if not args.apply:
        return
    window.check_foreground(root)
    directory.mkdir(parents=True, exist_ok=True)
    files = SpectrumFiles(directory, args.spectrum_name, args.count)
    files.verify_empty()
    if len(names) == 1:
        paths = str(directory / names[0])
    else:
        # Keep the separators used by this version of Bruker's multi-file field.
        paths = re.sub(r'"([^"]+)"', lambda match: f'"{directory / match[1]}"', original_names)
    field.set_edit_text(paths)
    if field.window_text().strip() != paths:
        raise WorkflowError("保存路径未完整写入，可能超过对话框容量，未点击保存")
    window.click(root, "save-confirm")

    def saved():
        if (window.popup(SAVE, SAVE_TITLES)
                or not window.gui.IsWindowEnabled(window.main)):
            return None
        return files.snapshot()

    if wait_stable(saved, args.save_timeout, 2) is None:
        raise WorkflowError("未证实保存完成。请核对 Bruker 对话框和目标目录，再决定是否重试")
    print(f"已核对 {len(names)} 个新增、非空、稳定的 .spx 文件。")


def operate(args):
    window = OperatorWindow(args.pid)
    if window.running():
        raise WorkflowError("循环采集正在运行，请等待整组结束")
    action = args.action
    popup_class, titles = {
        "stage-go": (STAGE, ("CONFIGURATION STAGE",)),
        "save-point": (SAVE, SAVE_TITLES),
        "export-save": (EXPORT, ()),
    }.get(action, (None, ()))
    if args.apply:
        print("请在 4 秒内切回 Bruker，并打开该动作需要的窗口。", flush=True)
        time.sleep(4)
        if window.running():
            raise WorkflowError("循环采集已开始，未执行单步动作")
    # The export popup can disappear when PowerShell takes focus. For an
    # applied action, get a fresh handle after the operator reopens it.
    root = window.popup(popup_class, titles) if popup_class else window.main
    if not root:
        raise WorkflowError("请先在 Bruker 打开本动作需要的窗口")
    if action == "select-all":
        _, point = window.result_row(root)
        print(f"结果首行位置 {point}。执行时先选中该行，再发送 Ctrl+A。")
        if args.apply:
            window.select_results(root)
        return
    point = window.locate(root, "save-confirm" if action == "save-point" else action)[1]
    print(f"{action} 匹配日志布局，点击位置 {point}。", flush=True)
    if action == "stage-go":
        move_stage(window, root, args)
    elif action == "save-point":
        save_spectra(window, root, args)
    elif args.apply:
        window.click(root, action)
        expected_class = {"stage-open": STAGE, "settings": "TSpectrumCancelModeForm.UnicodeClass",
                          "export-arrow": EXPORT, "export-save": SAVE}.get(action)
        if expected_class and wait_stable(
                lambda: window.popup(expected_class, SAVE_TITLES if action == "export-save" else ()),
                5, 0) is None:
            raise WorkflowError("点击后未观察到预期窗口，请在 Bruker 核对")
        if action == "acquire" and wait_stable(window.running, 8, 0) is None:
            raise WorkflowError("点击后未观察到循环窗口，请在 Bruker 核对，命令不会重发")
        print("本动作已执行一次。")
