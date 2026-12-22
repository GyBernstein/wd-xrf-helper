"""Supervised, one-shot Point Mode actions using the measured Win32 layout."""

import ctypes
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path, PureWindowsPath
import re
import threading
import time

from .core import WorkflowError, decimal, identifier
from .exports import find_point_directory, move_saved_group, verify_saved_spectra
from .preset import NAME_CLASS, SETTINGS_CLASS, setting_matches, unique
from .stage_digits import read_stage_digits
from .stage_status import parse_stage_position, read_stage_strip
from .watch_point import PointModeWindow, SpectrumFiles, spectrum_filenames, validate_point_options, wait_stable


STAGE = "TStageControlSettingsForm.UnicodeClass"
SAVE = "TRTOpenSaveDialog.UnicodeClass"
SAVE_TITLES = ("SAVE", "SAVE SPECTRUM")
EXPORT = "TSpectrumExportImportMenuForm.UnicodeClass"
SPECTRUM_CHART = "TRTSpcChart.UnicodeClass"
RESULT_GRID = ("TRTMultiGrid.UnicodeClass", "TScrollGridFrame", "TPanel",
               "TPanel", "TPanel", "TSpectrumMeasureFrame")
DESKTOP_LABELS = {"desktop", "桌面"}
COMPUTER_LABELS = {"this pc", "computer", "my computer", "此电脑", "计算机"}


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
}

POPUP_PANELS = {
    "settings-ok": ("TPanel", "TPanel", SETTINGS_CLASS),
    "export-save": ("TPanel", EXPORT),
    "save-confirm": ("TPanel", "TPanel", "TPanel", "TPanel", SAVE),
}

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
    if action == "save-confirm":
        if (250 <= width <= 300 and 145 <= height <= 180 and
                2 <= p_right - right <= 18 and 2 <= p_bottom - bottom <= 18):
            return right - 85, bottom - 110
        return None
    if not (width > 0 and height > 0 and p_top <= top
            and 0 <= left - p_left <= 8 and 0 <= p_right - right <= 8
            and 0 <= p_bottom - bottom <= 8):
        return None
    if action == "settings-ok":
        # M4 can widen the form on every reopen. The edge checks above
        # identify a full-width footer regardless of how wide it has grown.
        if width >= 320 and 0.027 <= height / (p_bottom - p_top) <= 0.045:
            # The fallback follows the left-aligned Spectrum controls.
            return left + 154, top + height // 2
    elif action == "export-save" and 0 <= top - p_top <= 8 and 540 <= height <= 600 and 165 <= width <= 240:
        # Spectrum → Save is the first Save entry. The other Save entries sit lower.
        return left + round(width * 0.22), top + round(height * 0.18)
    return None


def ok_caption_center(rect, pixel):
    """Find the short dark caption on the otherwise empty Measurement time footer."""
    left, top, right, bottom = rect
    mid = (top + bottom) // 2
    xs = []
    for y in range(mid - 7, mid + 8):
        for x in range(left + 8, right - 8):
            value = pixel(x, y)
            if value == 0xFFFFFFFF:
                return None
            if is_dark(value):
                xs.append(x)
    if len(xs) < 10 or not 8 <= max(xs) - min(xs) <= 32:
        return None
    x = (min(xs) + max(xs)) // 2
    if left + 90 <= x <= right - 45:
        return x, mid
    return None


@contextmanager
def screen_pixels(window, rect):
    # A single BitBlt avoids a desktop readback for every sample in the polling loop.
    import win32con
    import win32ui

    left, top, right, bottom = rect
    width, height = right - left, bottom - top
    screen = window.gui.GetDC(0)
    try:
        source = win32ui.CreateDCFromHandle(screen)
        drawing = source.CreateCompatibleDC()
        image = win32ui.CreateBitmap()
        try:
            image.CreateCompatibleBitmap(source, width, height)
            drawing.SelectObject(image)
            drawing.BitBlt((0, 0), (width, height), source, (left, top), win32con.SRCCOPY)
            dc = drawing.GetSafeHdc()
            yield lambda x, y: window.get_pixel(dc, x - left, y - top)
        finally:
            drawing.DeleteDC()
            if image.GetHandle():
                window.gui.DeleteObject(image.GetHandle())
    finally:
        window.gui.ReleaseDC(0, screen)


def save_folder_item(tree, directory):
    drive, *parts = PureWindowsPath(directory).parts
    if not re.fullmatch(r"[A-Za-z]:\\", drive):
        raise WorkflowError("保存窗口仅支持按本地盘符选择目录")
    drive = drive[:2].casefold()
    roots = tree.roots()
    desktop_items = []
    for node in roots:
        if node.text().strip().casefold() in DESKTOP_LABELS:
            node.expand()
            desktop_items.extend(node.children())
    top = {node.elem: node for node in roots + desktop_items}
    computers = [node for node in top.values() if node.text().strip().casefold() in COMPUTER_LABELS]
    if computers:
        computer = unique(computers, "保存窗口的此电脑节点")
        computer.expand()
        drives = computer.children()
    else:
        drives = top.values()
    disk = re.compile(rf"(?:^|\(){re.escape(drive)}(?:\)$|$)", re.I)
    item = unique([node for node in drives if disk.search(node.text().strip())], f"保存窗口的 {drive.upper()} 盘")
    for part in parts:
        item.expand()
        item = unique([node for node in item.children() if node.text().strip().casefold() == part.casefold()],
                      f"保存窗口目录 {part!r}")
    return item


def focus_control(handle, thread_id):
    """Set focus on a child of the foreground GUI thread, then release its input queue."""
    user = ctypes.WinDLL("user32", use_last_error=True)
    attach = user.AttachThreadInput
    attach.argtypes = (ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int)
    set_focus = user.SetFocus
    set_focus.argtypes = (ctypes.c_void_p,)
    set_focus.restype = ctypes.c_void_p
    caller = threading.get_native_id()
    if caller != thread_id and not attach(caller, thread_id, True):
        raise WorkflowError(f"无法连接 Bruker 输入线程，Win32 错误 {ctypes.get_last_error()}")
    try:
        # The previous focus can be NULL even on success. Verify via GetGUIThreadInfo afterwards.
        set_focus(handle)
    finally:
        if caller != thread_id and not attach(caller, thread_id, False):
            raise WorkflowError(f"无法释放 Bruker 输入线程，Win32 错误 {ctypes.get_last_error()}")


class OperatorWindow(PointModeWindow):
    def __init__(self, pid):
        # Initialize DPI handling the same way as the original Win32 probe.
        from pywinauto import keyboard, mouse, win32defines, win32functions, win32structures
        from pywinauto.controls.common_controls import TreeViewWrapper
        from pywinauto.controls.hwndwrapper import HwndWrapper
        from pywinauto.controls.win32_controls import EditWrapper

        self.keyboard = keyboard
        self.mouse = mouse
        self.win32defines = win32defines
        self.win32functions = win32functions
        self.win32structures = win32structures
        self.get_pixel = ctypes.WinDLL("gdi32").GetPixel
        self.get_pixel.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        self.get_pixel.restype = ctypes.c_uint
        self.edit = EditWrapper
        self.wrap = HwndWrapper
        self.tree = TreeViewWrapper
        super().__init__(pid)

    def popup(self, class_name, titles=()):
        found = []

        def collect(handle, _):
            if (self.gui.IsWindowVisible(handle)
                    and (class_name is None or self.gui.GetClassName(handle) == class_name)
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
                    parent = self.gui.GetWindowRect(root if action == "save-confirm" else self.gui.GetParent(handle))
                    point = popup_panel_point(action, rect, parent)
                if point is not None:
                    candidates.append((handle, point))
        if not candidates and not anchor:
            # A transient popup may be drawable before the control enumeration catches up.
            left, top, right, bottom = self.gui.GetWindowRect(root)
            if action == "settings-ok":
                # Probe the original OK column even when the far right is off screen.
                guess = (left + 159, bottom - round((bottom - top) * 0.026))
            elif action == "export-save":
                guess = (left + round((right - left) * 0.22), top + round((bottom - top) * 0.18))
            else:
                guess = (right - 93, bottom - 118)
            handle = self.gui.WindowFromPoint(guess)
            if self.match_lineage(handle, lineage):
                parent = self.gui.GetParent(handle)
                ancestor = handle
                for _ in lineage[1:]:
                    ancestor = self.gui.GetParent(ancestor)
                if ancestor == root:
                    rect = self.gui.GetWindowRect(handle)
                    point = popup_panel_point(action, rect, self.gui.GetWindowRect(
                        root if action == "save-confirm" else parent))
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
        main_owner = (root == self.main and foreground and foreground == self.gui.GetParent(root)
                      and self.gui.GetClassName(foreground) == "TModeSelectForm.UnicodeClass")
        enabled = self.gui.IsWindowEnabled(root)
        if (foreground != root and not (owned_menu or main_owner)) or not enabled:
            kind = self.gui.GetClassName(foreground) if foreground else "无"
            raise WorkflowError(f"目标 Bruker 窗口不在前台或当前禁用（前台={kind}，目标启用={bool(enabled)}）")

    def restore_main_focus(self):
        try:
            self.check_foreground(self.main)
            return
        except WorkflowError:
            if self.running() or not self.gui.IsWindowEnabled(self.main) or not self.gui.IsWindowVisible(self.main):
                raise
        try:
            self.gui.SetForegroundWindow(self.main)
        except self.win_error:
            pass

        def ready():
            try:
                self.check_foreground(self.main)
                return True
            except WorkflowError:
                return False

        if wait_stable(ready, 3, 0.3) is None:
            self.check_foreground(self.main)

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
        point = (left + min(10, (right - left) // 2), (top + bottom) // 2)
        is_name = self.gui.GetClassName(control.handle) == NAME_CLASS
        label = "Name" if is_name else ""

        def focused():
            self.check_foreground(root)
            return self.has_focus(control.handle)

        for select, packet in (("^a", True), ("{HOME}+{END}", False)):
            self.click_at(root, control.handle, point)
            if wait_stable(focused, 1, 0.1) is None:
                continue
            # Let the Delphi edit receive normal keyboard and focus events.
            self.keyboard.send_keys(select)
            if not focused():
                raise WorkflowError("采集设置输入框失去焦点，未写入")
            self.keyboard.send_keys(value, vk_packet=packet)
            if wait_stable(lambda: focused() and setting_matches(label, control.window_text(), value), 1.5, 0.1):
                if not focused():
                    raise WorkflowError("采集设置输入框失去焦点，未发送 Tab")
                self.keyboard.send_keys("{TAB}")
                return
        if not focused():
            raise WorkflowError("采集设置输入框未取得焦点")
        raise WorkflowError(f"采集设置键入后未读到 {value!r}，最后读到 {control.window_text()!r}")

    def chart_focused(self, root):
        focus = self.focused_handle()
        return bool(focus and self.gui.GetClassName(focus) == SPECTRUM_CHART
                    and self.gui.IsChild(root, focus)
                    and self.process.GetWindowThreadProcessId(focus) == (self.thread_id, self.pid))

    def select_results(self, root):
        if root != self.main:
            raise WorkflowError("只能在 POINT MODE 主窗口全选光谱")
        self.restore_main_focus()
        # Selecting the already active spectrum may leave focus on the chart.
        # Try other visible rows (21 px pitch), outside the editable name and color cells.
        clicked = None
        for dx, dy in ((0, 0), (55, 21), (120, 42), (120, 0)):
            grid, (x, y) = self.result_row(root)
            rect = self.gui.GetWindowRect(grid)
            point = (x + dx, y + dy)
            if point[1] + 6 >= rect[3] or self.gui.WindowFromPoint(point) != grid:
                continue
            self.click_at(root, grid, point)
            clicked = grid
            if wait_stable(lambda: self.has_focus(grid), 1, 0.2):
                break
            focus = self.focused_handle()
            kind = self.gui.GetClassName(focus) if focus else "无"
            print(f"光谱列表 {rect} 点击 {point} 后焦点为 {kind}。", flush=True)
        if clicked is None or clicked != self.result_grid(root):
            raise WorkflowError("光谱列表被遮挡或已变化，未发送 Ctrl+A")
        grid = clicked
        if not self.has_focus(grid) and self.chart_focused(root):
            self.check_foreground(root)
            if self.running() or self.process.GetWindowThreadProcessId(grid) != (self.thread_id, self.pid):
                raise WorkflowError("采集状态或列表所属窗口已变化，未切换焦点")
            print("焦点仍在谱图，尝试将键盘焦点切回本点光谱列表。", flush=True)
            focus_control(grid, self.thread_id)
        if not wait_stable(lambda: self.has_focus(grid), 1, 0.2):
            focus = self.focused_handle()
            kind = self.gui.GetClassName(focus) if focus else "无"
            raise WorkflowError(f"光谱列表未取得焦点（当前 {kind}），未发送 Ctrl+A")
        if self.running() or self.result_grid(root) != grid:
            raise WorkflowError("采集状态或光谱列表已变化，未发送 Ctrl+A")
        self.check_foreground(root)
        if not self.has_focus(grid):
            raise WorkflowError("结果列表焦点已变化，未发送 Ctrl+A")
        self.keyboard.send_keys("^a")
        time.sleep(0.3)
        self.check_foreground(root)
        if not self.has_focus(grid) and not self.chart_focused(root):
            raise WorkflowError("全选后光谱列表焦点发生变化，请核对选中结果")
        print("已向光谱列表发送 Ctrl+A。请以保存窗口内的实际谱名和数量为准。", flush=True)

    def result_name_ink(self, grid):
        left, top, right, bottom = self.gui.GetWindowRect(grid)
        corners = ((left + 48, top + 3), (left + 170, top + 16))
        if corners[1][0] >= right or corners[1][1] >= bottom:
            return None
        if any(self.gui.WindowFromPoint(point) != grid for point in corners):
            return None
        with screen_pixels(self, (left + 48, top + 3, left + 171, top + 17)) as pixel:
            pixels = (pixel(x, y) for y in range(top + 3, top + 17) for x in range(left + 48, left + 171))
            return count_dark_pixels(pixels)

    def acquire_caption(self, toolbar):
        """Sample the text inside Acquire, excluding its hover border and dropdown."""
        if not self.gui.IsWindowVisible(toolbar) or not self.gui.IsWindowEnabled(self.main):
            return None
        rect = self.gui.GetWindowRect(toolbar)
        if not anchor_point(ANCHORS["acquire"], rect):
            return None
        left, top = rect[:2]
        box = (left + 215, top + 21, left + 287, top + 39)
        if any(self.gui.WindowFromPoint(p) != toolbar for p in
               (box[:2], (left + 250, top + 30), (box[2] - 1, box[3] - 1))):
            return None
        ink = set()
        with screen_pixels(self, box) as pixel:
            for y in range(box[1], box[3]):
                for x in range(box[0], box[2]):
                    color = pixel(x, y)
                    if color == 0xFFFFFFFF:
                        return None
                    if is_dark(color):
                        ink.add((x - left, y - top))
        return frozenset(ink)

    def result_present(self):
        grid = self.result_grid(self.main)
        if not grid:
            return False
        ink = self.result_name_ink(grid)
        if ink is None or 2 < ink < 12:
            return None
        return ink >= 12

    def clear_results(self, root):
        self.check_foreground(root)
        grid = self.result_grid(root)
        if not grid:
            return
        panel, _ = self.locate(root, "export-arrow")
        grid_rect = self.gui.GetWindowRect(grid)
        panel_rect = self.gui.GetWindowRect(panel)
        left, top, right, bottom = grid_rect
        panel_left, panel_top, panel_right, panel_bottom = panel_rect
        layout = f"列表={grid_rect}，右栏={panel_rect}，间距={panel_left - right}"
        # The scrollbar can occupy space outside both the grid and its immediate
        # parent. Identify the sibling toolbar by their shared spectrum frame.
        frame = grid
        for _ in RESULT_GRID[1:]:
            frame = self.gui.GetParent(frame)
        if not (frame and frame == self.gui.GetParent(panel)
                and min(right, panel_left) - left >= 420 and bottom - top >= 18
                and panel_top <= top and top + 15 < panel_bottom and panel_right - panel_left == 45):
            raise WorkflowError(f"红色 × 所在区域与现场布局不一致（{layout}）")
        with screen_pixels(self, panel_rect) as pixel:
            point = find_red_cross(pixel, panel_left + 22, top + 10,
                                   y_bounds=(max(panel_top + 5, top - 2),
                                             min(panel_bottom - 6, top + 24)),
                                   bottom_anchor=panel_bottom - 75)
        if not point:
            raise WorkflowError(f"未唯一识别到结果列表右侧的红色 ×（{layout}）")
        before_ink = self.result_name_ink(grid)
        after_ink = None
        print(f"清空结果：{layout}，红 × {point}，首行谱名深色像素={before_ink}。", flush=True)
        self.click_at(root, panel, point)
        # Check the icon in its normal state, after moving off the hover area.
        self.mouse.move(coords=(point[0] - 45, point[1]))

        def cleared():
            nonlocal after_ink
            if not self.gui.IsWindowEnabled(root) or self.running():
                return False
            self.check_foreground(root)
            current_grid = self.result_grid(root)
            if not current_grid:
                return True
            # Some versions keep the red X and the empty grid visible after clearing.
            after_ink = self.result_name_ink(current_grid)
            if after_ink is not None:
                return after_ink <= 2 and before_ink is not None and before_ink >= 12
            if self.gui.WindowFromPoint(point) != panel:
                return False
            x, y = point
            with screen_pixels(self, (x - 6, y - 6, x + 7, y + 7)) as pixel:
                colors = (pixel(px, py) for px in range(x - 6, x + 7) for py in range(y - 6, y + 7))
                return all(color != 0xFFFFFFFF and not is_red(color) for color in colors)

        if wait_stable(cleared, 5, 0.5) is None:
            raise WorkflowError(f"点击红色 × 后未能确认列表清空（首行深色像素 {before_ink} → {after_ink}，"
                                f"原列表顶部={top}）")
        print(f"已确认结果清空，首行深色像素 {before_ink} → {after_ink}。", flush=True)

    def select_save_folder(self, root, directory):
        self.check_foreground(root)
        handle = unique(self.children(root, "TShellTreeView"), "保存窗口目录树")
        tree = self.tree(handle)
        item = save_folder_item(tree, directory)
        messages = self.win32defines
        if tree.send_message(messages.TVM_GETNEXTITEM, messages.TVGN_CARET) == item.elem:
            return
        item.ensure_visible()
        rect = item.client_rect()
        if rect is None:
            raise WorkflowError(f"保存窗口目录不可见：{directory}")
        _, _, width, height = self.gui.GetClientRect(handle)
        left, right = max(0, rect.left), min(width, rect.right)
        top, bottom = max(0, rect.top), min(height, rect.bottom)
        if left >= right or top >= bottom:
            raise WorkflowError(f"保存窗口目录被遮挡：{directory}")
        point = self.gui.ClientToScreen(handle, ((left + right) // 2, (top + bottom) // 2))
        self.click_at(root, handle, point)
        if wait_stable(lambda: tree.send_message(messages.TVM_GETNEXTITEM, messages.TVGN_CARET) == item.elem,
                       4, 0.5) is None:
            raise WorkflowError(f"保存窗口未确认选中目录 {directory}")
        self.check_foreground(root)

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
        if action == "settings-ok":
            self.check_foreground(root)
            rect = self.gui.GetWindowRect(handle)
            with screen_pixels(self, rect) as pixel:
                caption = ok_caption_center(rect, pixel)
            first = caption or point
            print(f"采集设置 OK：底栏={rect}，宽度={rect[2] - rect[0]}，文字中心={caption}，点击={first}。", flush=True)
            self.click_at(root, handle, first)
            if wait_stable(lambda: self.popup(SETTINGS_CLASS) != root, 1, 0):
                return
            # One bounded retry, only on the exact same visible, unobscured footer.
            if self.popup(SETTINGS_CLASS) != root or self.locate(root, action)[0] != handle:
                return
            if self.gui.GetWindowRect(handle) != rect:
                return
            retry = (first[0] + 12, first[1]) if caption else (rect[0] + 172, point[1])
            print(f"采集设置弹窗仍在，底栏内重试 OK {retry}。", flush=True)
            self.click_at(root, handle, retry)
            return
        if action == "export-save":
            print(f"Spectrum → Save：菜单={self.gui.GetWindowRect(handle)}，点击={point}。", flush=True)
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

    def stage_accessible_position(self, handle):
        from pywinauto.controls.uiawrapper import UIAWrapper
        from pywinauto.uia_element_info import UIAElementInfo

        grid = UIAWrapper(UIAElementInfo(handle))
        coordinates = set()
        for row in grid.children()[:12]:
            if row.element_info.control_type in ("Edit", "Spinner"):
                continue
            text = " ".join([row.window_text(), *(cell.window_text() for cell in row.children()
                            if cell.element_info.control_type in ("Text", "DataItem", "Custom"))])
            if position := parse_stage_position(text):
                coordinates.add(position)
        return coordinates.pop() if len(coordinates) == 1 else None

    def stage_position(self):
        # Only the device status row is independent of the editable movement target.
        self.check_foreground(self.main)
        handle, _ = self.locate(self.main, "stage-open")
        try:
            if position := self.stage_accessible_position(handle):
                return position
        except Exception:
            pass
        left, top, right, bottom = self.gui.GetWindowRect(handle)
        strip = (left, top + 59, min(right, left + 720), bottom - 1)
        if any(self.gui.WindowFromPoint((left + dx, top + 71)) != handle for dx in (172, 335, 525)):
            raise WorkflowError("Stage 状态行被遮挡")
        # The status grid is owner-drawn. Match the coordinate text directly
        # before launching Windows OCR. Do not pass the planned X to the reader.
        digits = (left + 174, strip[1], left + 551, strip[3])
        with screen_pixels(self, digits) as pixel:
            position = read_stage_digits(digits, pixel)
        if position:
            return position
        return read_stage_strip(strip)


def is_dark(pixel):
    return all(((pixel >> shift) & 255) < 115 for shift in (0, 8, 16))


def count_dark_pixels(pixels):
    count = 0
    for pixel in pixels:
        if pixel == 0xFFFFFFFF:
            return None
        if is_dark(pixel):
            count += 1
    return count


def is_red(value):
    red = value & 255
    return red >= 140 and red - max((value >> 8) & 255, (value >> 16) & 255) >= 65


def find_red_cross(pixel, guess_x, guess_y, *, y_bounds=None, bottom_anchor=None):
    diagonal = ((-1, -1), (1, -1), (-1, 1), (1, 1))
    off_diagonal = ((0, -5), (0, 5), (-5, 0), (5, 0))
    hits = []
    first, last = y_bounds or (guess_y - 4, guess_y + 4)
    rows = set(range(first, last + 1))
    if bottom_anchor is not None:
        rows.update(range(bottom_anchor - 5, bottom_anchor + 6))
    for y in sorted(rows):
        for x in range(guess_x - 12, guess_x + 13):
            if (is_red(pixel(x, y))
                    and all(any(is_red(pixel(x + dx * d, y + dy * d)) for d in (3, 4, 5))
                            for dx, dy in diagonal)
                    and not any(is_red(pixel(x + dx, y + dy)) for dx, dy in off_diagonal)):
                hits.append((x, y))
    if not hits or max(x for x, _ in hits) - min(x for x, _ in hits) > 3 or (
            max(y for _, y in hits) - min(y for _, y in hits) > 3):
        return None
    return hits[len(hits) // 2]


def calculate_stage_target(current, step, minimum, maximum, max_step):
    start, advance, limit = map(decimal, (current, step, max_step))
    target = start + advance
    if limit <= 0 or not advance or abs(advance) > limit:
        raise WorkflowError("X 步长为零或超过单次上限")
    if (minimum is None) != (maximum is None):
        raise WorkflowError("如需限制 X 范围，请同时提供上下限")
    if minimum is not None:
        low, high = map(decimal, (minimum, maximum))
        if low >= high or not (low <= start <= high and low <= target <= high):
            raise WorkflowError("当前位置或目标超出现场确认的 X 范围")
    if target != target.quantize(decimal("0.001")):
        raise WorkflowError("目标 X 无法按现场控件的三位小数设置")
    return start, target


def move_stage(window, root, args, *, verified_x=None):
    start, target = calculate_stage_target(args.actual_x, args.step_x, args.x_min, args.x_max, args.max_step)
    fields = window.stage_fields(root)

    def read_fields():
        values = tuple(field.window_text().strip() for field in fields)
        return values if all(values) else None

    initial = wait_stable(read_fields, 4, 0.5) if verified_x is not None else read_fields()
    if not initial:
        raise WorkflowError("Stage 弹窗未读到稳定的 X/Y/Z，未写入或移动")
    position = tuple(map(decimal, initial))
    displayed_x = position[0]
    current_x = start if verified_x is None else verified_x
    if max(abs(displayed_x - current_x), abs(displayed_x - start)) > decimal("0.01"):
        raise WorkflowError(f"Stage 弹窗 X={displayed_x} 与上一点 X={current_x} 或计划起点 {start} "
                            "相差超过 0.01 mm，未写入或移动")
    if abs(target - displayed_x) <= abs(displayed_x - start):
        raise WorkflowError("弹窗 X 已在目标附近，无法区分当前位置与下一点，未移动")
    if ((args.x_min is not None and not decimal(args.x_min) <= displayed_x <= decimal(args.x_max))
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
    print("已点击一次 Go!。等待实际到位确认。")
    return position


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


def selected_names(text, expected):
    value = text.strip()
    if value.startswith('"'):
        if not re.fullmatch(r'(?:\s*"[^"\\/:]+"\s*)+', value):
            raise WorkflowError("保存窗口中的光谱文件名列表格式无法识别")
        names = re.findall(r'"([^"]+)"', value)
    else:
        names = [value]
    # Bruker can hide extensions even when the selected type is explicitly *.spx.
    # Normalize for comparison only. Leave the native filename field untouched.
    actual = {item.casefold() if item.casefold().endswith(".spx") else item.casefold() + ".spx"
              for item in names}
    if len(names) != len(expected) or actual != expected:
        sample = ", ".join(names[:6])[:240] or "空"
        missing = ", ".join(sorted(expected - actual)[:5])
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
    # A large multi-selection can still be populating when the dialog appears.
    last_error = None

    def read_selection():
        nonlocal last_error
        text = field.window_text().strip()
        try:
            return text, selected_names(text, expected)
        except WorkflowError as exc:
            last_error = exc
            return None

    selection = wait_stable(read_selection, 4, 0)
    if not selection:
        raise last_error or WorkflowError("保存窗口中的选中光谱尚未就绪")
    original_names, names = selection
    print(f"保存目录：{directory}；文件 {len(names)} 个，首个：{names[0]}")
    if not args.apply:
        return
    window.check_foreground(root)
    directory.mkdir(parents=True, exist_ok=True)
    files = SpectrumFiles(directory, args.spectrum_name, args.count)
    files.verify_empty()
    search_root = None
    try:
        window.select_save_folder(root, directory)
    except Exception as exc:
        if not getattr(args, "save_search_root", None):
            raise
        search_root = Path(args.save_search_root).resolve(strict=True)
        if not search_root.is_dir():
            raise WorkflowError("备用搜索路径必须是现有目录") from exc
        find_point_directory(search_root, files, require_empty=True)
        print(f"未能自动选目录（{exc}）。使用 Bruker 当前目录，保存后仅在 {search_root} 内归集本点文件。")
    # Some versions reset this field when the folder selection changes.
    window.check_foreground(root)
    if field.window_text().strip() != original_names:
        field.set_edit_text(original_names)
    # The filename field only accepts basenames. Check the selected group again after navigating.
    selected_names(field.window_text(), expected)
    files.verify_empty()
    window.click(root, "save-confirm")

    last_scan = float("-inf")
    actual_files = files

    def saved():
        nonlocal last_scan, actual_files
        if window.popup(None, ("ERROR", "错误")):
            raise WorkflowError("Bruker 保存弹出错误，请核对保存窗口")
        if (window.popup(SAVE, SAVE_TITLES)
                or not window.gui.IsWindowEnabled(window.main)):
            return None
        if search_root is not None and time.monotonic() - last_scan >= 1:
            found = find_point_directory(search_root, files)
            actual_files = SpectrumFiles(found, files.name, files.count) if found else files
            last_scan = time.monotonic()
        return actual_files.snapshot()

    if wait_stable(saved, args.save_timeout, 2 if search_root else 0.5) is None:
        raise WorkflowError("未证实保存完成。请核对 Bruker 对话框和目标目录，再决定是否重试")
    if search_root is not None and actual_files.directory != directory:
        move_saved_group(actual_files.directory, files)
        print(f"已从 {actual_files.directory} 归集到 {directory}。")
    print(f"已核对 {len(names)} 个新增、非空、稳定的 .spx 文件。")


def operate(args):
    window = OperatorWindow(args.pid)
    if window.running():
        raise WorkflowError("循环采集正在运行，请等待整组结束")
    action = args.action
    if action == "stage-read":
        print("请在 4 秒内切回 POINT MODE 主窗口，保持顶部 Stage 状态行可见。", flush=True)
        time.sleep(4)
        position = window.stage_position()
        if not position:
            raise WorkflowError("无法独立读取 Stage 状态行")
        x, y, z = position
        print(f"Stage 状态行：X={x} mm，Y={y} mm，Z={z} mm。只读完成。")
        return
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
