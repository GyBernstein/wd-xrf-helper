# WD XRF Helper

Bruker M4 TORNADO Point Mode 的 Windows 值守辅助工具。默认每点 100 次，由 Bruker 的 Cyclic acquisition 执行。工具管理每个点的设置确认、定位、光谱命名、保存核验及恢复。同一批次的末点也必须核验并提交。

当前版本支持离线模拟、Windows 只读控件探测、采集参数预填和现场人工确认流程。已开放现场单步预览和执行，覆盖 Acquire、结果行全选、Stage X 定位和保存。实机验证前使用短测，移动后由操作员核对实际到位。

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

按表中的顺序操作。先点一条光谱记录，再按 `Ctrl+A` 选中结果行。保存时核对当前点的三条独立 `.spx` 已写入目标目录。

| 界面状态 | 悬停目标与输出文件 |
|---|---|
| 整组结束，光谱列表可用 | 结果列表任意一条记录 → `07-select-all.txt` |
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

循环正常结束后，点结果列表的一条光谱记录，再按 `Ctrl+A` 全选本点。也可以用 `point-action select-all --pid $brukerPid --apply` 执行这两个动作。打开双向箭头和光谱区 `Save` 可手动操作，或分别通过 `point-action export-arrow` 和 `point-action export-save` 操作。各动作都可先省略 `--apply` 预览。若切到 PowerShell 时双向箭头菜单会自动关闭，执行 `export-save --apply` 后在 4 秒内切回 Bruker 重新展开菜单，工具随后查找菜单。

打开 `SAVE` 或 `SAVE SPECTRUM` 对话框后，用下面命令核对选择和目录。将根目录换成工作站上已存在的目录，料号、谱名和次数换成当次值。

```powershell
$saveArgs = @('--pid', "$brukerPid", '--output-root', 'D:\DATA\POINT\1', '--flat-output',
              '--material', 'RB23001', '--spectrum-name', '7973-1', '--count', '3')
.\.venv\Scripts\python.exe -m wd_xrf_helper point-action save-point @saveArgs
.\.venv\Scripts\python.exe -m wd_xrf_helper point-action save-point @saveArgs --apply
```

`--flat-output` 直接保存到示例中的 `D:\DATA\POINT\1`。省略时按工作站本地日期及料号生成子目录。文件按固定谱名前缀加组内编号保存，例如 `7973-1 1.spx` 到 `7973-1 3.spx`。程序核对保存窗口列出的名称完整匹配。若不匹配，日志会列出预期数量、实际选中数量和缺少的文件名。已存在本点文件时停止。实际保存后检查新文件非空、大小和写入时间稳定。

工具通过保存窗口左侧目录树选择目标目录。右下角 `File name` 保留 Bruker 生成的文件名列表，例如 `"7973-1 1.spx""7973-1 2.spx""7973-1 3.spx"`。如果目录识别失败，可在左侧目录树手动选中目的地，核对窗口顶部路径，再保存。

### 保存核验通过后换点

`stage-open` 定位的是现场日志中的设备网格 Stage 行。也可手动打开 `CONFIGURATION STAGE`。首点文件核验通过后，先在 Bruker 清空结果列表，再换点。请将示例中的当前 X、步长及上下限替换成当次确认的现场值。

```powershell
.\.venv\Scripts\python.exe -m wd_xrf_helper point-action stage-open --pid $brukerPid --apply
.\.venv\Scripts\python.exe -m wd_xrf_helper point-action stage-go --pid $brukerPid --actual-x 180.829 --step-x 5 --x-min 180 --x-max 200 --max-step 5
```

预览正确后，在 `stage-go` 那条命令后加 `--apply`。工具只写 X 并点一次 `Go!`，随后在主界面确认实际到位。如果用 `$stageArgs` 参数数组，应先给所有变量赋值，再生成数组。

## 两种自动测量的光谱命名

`run-two-points` 和 `run-scan` 使用相同的点号和点内编号。`--spectrum-base` 输入基名，例如 `7973`。`--first-number` 是起始测点号，默认 `1`。`--count` 是每个点的循环次数。指定 `--flat-output` 后，Bruker 先在 `--output-root` 保存原始光谱，并把料号放进采集谱名前缀。下表使用 `--material RB23001 --flat-output`。

| 测点 | 采集设置 | 本点输出（每点采 3 次） |
|---|---|---|
| 第 1 点 | Spectrum Name `RB23001-7973-1`，Number `1` | `RB23001-7973-1 1.spx` 到 `RB23001-7973-1 3.spx` |
| 第 2 点 | Spectrum Name `RB23001-7973-2`，Number `1` | `RB23001-7973-2 1.spx` 到 `RB23001-7973-2 3.spx` |

省略 `--flat-output` 时，目录沿用 `输出根目录\日期\料号`，谱名形如 `7973-1`。每点启动 Acquire 前，工具通过键盘写入 Spectrum Name、Count，并重新键入 Number `1`。用 Tab 提交编辑，再点 OK，重新打开设置核对这三项。写入或提交核对失败时，工具会自动再尝试一次。请在试跑前启用 Bruker 的循环采集和自动编号。自动保存要求本点文件从 `1` 到 `Count` 完整匹配。

部分 Bruker 版本会把谱名转换成小写。谱名校验接受大小写差异，料号归档目录按输入的写法建立。每个点保存并核验完整后，先把原始光谱移入 `保存目录\料号\点位名称`，按 `点位名称-次数.spx` 命名。例如 `D:\DATA\POINT\1\RB23001\7973-1\7973-1-1.spx`。SPX 内部谱名及内容保留。已有同名点位目录时，使用新的起始编号或保存目录。命令行可加 `--no-archive` 保留 Bruker 原始文件名。

归档完成后才点击结果列表右侧的红色 ×。程序核对结果列表和右栏属于同一个谱图区域，在右栏内查找唯一的红 ×，适应长列表滚动条和侧栏宽度变化。日志会记录列表和右栏的实际坐标、间距及点击位置。部分版本清空后仍保留红 × 和空白行，程序会检查首行谱名是否稳定消失。清空确认失败时，已归档的文件仍在目标目录。归档失败时保留 Bruker 结果列表，不移动载台。

**已归档但清空失败**时，先核对原点位目录下的文件数量、编号和内容。保留归档目录，不勾选「补存当前点后继续」。确认结果列表只含这组已归档光谱后再手动清空。要继续原计划，请核对样品与原测线位置，按现场规程定位到下一个未测点。以该点为新起点，填写对应的起始文件编号和剩余点数（含新起点）。例如原计划 14 点，首点已归档，定位到第 2 点后填起始编号 2、测量点数 13，总距离留空。只改编号不会自动移到第 2 点。

### 补归档已导出的光谱

旧版中断后，如果保存目录里还留着 `t005-7973-1 1.spx` 和 `t005-7973-1 2.spx`，可以在测量结束后单独整理。以下命令只处理本点，不打开 Bruker。先省略 `--apply` 可只核验和预览。

```powershell
.\.venv\Scripts\python.exe -m wd_xrf_helper archive-point --output-root 'D:\DATA\POINT\1' --material t005 --point 7973-1 --count 2 --apply
```

程序会检查从 1 开始的连续编号、SPX 内部谱名和通道数据。两份文件将移入 `D:\DATA\POINT\1\t005\7973-1`，命名为 `7973-1-1.spx` 和 `7973-1-2.spx`。点位目录已存在、编号不符或文件不完整时停止，不覆盖历史结果。

## 两种自动测量的人工接管

`run-two-points` 和 `run-scan` 使用相同的接管流程。在参数窗口选择 **人工接管测试**，或在命令行用 `--mode assist`。自动核验失败时，PowerShell 会显示当前测点、步骤和原因。保持命令运行，核对 Bruker 已完成的动作，或在需要时补做，再回 PowerShell 按提示确认。程序核对通过后，从当前测点继续。

有些 M4 版本会在反复打开采集设置时逐渐加宽窗口。程序按父面板左右边缘、底部位置和高度比例定位唯一的底栏，不设底栏宽度上限。优先点击 OK 文字中心，读不到文字时使用相对底栏左侧的位置。若同一弹窗和底栏仍在原处，会在附近补点一次。日志会记录底栏宽度、文字中心和实际点击位置。提交后重新打开设置，核对 Name、Count 和 Number，再关闭设置并启动采集。

若日志显示某点已到位、在 `settings-ok` 停止，且确认该点尚未启动 Acquire，请核对原样品和当前坐标，关闭设置弹窗，确认结果列表为空。更新程序后从这个点重新启动，不勾选「补存当前点后继续」。例如原计划 14 点，在第 11 点采集前停止，载台仍在第 11 点时填起始文件编号 11、测量点数 4，总距离留空，保留原步长。

保存时只选 Spectrum 分组下的第一项 Save。保存框显示的谱名可以省略 `.spx`，仍要求格式为 SPX、所选谱名和编号完全匹配。日志记录 Save 的定位结果以及清空前后的首行深色像素数。

选择 **全自动** 或传入 `--mode auto` 时，操作和核验通过后会直接继续。遇到无法核验的采集、保存、清空或载台状态，程序显示具体原因后停止。在参数窗口中，全自动是默认选项。

`scan-ui`、`run-scan` 和 `run-two-points` 会根据每点采集次数选择监视方式。

- **1 次**时，先确认结果区为空，记录空闲 Acquire 按钮的文字图像，只点击一次。若没有循环窗口，须观察到按钮文字持续变化、恢复原状并出现新的光谱。若出现循环窗口，须等它退出且出现新光谱。两种情况都要求完成状态稳定，保存时继续核对谱名。请保持按钮和结果列表可见。若软件未显示可识别的状态变化，程序会停止或提示人工接管，不会重发 Acquire。
- **2–100 次**时，继续要求循环采集窗口出现并稳定退出，再全选和核对整组文件。

| 卡住的步骤 | 在 Bruker 的操作 | 回到 PowerShell 后 |
| --- | --- | --- |
| 采集设置或 OK | 核对循环采集和自动编号已开启。按提示设定 `Name`、`Count`，键入 `Number=1` 后按 Tab，再点 OK。重新打开核对，再点 OK。 | 输入 `CONTINUE`。 |
| Acquire 或等待整组结束 | 先看采集是否已经开始。确认本点从未开始时，手动点一次 Acquire。整组结束后核对本点全部光谱。 | 输入 `CONTINUE`。 |
| 选中结果或打开保存窗口 | 点一条结果，按 `Ctrl+A`。在双向箭头菜单的 **Spectrum** 分组里点第一个 **Save…**，停在保存窗口。 | 输入 `CONTINUE`，10 秒内切回保存窗口，程序继续校验并保存。需要全程手动导出时输入 `MANUAL-SAVE`。 |
| 保存或文件核验 | 在左侧目录树选中提示目录，按 Bruker 生成的文件名保存。若已有部分文件，仅补导缺失的光谱。关闭保存窗口。 | 常规编号输入 `CONTINUE`。确需保留 Bruker 原编号时输入 `KEEP-NUMBERS`。程序再次校验文件。 |
| 清空结果 | 核对结果列表，必要时点右侧红色 × 清空已保存的光谱。 | 输入 `CLEAR`。 |
| Stage 或 Go! | 按提示核对是否已经移动。若确认尚未移动，按现场规程将 X 移到提示的目标值，保持 Y/Z。载台停止后读取主界面 Stage 行的实际 X。 | 输入实际 X 并按提示切回 Bruker，程序会关闭 Stage。若 Close 未成功，手动关闭后输入 `CONTINUE`。 |

若现场出现 `7973-2 4.spx`、`7973-2 5.spx`、`7973-2 6.spx`，先确认是当前测点的完整一组，再用 `KEEP-NUMBERS` 继续试跑。程序要求数量正确、编号连续、SPX 内部谱名与文件名一致，并保留 Bruker 原编号。单改 Windows 文件名会导致内外谱名不一致。

无法确认当前动作或需要停止时，在接管提示中输入 `STOP`。10 秒用于接管后切回 Bruker。程序收到确认并完成核对后，才会推进下一步。

### 单独检查 Stage 坐标识别

如果上次日志出现 `CLIXML` 或无法读取 Stage，可先执行下面的只读检查。将 `1234` 换成当前 Bruker 的 PID，执行后 4 秒内切回 POINT MODE，保持顶部 Stage 行可见。命令只读主窗口 X/Y/Z，不打开 Stage、不移动也不采集。若读数失败，请保留报错中的 OCR 步骤或识别文本。

```powershell
.\.venv\Scripts\python.exe -m wd_xrf_helper point-action stage-read --pid 1234
```

## 采集完成但全选或保存中断后继续

如果当前点已经采完、光谱仍在 Bruker 结果列表、还没有导出文件且载台未移动，可以直接补存后继续。**先保留结果列表，不要点红 ×，也不要重新点 Acquire。** 若已手动导出、已有部分同名文件或已归档，先核对磁盘上的文件，不要重复导出。

1. 保持 POINT MODE，关闭遮挡主界面的菜单或保存弹窗，保留已测完的光谱。运行 `.\.venv\Scripts\python.exe -m wd_xrf_helper scan-ui`。
2. 使用与现有光谱一致的料号、谱名基名、当前点号及每点次数。测量点数包含要补存的这个点，距离从当前 X 算到终点。例如首点为 `RB5678-7973-1`，填料号 `RB5678`、基名 `7973`、起始文件编号 `1`、每点 `100` 次、步长 `3` mm、总距离 `6` mm、共 `3` 点。
3. 勾选 **补存当前点后继续**，点执行。程序跳过首点采集设置和 Acquire，先全选、保存、核验、归档、清空，再按计划换点。该选项默认关闭。命令行两点和总距离测量也可加 `--resume-results`。

程序会尝试让 POINT MODE 回到前台。首行点击后若焦点仍在谱图，会尝试其他可见行，必要时直接切换到本窗口的光谱列表。只有确认列表取得焦点才发送 Ctrl+A。后续核对保存窗口中的完整谱名和编号，避免只保存当前可见的几行。补存时，如果 SPX 带有 `StageX`，还会核对它与当前起点的差值是否在 0.01 mm 内。核验失败时保留列表，不自动换点。

## 按总距离测量

先在 Bruker 的 POINT MODE 手动定位首点并确认样品移动路径，再从 PowerShell 打开参数窗口。

```powershell
.\.venv\Scripts\python.exe -m wd_xrf_helper scan-ui
```

填写料号、保存目录、步长、起始文件编号、谱名基名和每点采集次数，再选运行模式。总测量距离、测量点数可任选一项，也可同时填写并核对一致性。测量点数包含首点。工具会自动填写唯一可见的 Bruker POINT MODE 的 PID。点击执行后，它打开 Stage 读首点 X，计算整段轨迹，从首点开始测量。每点保存、核验、归档并确认清空结果区后，才移动到下一点。

保存时优先选定目标目录并点击右下角 Save。目录树定位失败时，参数窗口默认允许在现有的 `D:\DATA` 下归集。程序先检查搜索范围内有无本点同名文件，再用 Bruker 当前目录保存。只有找到来自同一目录的完整新光谱组，且能核对文件名、编号及 SPX 内容时，才会移入指定目录。出现重名、组不完整、保存弹错或当前目录超出搜索范围时，按 PowerShell 提示人工处理。命令行可用 `--save-search-root 'D:\DATA'` 启用这一备用流程。

例如首点 X=180.829 mm，步长 5 mm，总距离 15 mm，计划坐标依次为 180.829、175.829、170.829、165.829 mm。共移动 3 次，采集 4 个点。两种自动测量都默认每次从当前计划坐标减去步长绝对值。确需逐步增加 X 时加 `--x-direction increase`。总距离是正数，必须能被步长整除，且终点须在现场确认的 X 范围内。单步 `point-action stage-go` 使用带正负号的步长。

也可沿用命令行。预览时提供 `--actual-x`。实际执行时可省略它，程序会从 Stage 读取首点 X。两条自动测量命令都允许省略 `--x-min`、`--x-max` 和 `--max-step`。需要额外限制 X 范围时，同时提供上下限。

```powershell
$brukerPid = 15848
$scanArgs = @('--pid', "$brukerPid", '--output-root', 'D:\DATA\POINT\1', '--flat-output',
              '--material', 'RB23001', '--spectrum-base', '7973', '--first-number', '3', '--count', '3',
              '--step-x', '5', '--distance-mm', '15', '--save-search-root', 'D:\DATA')
.\.venv\Scripts\python.exe -m wd_xrf_helper run-scan @scanArgs --actual-x 180.829
.\.venv\Scripts\python.exe -m wd_xrf_helper run-scan @scanArgs --apply
```

预览会显示起终点、移动次数、测点数和保存目录。`scan-ui`、`run-scan` 和 `run-two-points` 使用相同的换点流程。

1. 上一点归档并清空后，直接点 Stage 旁的小三角，等弹窗内 X/Y/Z 读数稳定，核对 X 与上一点位置。打开弹窗前无需 OCR。
2. 按首点和步长计算下一点的 X，避免累计界面两位小数的舍入误差。例如首点 200.000 mm，步长 2 mm，测量距离 4 mm，后两点分别写入 198.000 和 196.000。读回 X 并核对 Y/Z 未变后，点击一次 Go!。
3. 关闭 Stage 后从主窗口的设备状态行核对实际坐标。先读控件，再识别状态行字形，无法识别时才调用本机 Windows OCR。只有目标 X 稳定到位且 Y/Z 保持不变，才开始下一点。短暂读数失败只会重读，不会重复点击 Go!。

状态行无法读取或位置不符时，全自动停止，人工接管测试会提示核对实际 X。人工接管测试可加 `--manual-position` 始终人工确认到位。

## 两点串联试跑

首点按现场规程定位。启动前确认 Bruker 的循环模式和自动编号已启用，关闭设置及保存弹窗。若光谱列表已有数据，先保存需要保留的结果，再点右侧红色 × 清空。工具会分别设置两个点的 `Name`、`Count` 和 `Number=1`，以命令中的 `--count` 为准。

以下参数为示例。PID、实测 X、步长和上下限按工作站实际情况填写。`--flat-output` 直接写入已存在的 `D:\DATA\POINT\1`。示例用 `--first-number 3` 生成 `RB23001-7973-3` 和 `RB23001-7973-4`。如果这些名称已存在，请选用新的点号。

```powershell
$brukerPid = 15848
$twoArgs = @('--pid', "$brukerPid", '--output-root', 'D:\DATA\POINT\1', '--flat-output',
             '--material', 'RB23001', '--spectrum-base', '7973', '--first-number', '3', '--count', '3',
             '--actual-x', '180.829', '--step-x', '5', '--x-min', '175', '--x-max', '200', '--max-step', '5')
.\.venv\Scripts\python.exe -m wd_xrf_helper run-two-points @twoArgs
.\.venv\Scripts\python.exe -m wd_xrf_helper run-two-points @twoArgs --apply
```

1. 程序自动确认首点的采集设置，点击 Acquire 并等待整组结束，再点击一条结果、按 `Ctrl+A`、打开保存对话框并校验本点谱名。
2. 工具确认首点文件可读、谱名匹配且有通道数据后，才尝试点击结果列表右侧的红色 ×。若文件核验失败，保留结果并等待人工处理。若无法确认列表已清空，按提示人工核对或清空，输入 `CLEAR` 后才移动。
3. 工具只调整 X。确认到位后，程序关闭 Stage，再设置第二点、采集、保存、核验并清空结果区。实际状态无法自动确认时，按提示检查载台停止和 Y/Z，并输入主界面实际 X。

若现场只需手动清空，可执行 `run-two-points @twoArgs --apply --manual-clear`。如需手动选择目录并保存，可加 `--manual-save`。每点结束后，在 Bruker 用 `Ctrl+A` 选中本点结果，保存到计划目录。程序核验后按提示清空，并输入 `CLEAR`。如果出现重名提示，先核对已有文件。

需要把同一次试跑的接管步骤和失败原因带回分析时，先开启 PowerShell 转录，用原来的测量命令执行。测量结束后关闭转录。

```powershell
Start-Transcript -Path ".\xrf-trial-$(Get-Date -Format yyyyMMdd-HHmmss).log"
.\.venv\Scripts\python.exe -m wd_xrf_helper run-two-points @twoArgs --apply
Stop-Transcript
```

## 单点试跑与自动核对

在连机工作站的 **POINT MODE** 做一个点、3 次短测。可以先用上面的 `preset` 预填 `Name=7973-1`、`Count=3`、`Number=1`。关闭设置弹窗后，先启动监视，再手动点击一次 `Acquire`。

```powershell
$brukerPid = 15848  # 改成实机 PID
$exportDir = 'D:\DATA\POINT\1'
.\.venv\Scripts\python.exe -m wd_xrf_helper watch-point --pid $brukerPid --spectrum-name 7973-1 --count 3 --export-dir $exportDir
```

若要让工具点击 `Acquire`，用下面这条命令替代上面的 `watch-point`。启动后按提示切回 Bruker，工具会点击一次。

```powershell
.\.venv\Scripts\python.exe -m wd_xrf_helper watch-point --pid $brukerPid --spectrum-name 7973-1 --count 3 --export-dir $exportDir --click-acquire
```

1. 手动启动模式下，显示「监视已就绪」后，在 Bruker 点击一次 `Acquire`。两种启动模式都需要先看到循环窗口出现，再看到它稳定隐藏。
2. 显示「循环窗口已退出」后，在 Bruker 确认整组正常结束，点中一条结果再按 `Ctrl+A`，通过 `Save` 导出到命令指定的本地目录。
3. 工具按现场观察到的格式核对 `7973-1 1.spx` 至 `7973-1 3.spx`。文件应当是此次新增、可读、非空且大小与写入时间稳定。命令启动前若已有同点文件，使用新点号或新目录。出现「核验通过」后，本点已经保存，无需再点一次 `Save`。工具核验文件和编号，试点时另用 Bruker 打开导出文件确认内容。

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
