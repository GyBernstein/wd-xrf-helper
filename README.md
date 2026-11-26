# WD XRF Helper

Bruker M4 TORNADO Point Mode 的 Windows 值守辅助工具。默认每点 100 次，由 Bruker 的 Cyclic acquisition 执行。工具管理每个点的设置确认、定位、光谱命名、保存核验及恢复。同一批次的末点也必须核验并提交。

当前版本支持离线模拟、Windows 只读控件探测、采集参数预填和现场人工确认流程。实际移动、Acquire、原生保存和导出由操作员在 Bruker 界面执行。自动操作需要现场取得控件与状态证据后接入。

## 运行

需要 Python 3.11 或以上。Windows 桌面运行需要 Python 安装中包含 Tcl/Tk。可从仓库根目录直接运行。

```powershell
python -m wd_xrf_helper
python -m wd_xrf_helper simulate examples/batch.json
python -m unittest discover -s tests -v
```

Windows 只读探测需要可选依赖。在任务管理器查 Bruker PID，并以工作站现行账号运行。分别在空闲、配置、移动、采集、保存对话框阶段观察两个后端。

```powershell
python -m pip install ".[windows]"
python -m wd_xrf_helper inspect --pid 1234 --backend win32
python -m wd_xrf_helper inspect --pid 1234 --backend uia
```

探测默认最多扫描 3 层子控件、输出 120 项（含顶层窗口），15 秒内结束。输出相同控件的句柄或 UIA Runtime ID 时去重。先只列顶层窗口，再按实际标题查看所需窗口。把下面的 `1234` 和 `窗口标题` 替换成实机值。

```powershell
python -m wd_xrf_helper inspect --pid 1234 --backend win32 --depth 0
python -m wd_xrf_helper inspect --pid 1234 --backend win32 --window-title "窗口标题" --depth 4 --max-controls 100 > probe-win32.txt
```

若某个后端卡在系统读取，达到超时会结束只读子进程并返回退出码 124，已输出的内容保留。也可用 Ctrl+C 取消。

## 现场采集设置与定向探测

先在 POINT MODE 手动打开 Acquire 旁的小三角。按测试机实际 PID 和谱名预览：

```powershell
python -m wd_xrf_helper preset --pid 1234 --spectrum-name 7973-1 --count 3
```

预览会列出 Name、Count、Number、Pause。确认与界面字段对应后，再加 `--apply`。执行后请在 4 秒内切回采集设置弹窗。命令只预填 `Name=7973-1`、`Count=3` 和 `Number=1`，随后读回三个值。检查循环开关、自动编号、测量条件及其他原设置，再手动按 OK。下一测点可用 `7973-2`，Number 仍从 1 开始。预填功能需在现场验证。

若要核对无法按标题过滤的弹窗，使用类名。对于 Win32 树中没有名字的按钮，运行下方第二条命令后把鼠标移到目标并保持。程序读取窗口、父级及坐标偏移，方便与同状态截图对照。

```powershell
python -m wd_xrf_helper inspect --pid 1234 --backend win32 --window-class TSpectrumCancelModeForm.UnicodeClass --details --depth 8
python -m wd_xrf_helper inspect --pid 1234 --backend win32 --at-cursor
```

`--details` 增加可见性、启用状态和矩形。运行中与结束后各抓一次 `TCyclicMeasurementForm.UnicodeClass` 能比对进度窗状态。采集按钮、导出菜单及 Stage 移动仍由操作员操作。

## 使用流程

1. 先用示例导入模拟批次。使用“模拟当前点”逐点检查名称、阶段和产物，或用命令行模拟完成整个批次。
2. 实机前新建自己的批次 JSON 与 UTF-8 点位 CSV。批次 JSON 的文件路径可用相对路径，基准是 JSON 所在目录。填写经过现场确认的坐标范围、精度、公差、固定 Z 和 Bruker 项目实际扩展名。示例中的范围和测量条件只适用于模拟。生产建议省略 `cycle_count`，默认 100。需逐点导出时选 `project_and_export`，否则选 `project`。
3. 导入实机批次并填写操作员。先核对工具显示的项目路径和测量条件，再在 Bruker 录入谱名、次数，勾选 Cyclic acquisition、SaveTo project 和自动编号。首个点用实际的 Save As 将原生项目保存到工具提供的路径。
4. 在工具登记定位动作，再由操作员确认装夹、路径和 Z，在 Bruker 定位。停止后录入三轴实际位置。以相同方式登记采集、触发一次 Acquire、观察整组运行。采集前若已有同前缀条目，把谱名加入基线。
5. 整组结束后输入本次独立谱名，每行一个。程序验证次数、独立名称、归属、连续编号及历史基线。当前识别格式为批次前缀后紧跟序号，或以一个空格、下划线、连字符分隔。首轮短测请确认本机命名格式。若需要先保存才能读取谱名，可选择“整组已结束，留待落盘核对”。
6. 登记保存后用 Bruker 写盘。确认项目可重开且含本次数据，再在工具核验项目。若须逐点导出，使用界面显示的尝试目录并选取导出文件，人工确认其可打开且内容对应本次尝试，然后提交。项目文件路径固定，次点起保存同一项目文件。
7. 结果不明时暂停，从原生界面与文件核对。恢复后可确认到位、接续观察或重试核验保存。确需重测时创建新尝试。工具保留已验收点和历史记录。

桌面程序按当前账号单实例运行。数据库在 `%LOCALAPPDATA%\WD-XRF-Helper\workflow.sqlite3`，可用全局参数 `--database` 指定。实机和模拟产物使用独立目录。点位快照与事件保存在 SQLite 中，执行清单可随时导出至新 CSV。项目及原始光谱继续由 Bruker 管理。

## 连机验收

先用两个已确认点位各做 3 次，再用一个点做 100 次。核对整组完成信号、实际坐标与自动编号，并重开文件核对独立光谱。用模拟流程验证缺谱、重复名称、项目未更新、重启和保存恢复。暂停按钮只管辅助工具的任务队列，设备停机沿用现场规程。
