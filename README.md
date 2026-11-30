# WD XRF Helper

Bruker M4 TORNADO Point Mode 的 Windows 值守辅助工具。默认每点 100 次，由 Bruker 的 Cyclic acquisition 执行。工具管理每个点的设置确认、定位、光谱命名、保存核验及恢复。同一批次的末点也必须核验并提交。

当前版本支持离线模拟、Windows 只读控件探测、采集参数预填和现场人工确认流程。已开放现场单步预览和执行，覆盖 Acquire、Stage X 定位及按日期和料号保存。实机验证前使用短测，移动后由操作员核对实际到位。

## 运行

需要 Python 3.11 或以上。Windows 桌面运行需要 Tcl/Tk。从仓库根目录的 PowerShell 直接调用现场已有的 `.venv` 中的 Python。

```powershell
.\.venv\Scripts\python.exe -m wd_xrf_helper
.\.venv\Scripts\python.exe -m wd_xrf_helper simulate examples/batch.json
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Windows 只读探测需要可选依赖。在任务管理器查 Bruker PID，并以工作站现行账号运行。分别在空闲、配置、移动、采集、保存对话框阶段观察两个后端。

```powershell
.\.venv\Scripts\python.exe -m pip install ".[windows]"
.\.venv\Scripts\python.exe -m wd_xrf_helper inspect --pid 1234 --backend win32
.\.venv\Scripts\python.exe -m wd_xrf_helper inspect --pid 1234 --backend uia
```

探测默认最多扫描 3 层子控件、输出 120 项（含顶层窗口），15 秒内结束。输出相同控件的句柄或 UIA Runtime ID 时去重。先只列顶层窗口，再按实际标题查看所需窗口。把下面的 `1234` 和 `窗口标题` 替换成实机值。

```powershell
.\.venv\Scripts\python.exe -m wd_xrf_helper inspect --pid 1234 --backend win32 --depth 0
.\.venv\Scripts\python.exe -m wd_xrf_helper inspect --pid 1234 --backend win32 --window-title "窗口标题" --depth 4 --max-controls 100 > probe-win32.txt
```

若某个后端卡在系统读取，达到超时会结束只读子进程并返回退出码 124，已输出的内容保留。也可用 Ctrl+C 取消。

## 现场采集设置与定向探测

在连机工作站用两个已确认点位各测 **3 次**。在 Bruker 切到 **POINT MODE**，按下面顺序逐条执行。每步按钮仍通过 Bruker 界面手动操作。探测命令只读。先在任务管理器确认 Bruker 的 PID，重启 Bruker 后重新确认。

### 1. 在 PowerShell 准备命令

从仓库根目录执行下面整段。把 `15848` 换成实机 PID。后续命令在同一个 PowerShell 窗口执行。

```powershell
$brukerPid = 15848
$env:PYTHONUTF8 = '1'
$logDir = '.\xrf-probe'
New-Item -ItemType Directory -Path $logDir -Force | Out-Null

function Save-XrfProbe {
    param([string]$FileName, [string[]]$ProbeArgs)
    .\.venv\Scripts\python.exe -m wd_xrf_helper inspect --pid $brukerPid --backend win32 @ProbeArgs 2>&1 |
        Tee-Object -Variable probeOutput | Out-Host
    $probeOutput | Out-File (Join-Path $logDir $FileName) -Encoding utf8
}

$cursorProbe = @('--at-cursor')
$cyclicProbe = @('--window-class', 'TCyclicMeasurementForm.UnicodeClass', '--details', '--depth', '2')
```

每条 `--at-cursor` 命令只抓一个目标。运行后有 **3 秒**切回 Bruker 并把鼠标移到按钮上。鼠标停稳，等输出后再点击。每个按钮用对应的文件名。若只抓到 `TPanel`，保留输出并附上当时的界面截图，标明按钮位置。

### 2. 打开采集设置并抓取控件

先悬停在 `Acquire` 旁的小三角，抓完再手动点开。保持弹窗打开后抓控件树。若弹窗会在切回 PowerShell 时关闭，可以先运行命令，再立即切回 Bruker 打开。

```powershell
Save-XrfProbe '01-acquire-dropdown.txt' $cursorProbe
Save-XrfProbe '02-acquire-settings.txt' @('--window-class', 'TSpectrumCancelModeForm.UnicodeClass', '--details', '--depth', '8')
```

如果要验证预填，用下面第一条命令预览 `Name`、`Count`、`Number`、`Pause`。确认与界面对应后再执行第二条，并在 **4 秒内**切回设置弹窗。该命令只预填 `Name=7973-1`、`Count=3`、`Number=1`。本次也可以手动填写。

```powershell
.\.venv\Scripts\python.exe -m wd_xrf_helper preset --pid $brukerPid --spectrum-name 7973-1 --count 3
.\.venv\Scripts\python.exe -m wd_xrf_helper preset --pid $brukerPid --spectrum-name 7973-1 --count 3 --apply
Save-XrfProbe '03-settings-ok.txt' $cursorProbe
```

最后一条悬停在弹窗的 `OK` 上。抓完后核对循环开关、自动编号及测量方法，手动点 `OK`。

### 3. 抓取 Acquire 和整组采集状态

第一条悬停在 `Acquire` 主按钮上。抓完后手动按一次 `Acquire`。第二条在三次循环仍在运行时执行，第三条等全部三次结束、打开保存菜单前再执行。

```powershell
Save-XrfProbe '04-acquire-button.txt' $cursorProbe
Save-XrfProbe '05-cyclic-running.txt' $cyclicProbe
Save-XrfProbe '06-cyclic-finished.txt' $cyclicProbe
```

后两条使用同一组参数，只换日志名，便于对比 `visible`、`enabled` 和窗口是否仍存在。结束后如果显示「没有找到匹配窗口」，也保留输出。若短测结束太快，优先记录采集中和整组结束后的截图。

### 4. 抓取全选和保存

按表中的顺序操作。每条命令输出后，再手动点击刚抓取的目标。保存时核对当前点的三条独立 `.spx` 已写入目标目录。

| 界面状态 | 悬停目标与输出文件 |
|---|---|
| 整组结束，光谱列表可用 | 全选 → `07-select-all.txt` |
| 本点结果已全选 | 双向箭头 → `08-export-arrow.txt` |
| 导出菜单已展开 | 光谱区的 `Save` → `09-export-save.txt` |
| `SAVE SPECTRUM` 对话框已打开 | 保存确认按钮 → `11-save-confirm.txt` |

```powershell
Save-XrfProbe '07-select-all.txt' $cursorProbe
Save-XrfProbe '08-export-arrow.txt' $cursorProbe
Save-XrfProbe '09-export-save.txt' $cursorProbe
Save-XrfProbe '10-save-dialog.txt' @('--window-class', 'TRTOpenSaveDialog.UnicodeClass', '--details', '--depth', '8')
Save-XrfProbe '11-save-confirm.txt' $cursorProbe
```

第 10 步是在 `SAVE` 或 `SAVE SPECTRUM` 对话框打开时按窗口类名抓控件树。

### 5. 保存后抓取 Stage 和到位状态

先悬停左上方 `Stage`，抓完再手动打开载台配置。打开后抓 `CONFIGURATION STAGE` 控件树。接着分别悬停 X 输入框和 `Go!`。按现场已确认的步长和移动路径，只改 X，手动执行移动。到位后记录主界面的 **实际 X/Y/Z 和状态**，并附一张截图。

```powershell
Save-XrfProbe '12-stage-button.txt' $cursorProbe
Save-XrfProbe '13-stage-dialog.txt' @('--window-class', 'TStageControlSettingsForm.UnicodeClass', '--details', '--depth', '6')
Save-XrfProbe '14-stage-x-field.txt' $cursorProbe
Save-XrfProbe '15-stage-go.txt' $cursorProbe
Save-XrfProbe '16-stage-arrived.txt' @('--window-title', 'POINT MODE', '--details', '--depth', '8', '--max-controls', '300')
```

下一点再次打开采集设置，短测 `Count` 仍为 `3`，`Name` 改成 `7973-2`，`Number` 重置为 `1`。把 `xrf-probe` 目录和关键状态截图一并打包。可附一组实际保存的 `.spx` 文件名，用于确认点位后缀和点内编号格式。

## 现场单步自动操作

按现场探测的 Windows 界面布局定位按钮。先预览，再在同一条 `point-action` 命令末尾加 `--apply`，并在提示后 4 秒内切回 Bruker。程序检查窗口、父控件、布局尺寸和点击点的实际命中。现场从 3 次短测开始。若窗口布局或缩放不同，命令会拒绝无法唯一匹配的控件。

### 采集

先在 POINT MODE 按现场方法确认载台实际到位、循环开关、自动编号和测量条件。小三角可用 `point-action settings`，已打开的设置可用 `preset` 预填。手动确认设置后，先预览 `Acquire`。

```powershell
$brukerPid = 15848  # 改成现场实际值
.\.venv\Scripts\python.exe -m wd_xrf_helper point-action settings --pid $brukerPid
.\.venv\Scripts\python.exe -m wd_xrf_helper point-action acquire --pid $brukerPid
```

`point-action acquire --pid $brukerPid --apply` 会执行一次点击并检查循环窗口是否出现。需要把点击接入单点监视时，使用 `watch-point` 加 `--click-acquire`。监视命令会在同一次操作中验证导出目录无旧结果、点击一次、等待本次循环窗口出现并退出。若后续由 `save-point` 创建日期和料号目录，可在另一个 PowerShell 窗口执行保存，或先建好同一个目录供 `watch-point --export-dir` 监视。

### 按日期和料号保存

循环正常结束后，全选本点的光谱。可手动选中，也可在确认全选未勾选时用 `point-action select-all --pid $brukerPid --apply` 切换一次。打开双向箭头和光谱区 `Save` 可手动操作，或分别通过 `point-action export-arrow` 和 `point-action export-save` 操作。各动作都可先省略 `--apply` 预览。若切到 PowerShell 时双向箭头菜单会自动关闭，执行 `export-save --apply` 后在 4 秒内切回 Bruker 重新展开菜单，工具随后查找菜单。

打开 `SAVE` 或 `SAVE SPECTRUM` 对话框后，用下面命令核对选择和目录。将根目录换成工作站上已存在的目录，料号、谱名和次数换成当次值。

```powershell
$saveArgs = @('--pid', "$brukerPid", '--output-root', 'D:\XRF',
              '--material', 'RB23001', '--spectrum-name', '7973-1', '--count', '3')
.\.venv\Scripts\python.exe -m wd_xrf_helper point-action save-point @saveArgs
.\.venv\Scripts\python.exe -m wd_xrf_helper point-action save-point @saveArgs --apply
```

按工作站本地日期生成目录。例如 `D:\XRF\261130\RB23001`。文件按固定谱名前缀加组内编号保存，例如 `7973-1 1.spx` 到 `7973-1 3.spx`。程序核对保存窗口列出的名称完整匹配，避免选到上一点的文件。已存在本点文件时停止。实际保存后检查新文件非空、大小和写入时间稳定。

先用 3 个文件试验此版 Bruker 是否接受多个带绝对路径的文件名。若对话框不接受、路径读回截断或出现新弹窗，现场检查原生窗口和输出目录。可手动在原生对话框导航到生成的目录再保存。已有文件要先核对，避免覆盖或重复点击。

### 保存核验通过后换点

`stage-open` 定位的是现场日志中的设备网格 Stage 行。也可手动打开 `CONFIGURATION STAGE`。在弹窗中先预览 `stage-go`，并传入操作员从设备状态读到的实际 X、步长及现场确认的限制。以下用占位变量，运行前请按现场值赋值。

```powershell
.\.venv\Scripts\python.exe -m wd_xrf_helper point-action stage-open --pid $brukerPid
$stageArgs = @('--pid', "$brukerPid", '--actual-x', "$actualX", '--step-x', "$stepX",
               '--x-min', "$xMin", '--x-max', "$xMax", '--max-step', "$maxStep")
.\.venv\Scripts\python.exe -m wd_xrf_helper point-action stage-go @stageArgs
.\.venv\Scripts\python.exe -m wd_xrf_helper point-action stage-go @stageArgs --apply
```

执行时核对弹窗原 X 与人工读到的实际 X，按步长算出目标，只写 X，并确认 Y/Z 未变后点击一次 `Go!`。移动后仍由操作员核对主界面的实际到位，再执行下一点。当前动作以单步命令提供，现场先独立验证各步。

## 两点串联试跑

用这节的一条命令串起两个测点。首次在连机工作站用每点 **3 次**短测。用已有现场规程确认夹具和 X 轴路径后，在 POINT MODE 手动将载台定位到首点。首点设置示例为 `Name=7973-1`、`Count=3`、`Number=1`，启用循环采集和自动编号，确认测量条件，关闭设置窗口。开始前检查结果列表的全选框未勾选，导出格式为 `.spx`。

下面的 PID、目录、料号和坐标都是例子，必须换成实机确认值。根目录须已存在。先运行预览，确认两点的谱名、目标 X 和保存目录，再执行整条命令。

```powershell
$brukerPid = 15848
$twoArgs = @('--pid', "$brukerPid", '--output-root', 'D:\XRF', '--material', 'RB23001',
             '--spectrum-base', '7973', '--count', '3', '--actual-x', '118.872',
             '--step-x', '0.500', '--x-min', '118', '--x-max', '120', '--max-step', '0.500')
.\.venv\Scripts\python.exe -m wd_xrf_helper run-two-points @twoArgs
.\.venv\Scripts\python.exe -m wd_xrf_helper run-two-points @twoArgs --apply
```

1. 启动后按提示切回 Bruker 主窗口。工具点击首点 Acquire，等待循环窗口出现和退出，再全选本点结果、打开保存并核对新写入的光谱。
2. 首点保存核验通过后，工具打开 Stage，仅修改 X 并执行一次 Go!。**看到提示后，在 Bruker 确认运动已停止、Y/Z 正常，关闭 Stage 弹窗，将主界面显示的实际 X 填回 PowerShell。** 实际值需在目标 ±0.01 mm 内，并且比首点更接近目标，否则停止。确认后按提示切回 Bruker。
3. 工具打开 Acquire 设置，把谱名改为 `7973-2`、次数保留为 3、Number 重置为 1，确认设置并启动第二点。两点都成功时，目录 `根目录\yyMMdd\料号` 共有 6 条本次光谱。

首次到现场如果想先验证采集和移动，可用下方执行方式。两点仍由工具启动。每轮结束后按提示在 Bruker 手动导出至计划目录，保存后保持 Bruker 主窗口在前台。工具核验首点写盘后才移动。

```powershell
.\.venv\Scripts\python.exe -m wd_xrf_helper run-two-points @twoArgs --apply --manual-save
```

自动保存模式会在选中光谱不完整、对话框拒绝写入或文件名已存在时停止。若第一点已经保存，重新执行同一批会拦住同名文件。自动点击、载台和原生保存行为以现场试跑为准。

## 单点试跑与自动核对

在连机工作站的 **POINT MODE** 做一个点、3 次短测。可以先用上面的 `preset` 预填 `Name=7973-1`、`Count=3`、`Number=1`。关闭设置弹窗后，先启动监视，再手动点击一次 `Acquire`。

```powershell
$brukerPid = 15848  # 改成实机 PID
$exportDir = New-Item -ItemType Directory -Force '.\xrf-exports\7973-1'
.\.venv\Scripts\python.exe -m wd_xrf_helper watch-point --pid $brukerPid --spectrum-name 7973-1 --count 3 --export-dir $exportDir.FullName
```

若要让工具点击 `Acquire`，用下面这条命令替代上面的 `watch-point`。启动后按提示切回 Bruker，工具会点击一次。

```powershell
.\.venv\Scripts\python.exe -m wd_xrf_helper watch-point --pid $brukerPid --spectrum-name 7973-1 --count 3 --export-dir $exportDir.FullName --click-acquire
```

1. 手动启动模式下，显示「监视已就绪」后，在 Bruker 点击一次 `Acquire`。两种启动模式都需要先看到循环窗口出现，再看到它稳定隐藏。
2. 显示「循环窗口已退出」后，在 Bruker 确认整组正常结束，并全选本点光谱，通过 `Save` 导出到命令指定的本地目录。
3. 工具按现场观察到的格式核对 `7973-1 1.spx` 至 `7973-1 3.spx`。文件应当是此次新增、可读、非空且大小与写入时间稳定。命令启动前若已有同点文件，使用新目录。工具核验文件和编号，试点时另用 Bruker 打开导出文件确认内容。

三个超时可通过 `--start-timeout`、`--cycle-timeout`、`--save-timeout` 设置，默认分别为 90 秒、4 小时和 10 分钟。`Ctrl+C` 只取消监视。保存确认后仍由操作员核对载台到位并启动下一点。这个命令独立运行，桌面批次状态需要按原流程提交。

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
