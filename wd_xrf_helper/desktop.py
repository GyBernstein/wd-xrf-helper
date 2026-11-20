"""Windows operator console. Native movement and acquisition are operator actions."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from .core import Workflow, WorkflowError, load_batch
from .simulation import simulate_point


class Desktop:
    def __init__(self, root, database):
        self.root = root
        self.database = database
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.pending = False
        self.runs = []
        self.selected = tk.StringVar()
        self.operator = tk.StringVar()
        self.current = None

        root.title("Bruker M4 TORNADO 逐点采集助手")
        root.geometry("890x610")
        header = ttk.Frame(root, padding=12)
        header.pack(fill="x")
        ttk.Button(header, text="导入实机批次", command=lambda: self.create(False)).pack(side="left")
        ttk.Button(header, text="导入模拟批次", command=lambda: self.create(True)).pack(side="left", padx=6)
        self.selector = ttk.Combobox(header, textvariable=self.selected, state="readonly", width=37)
        self.selector.pack(side="left", padx=6)
        self.selector.bind("<<ComboboxSelected>>", lambda _: self.refresh())
        ttk.Label(header, text="操作员").pack(side="left", padx=(10, 2))
        ttk.Entry(header, textvariable=self.operator, width=16).pack(side="left")
        self.info = tk.Text(root, wrap="word", height=15, state="disabled")
        self.info.pack(fill="both", expand=True, padx=12, pady=6)
        self.actions = ttk.Frame(root, padding=12)
        self.actions.pack(fill="x")
        self.actions.columnconfigure((0, 1, 2), weight=1)
        self.status = tk.StringVar()
        ttk.Label(root, textvariable=self.status, padding=12).pack(fill="x")
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.submit(lambda workflow: workflow.recover())

    def submit(self, action):
        if self.pending:
            return
        self.pending = True
        run = self.selected.get()
        self.selector.config(state="disabled")
        for widget in self.actions.winfo_children():
            widget.config(state="disabled")
        self.status.set("正在处理…")

        def work():
            workflow = Workflow(self.database)
            try:
                result = action(workflow)
                runs = workflow.runs()
                selected = result if isinstance(result, str) else run
                if not selected and runs:
                    selected = runs[0]["run_id"]
                return runs, selected, workflow.current(selected) if selected else None
            finally:
                workflow.close()

        future = self.pool.submit(work)

        def finish():
            if not future.done():
                self.root.after(80, finish)
                return
            self.pending = False
            self.selector.config(state="readonly")
            try:
                self.runs, selected, self.current = future.result()
                self.selector.config(values=[item["run_id"] for item in self.runs])
                self.selected.set(selected)
                self.status.set("")
            except Exception as exc:
                self.status.set(str(exc))
                messagebox.showerror("请核对", str(exc), parent=self.root)
            self.render()

        self.root.after(80, finish)

    def refresh(self):
        self.submit(lambda _: None)

    def create(self, simulated):
        if self.pending:
            return
        path = filedialog.askopenfilename(title="选择批次 JSON", filetypes=[("JSON", "*.json")])
        if not path:
            return
        try:
            spec = load_batch(path, simulated)
        except (OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
            messagebox.showerror("批次校验失败", str(exc))
            return
        lines = [f"{p['point_id']}  X={p['x_mm']}  Y={p['y_mm']}" for p in spec["points"]]
        preview = "\n".join(lines[:12])
        if not messagebox.askyesno("确认批次", f"{len(lines)} 个点，每点 {spec['count']} 次。\n{preview}\n"
                                   f"方法：{spec['method']}\n项目：{spec['project']}"):
            return

        def create_run(workflow):
            workflow.create(spec)
            return spec["run_id"]

        self.submit(create_run)

    def operator_action(self, action, prompt=None):
        operator = self.operator.get().strip()
        if not operator:
            messagebox.showwarning("操作员", "请填写操作员姓名或工号")
            return
        if prompt and not messagebox.askyesno("现场确认", prompt):
            return
        run = self.selected.get()
        self.submit(lambda workflow: action(workflow, run, operator))

    def coordinates(self):
        raw = simpledialog.askstring("实际坐标", "从 Bruker 实际位置读回 X Y Z，单位 mm，空格分隔",
                                     parent=self.root)
        if raw is None:
            return None
        coordinates = raw.split()
        if len(coordinates) != 3:
            messagebox.showwarning("坐标", "请输入三个数字")
            return None
        return coordinates

    def request_start(self):
        coordinates = self.coordinates()
        if coordinates is None:
            return
        previous = self.spectrum_names("采集前光谱基线",
                                       "粘贴本点前缀的已有光谱名称，每行一个。确认无同前缀光谱时可留空。")
        if previous is not None:
            self.operator_action(lambda w, r, o: w.request_acquisition(r, o, coordinates, previous),
                                 "已复核项目、循环参数和空闲状态？登记后请在 Bruker 点击一次 Acquire。")

    def spectrum_names(self, title, instructions):
        dialog = tk.Toplevel(self.root)
        dialog.title(title)
        dialog.transient(self.root)
        ttk.Label(dialog, text=instructions, padding=9).pack(fill="x")
        body = tk.Text(dialog, width=72, height=18)
        body.pack(fill="both", expand=True, padx=9)
        result = []

        def accept():
            result.append(body.get("1.0", "end").splitlines())
            dialog.destroy()

        ttk.Button(dialog, text="确认清单", command=accept).pack(pady=9)
        dialog.grab_set()
        body.focus_set()
        self.root.wait_window(dialog)
        return result[0] if result else None

    def finish_acquisition(self, from_disk=False):
        names = self.spectrum_names("整组采集完成",
                                   "确认 Bruker 整组正常结束后，粘贴本次尝试的全部独立谱名，每行一个。")
        if names is not None:
            self.operator_action(lambda w, r, o: w.confirm_spectra(r, o, names, from_disk))

    def confirm_position(self):
        coordinates = self.coordinates()
        if coordinates is not None:
            self.operator_action(lambda w, r, o: w.confirm_position(r, o, coordinates),
                                 "确认载台已停止且实际读回值来自当前点？")

    def finish_save(self):
        paths = ()
        if self.current["spec"]["mode"] == "project_and_export":
            paths = filedialog.askopenfilenames(title="选择本次尝试的实际导出文件",
                                                initialdir=self.current["detail"]["export_dir"])
            if not paths:
                return
        self.operator_action(lambda w, r, o: w.commit(r, o, paths),
                             "确认指定产物可重新打开，且其中包含本次核验通过的独立光谱？")

    def copy(self, value):
        self.root.clipboard_clear()
        self.root.clipboard_append(value)

    def render(self):
        for widget in self.actions.winfo_children():
            widget.destroy()
        current = self.current
        self.info.config(state="normal")
        self.info.delete("1.0", "end")
        buttons = []

        def button(label, action):
            buttons.append((label, action))

        if current is None:
            self.info.insert("end", "选择批次 JSON 导入。先运行示例模拟批次熟悉操作。")
        else:
            spec, point, state, detail = (current[k] for k in ("spec", "point", "state", "detail"))
            review = detail.get("review_from") if state == "REVIEW_REQUIRED" else None
            mode = "模拟" if spec["simulated"] else "实机 / 人工确认"
            remaining = spec["points"][current["ordinal"] + 1:current["ordinal"] + 2]
            next_point = remaining[0]["point_id"] if remaining else "末点"
            display = {
                "QUEUED": "待设定", "CONFIGURED": "已设定", "MOVE_REQUESTED": "待确认到位",
                "POSITIONED": "已到位", "START_REQUESTED": "待确认已启动", "ACQUIRING": "采集中",
                "ACQUIRED": "已采集待保存", "SAVING": "保存与核验中", "COMMITTED": "批次完成",
                "REVIEW_REQUIRED": "暂停，待核对",
            }
            self.info.insert("end", f"{mode}    {display[state]}\n"
                             f"当前点 {point['point_id']} ({current['ordinal'] + 1}/{len(spec['points'])})"
                             f"    下一点 {next_point}\n"
                             f"目标 X={point['x_mm']}  Y={point['y_mm']}  固定 Z={spec['stage']['z']} mm\n"
                             f"方法 {spec['method']}    次数 {spec['count']}    已核验 {len(detail.get('spectra', []))}\n"
                             f"光谱名称 {current['prefix']}\n项目文件 {spec['project']}\n")
            if review:
                self.info.insert("end", f"待核对阶段 {display.get(review, review)}\n{detail.get('reason', '')}\n")
            if detail.get("export_dir") and spec["mode"] == "project_and_export":
                self.info.insert("end", f"逐点导出 {detail['export_dir']}\n")
            button("复制光谱名称", lambda: self.copy(current["prefix"]))
            button("复制项目路径", lambda: self.copy(spec["project"]))
            button("导出执行清单", self.export_manifest)

            if spec["simulated"] and state == "QUEUED":
                button("模拟当前点", lambda: self.simulate(current["run_id"]))
            elif not spec["simulated"]:
                if state == "QUEUED":
                    button("确认已设置参数", lambda: self.operator_action(Workflow.configure,
                           "已确认项目和测量方法、谱名、重复次数、SaveTo project 及自动编号？"))
                if state == "CONFIGURED":
                    button("登记定位动作", lambda: self.operator_action(Workflow.request_move,
                           "已确认样品、夹具、路径及固定 Z？登记后请在 Bruker 定位。"))
                if state == "MOVE_REQUESTED" or review == "MOVE_REQUESTED":
                    button("确认载台到位", self.confirm_position)
                if state == "POSITIONED":
                    button("登记启动采集", self.request_start)
                if state == "START_REQUESTED" or review in {"START_REQUESTED", "ACQUIRING"}:
                    button("确认正在采集", lambda: self.operator_action(Workflow.observe_running,
                           "已在 Bruker 看到本次整组采集正在运行？"))
                if state == "ACQUIRING" or review in {"START_REQUESTED", "ACQUIRING"}:
                    button("核对完成光谱", self.finish_acquisition)
                if state == "ACQUIRING":
                    button("整组已结束，留待落盘核对",
                           lambda: self.operator_action(Workflow.defer_spectrum_verification,
                               "已确认整组正常结束？保存后仍须核对全部独立光谱。"))
                if state == "ACQUIRED" or review == "ACQUIRED":
                    button("登记保存动作", lambda: self.operator_action(Workflow.request_save,
                           "登记后请在 Bruker 保存指定项目，按需完成逐点导出。"))
                if state == "SAVING" or review == "SAVING":
                    button("核对项目已写盘", lambda: self.operator_action(Workflow.verify_project,
                           "已确认正确项目保存成功，且可在磁盘产物中核对本次光谱？"))
                    if detail.get("spectra_pending"):
                        button("从已保存产物核对光谱", lambda: self.finish_acquisition(from_disk=True))
                    if detail.get("project_evidence") and not detail.get("spectra_pending"):
                        button("提交本点", self.finish_save)
            if state == "REVIEW_REQUIRED":
                if review in {"QUEUED", "CONFIGURED", "POSITIONED"}:
                    button("恢复至设置阶段", lambda: self.operator_action(Workflow.resume_prepare))
                button("保留历史并重做", lambda: self.operator_action(Workflow.remeasure,
                       "已核对 Bruker 处于空闲？重做将使用新的光谱前缀和尝试号。"))
            elif state != "COMMITTED":
                button("暂停队列", lambda: self.pause(current["run_id"]))

        self.info.config(state="disabled")
        for i, (label, command) in enumerate(buttons):
            ttk.Button(self.actions, text=label, command=command).grid(
                row=i // 3, column=i % 3, padx=4, pady=4, sticky="ew")

    def simulate(self, run):
        self.submit(lambda workflow: simulate_point(workflow, run))

    def pause(self, run):
        self.submit(lambda workflow: workflow.pause(run, "操作员暂停"))

    def export_manifest(self):
        target = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV", "*.csv")])
        if target:
            run = self.selected.get()
            self.submit(lambda w: w.manifest(run, Path(target)))

    def close(self):
        if self.pending:
            self.status.set("请等待当前记录写入")
            return
        self.pool.shutdown()
        self.root.destroy()


def run_desktop(database):
    root = tk.Tk()
    Desktop(root, database)
    root.mainloop()
