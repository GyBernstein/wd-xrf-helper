"""Fill only the editable fields of an already open Point Mode settings popup."""

import re
import subprocess
import sys
import time

from .core import WorkflowError


SETTINGS_CLASS = "TSpectrumCancelModeForm.UnicodeClass"
MAIN_CLASS = "TMainClientForm.UnicodeClass"
NAME_CLASS = "TFlatEdit.UnicodeClass"
INTEGER_CLASS = "TFlatSpinEditInteger.UnicodeClass"
FIRST_CYCLE_NUMBER = 1


def preset(pid, name, count, apply):
    if pid <= 0 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name) or not 1 <= count <= 100:
        raise WorkflowError("请输入正确的 PID、谱名前缀（64 字符以内）和 1–100 次采集")
    if sys.platform != "win32":
        raise WorkflowError("采集设置探测需要 Windows")
    command = [sys.executable, "-u", "-m", "wd_xrf_helper.preset",
               str(pid), name, str(count), str(int(apply))]
    try:
        return subprocess.run(command, timeout=15, check=False).returncode
    except subprocess.TimeoutExpired:
        print("设置操作超时。请核对窗口中三个字段；未触发采集。", file=sys.stderr)
        return 124
    except KeyboardInterrupt:
        print("操作已取消，请核对现有设置。", file=sys.stderr)
        return 130


def unique(items, label):
    if len(items) != 1:
        raise WorkflowError(f"无法唯一定位 {label}（{len(items)} 个候选）")
    return items[0]


def descendants(window, class_name):
    return list({control.handle: control for control in window.descendants(class_name=class_name)
                 if control.is_visible()}.values())


def locate_fields(dialog):
    name_frame = unique(descendants(dialog, "TObjectNameFrame"), "Spectrum 区")
    name = unique(descendants(name_frame, NAME_CLASS), "Spectrum Name")
    number = unique(descendants(name_frame, INTEGER_CLASS), "Number")
    # This release displays Count directly above Pause in a shared panel.
    pairs = []
    for panel in descendants(dialog, "TPanel"):
        found = {control.handle: control for control in panel.children(class_name=INTEGER_CLASS)
                 if control.is_visible() and control.parent().handle == panel.handle}
        if len(found) != 2:
            continue
        upper, lower = sorted(found.values(), key=lambda item: item.rectangle().top)
        top, bottom = upper.rectangle(), lower.rectangle()
        if top.bottom <= bottom.top and abs(top.left - bottom.left) <= 4:
            pairs.append((upper, lower))
    count, pause = unique(pairs, "Count / Pause 区")
    return {"Name": name, "Count": count, "Number": number, "Pause": pause}


def point_settings(name, count):
    return {"Name": name, "Count": str(count), "Number": str(FIRST_CYCLE_NUMBER)}


def setting_matches(label, actual, expected):
    return actual.casefold() == expected.casefold() if label == "Name" else actual == expected


def verify_fields(fields, name, count):
    for label, expected in point_settings(name, count).items():
        control = fields[label]
        actual = control.window_text()
        if not control.is_visible() or not control.is_enabled() or not setting_matches(label, actual, expected):
            raise WorkflowError(f"采集设置 {label} 未通过校验：预期 {expected!r}，读回 {actual!r}。"
                                "请核对循环采集和自动编号")


def fill_fields(fields, name, count, apply, dialog_handle, foreground, *,
                report_manual_confirmation=True, type_value=None):
    planned = point_settings(name, count)
    for label, control in fields.items():
        if label in planned and not control.is_enabled():
            raise WorkflowError(f"{label} 不可用，请核对循环采集开关和自动编号")
        print(f"{label}: {control.window_text()!r}"
              + (f" -> {planned[label]!r}" if label in planned else "（保留）"))
    if not apply:
        print("预览完成。确认三个字段与界面一致后，可加 --apply 预填。")
        return
    for label, value in planned.items():
        control = fields[label]
        if foreground() != dialog_handle or not control.is_visible() or not control.is_enabled():
            raise WorkflowError("采集设置窗口已离开前台或控件不可用，请人工核对当前值")
        if label == "Number" or not setting_matches(label, control.window_text(), value):
            if type_value is None:
                control.set_edit_text(value)
            else:
                type_value(control, value)
    verify_fields(fields, name, count)
    if report_manual_confirmation:
        print("三个输入框读回一致。请在 Bruker 核对开关和数值，再手动点击 OK。")
    else:
        print("三个采集设置输入框读回一致。")


def worker(pid, name, count, apply):
    from pywinauto.application import Application
    from pywinauto.controls.win32_controls import EditWrapper
    from win32gui import GetForegroundWindow

    if apply:
        print("请在 4 秒内切回 Bruker 的采集设置弹窗。", file=sys.stderr)
        time.sleep(4)
    app = Application(backend="win32").connect(process=pid)
    unique([window for window in app.windows(class_name=MAIN_CLASS, visible_only=True)
            if window.window_text().strip().casefold() == "point mode"], "POINT MODE")
    dialog = unique(app.windows(class_name=SETTINGS_CLASS, visible_only=True), "可见的采集设置窗口")
    fields = locate_fields(dialog)
    fields = {label: EditWrapper(control.handle) for label, control in fields.items()}
    fill_fields(fields, name, count, apply, dialog.handle, GetForegroundWindow)


if __name__ == "__main__":
    _, pid, name, count, apply = sys.argv
    try:
        worker(int(pid), name, int(count), apply == "1")
    except Exception as exc:
        print(f"采集设置未完成：{exc}。若使用了 --apply，请在 Bruker 核对字段。", file=sys.stderr)
        raise SystemExit(1)
