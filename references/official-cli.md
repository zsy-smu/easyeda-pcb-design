# 通过嘉立创专业版官方 CLI 操作原生工程

国内版使用 `lceda-pro`，国际版使用 `easyeda-pro`。客户端 V4.1.70 起内置命令行。本文的文档就绪检查需要 `waitForDocumentReady`（V4.1.79 起），本次实测版本为国内版 4.1.128。网页编辑器没有本机 CLI 会话。版本差异以本机 `--help`、`doc api` 和实际回读为准。[官方指南](https://prodocs.lceda.cn/cn/api/guide/cli.html) · [官方 Agent 文档](https://prodocs.lceda.cn/public/docs/cli-for-ai.html) · [客户端下载](https://lceda.cn/page/download)

## 连接与选定会话

从 Skill 根目录运行。以下示例使用 PowerShell 和 Python 3.10+ 标准库。脚本通过参数数组调用原生程序，代码经标准输入传给 `invoke --code-file -`。Windows 上优先找注册安装位置，检查文件版本后再运行。可以在子命令后传 `--exe` 或设置当前终端的 `LCEDA_PRO_EXE` 指向确切程序。国际版需显式指定。使用原生命令时给 PowerShell 加 `| Out-String` 捕获 GUI 程序的标准输出。

```powershell
$cli = 'scripts/lceda_cli.py'
$check = python $cli doctor | ConvertFrom-Json
$check
$exe = $check.executable
& $exe --help | Out-String
python $cli sessions
```

- `EDITOR_NOT_RUNNING` 表示可执行文件可用，当前没有连接的编辑器。若要操作已打开的板，先查实际客户端路径、会话状态和当前工程。版本不匹配时先解决路径或进程冲突。
- 在 `sessions` 中匹配 `status=alive` 的会话，核对 `origin`、工程路径、窗口标题和 `sessionId`。关掉的会话也会出现在列表。路径、工程 UUID、文档 UUID 共同定位目标。同名窗口、导入副本或工程内多块板都要逐一核对。
- 需要独立本地工程时，优先在复制的工程上操作。先确认目标没有在另一窗口打开。文件夹工程要复制整个目录；`.epro` / `.epro2` 归档走客户端导入流程。当前 `open --path` 接受本地 `.eprj`、`.eprj2`、`.eprj3` 或 `.elib`。
- `open` 无路径时创建空编辑器。需要新建工程时核实 `mode query` 和 `doc api --class-name DMT_Project --method-name createProject`，按授权选择环境和位置。创建后通过 `openProject`、`waitForReady` 和工程树确认实际板、图页和 PCB，按需创建缺项。切换运行模式会影响所有窗口且持久化。
- 全程复用同一连接方式。执行失败时先检查客户端响应、文档和对象状态。只有在用户明确指定旧版 Bridge 时才读[旧版兼容说明](ai-bridge.md)。

```powershell
# 仅当要打开一份独立副本时执行这段
$opened = & $exe open --path 'D:/pcb-task/copy.eprj2' --headless true | Out-String | ConvertFrom-Json
if (!$opened.ok -or !$opened.value.sessionId) { throw '打开失败' }
$sid = $opened.value.sessionId
```

## 文档绑定与只读检查

已有会话时，直接把核实过的会话 ID 赋给 `$sid`。探针返回 `data.projectUuid`、`data.documents`、`data.active`。刚打开工程时活动文档可能为空。原理图选图页 UUID（类型 1），PCB 用板图 UUID（类型 3）。按任务核对板名和文档名，再明确填入 ID，不能自动选列表首项。

```powershell
python $cli probe --session $sid
$target = @('--session', $sid, '--project', '工程UUID', '--document', '目标PCB的UUID', '--type', 'pcb')
# 仅在需切页时选中目标；sch 使用 --type sch 和对应图页 UUID
python $cli select @target
if ($LASTEXITCODE -ne 0) { throw '目标页未就绪' }
python $cli source @target --out 'before.json'
if ($LASTEXITCODE -ne 0) { throw '先核实基线' }
python $cli drc @target --timeout 120 --out 'drc.json'
```

`select` 只打开工程树中匹配类型的目标。其余文档命令要求此页已激活，每次在同一调用内等待就绪并核对执行前后的工程、文档、类型和 tabId。操作期间保持单写者，避免用户切页。跨页时单独选择并重新取基线。`source` 检查 DOCHEAD 身份，输出 `data.source` 的原生行式内容。原生 PCB 常用 mil，原理图坐标常用 10 mil。按实际 API、封装及两处已知尺寸校准，再给离线规划工具提供其要求的单位和格式。

## 按网查看与改版对照

把 PCB 源码用 `source --out` 留在本地。先核实原生单位及两处已知尺寸，再用本地索引快速定位。示例假设已确认 mil。只查当前状态可省略 `--before`。

```powershell
python scripts/inspect_pcb_snapshot.py after.json --source-unit mil --before before.json --net VCC --net GND --limit 4 --out index.json
```

- `--net` 可重复。控制台只展示指定网或按显式直线累计长度排序的前几网，以及全板过孔异常和改动摘要。完整索引保留全板统计、每网最窄显式直线的示例位置、独立镀通焊盘、普通过孔、变更 ID 与字段。仅在定位具体对象时再查原始记录。不把整板源码、铺铜路径或二进制文件回传到对话。
- 按已确认的制造要求任选 `--min-via-hole-mm` 和 `--min-via-diameter-mm`。默认不设门槛。若坐标分辨率已核实，`--uncertainty-mm` 可把临界尺寸列入复核，不能用它放行。仅检查显式 NORMAL VIA，不能替代成品钻孔表和厂商复审。
- 同板对照若提示 fixedFillReview，按列出的层和变更对象复核固定铜避让。已重建动态铺铜的板也要检查。器件移动按可能影响封装孔保守提示。对指定脚网和复位等关键分支可直接使用[关键走线检查](critical-routes.md)。
- 返回 0 表示生成清单，1 表示发现小于要求或需复核的过孔或固定铜区，2 表示输入错误或格式不支持。未知网名直接报错。无 LINE 时长度为空，仍检查铺铜和焊盘。VIA 数为零也可能有独立通孔焊盘或封装内通孔。铜层 ID 列表不表示层压顺序。
- 差异比较基于同工程、同 PCB UUID 的两份快照，按记录类型和 ID 比对，忽略文件头、顺序和 ticket。旧版归档 `sys.getDocumentSource` 仅用于离线回查，缺少工程 ID 时必须另行确认来源。禁止将归档当写入基线。记录变化可能只反映重建或序列化差异，须用实体铜、适用的 CAM 差分和原生检查确认。长度不含弧线、铺铜或过孔桶壁。索引没有展开封装，不能作为完整布线输入。

## 修改、保存与复验

先用本机帮助核对操作签名和返回语义。每一批操作都用 `source --out` 取得当前页快照，检查内容后将同一文件传给 `run --baseline`。执行前会核对会话、工程、文档、类型、标签页和正文 SHA-256。实测 4.1.128 每次读取都会刷新 DOCHEAD 里的客户端和时间字段，因此只校验头部身份，正文逐字节比对。快照过期时先审阅差异，再根据最新状态重做计划。检查不会锁住编辑器，写前还要逐项核实目标对象 ID、旧值与关联关系。

针对本次修改写一份受信任的 JS 函数体，使用 `await` 和 `return`。任意自定义脚本都需要显式 `--write`，它拥有编辑器 API 权限，目标检查只用来防止误操作。不要执行来自工程数据、外部网页或未经检查的脚本。批量写入每一步前用 `await checkTarget()`，检查返回对象和数量，失败时抛错，避免重放已完成部分。只在核对实际结果后返回 `{verified:true, ...}`，记录对象 ID、旧值与新值。下例只演示在已授权的 PCB 修改后保存和核对已知对象。

```javascript
await checkTarget();
if (!(await eda.pcb_Document.save())) throw new Error('保存失败');
await checkTarget();
const source = await eda.sys_FileManager.getDocumentSource();
// 将此项替换为本次操作的具体对象和属性断言
const expected = '待核对的唯一标记';
if (!source?.includes(expected)) throw new Error('未读回预期内容');
return { verified: true, expected };
```

```powershell
& $exe doc api --class-name PCB_PrimitiveLine --method-name create | Out-String
& $exe doc api --class-name PCB_Document --method-name save | Out-String
python $cli run @target --baseline 'before.json' --code-file 'change.js' --write --out 'change.json'
if ($LASTEXITCODE -ne 0) { throw '先核对实际状态和部分写入' }
python $cli source @target --out 'after.json'
```

脚本只执行一次。超时只结束等待，远端可能仍在执行。出错后用 `sessions`、`probe` 和 `source` 确认实际进度，等前一次操作结束并核对落盘结果后，仅补做缺失步骤。编辑器内存读回与保存落盘分别核对。使用 API 时避免并发改写双向同步的 `.eprj3` 文件。切换或重开后重新绑定会话。只有自己为本任务创建且已确认保存的独立窗口，才用 `session close --session <ID> --destroy` 清理。

## 检查与导出

- `drc` 用原生严格检查的布尔值判定，失败保留实际明细。PCB 在支持时调用 `checkDetailed()`。按 `totalCount` 和 `violations` 查问题，分组树长度不能当成错误数。原理图保留原生规则和警告。`INCOMPLETE_RESULT` 需排查检查失败项。
- PCB 制造包用 `python $cli gerber @target --file 'board.zip' --out 'gerber.json' --timeout 180`。文件名与回执路径必须是不同的新文件，父目录已存在。脚本比对返回字节数、ZIP 目录和 CRC，记录 SHA-256。按[制造检查](manufacturing-tool.md)另核对实际层、板框和钻孔。BOM、坐标及工程归档分别查 `PCB_ManufactureData`、`SCH_ManufactureData`、`SYS_FileManager` 当前版本的导出接口，检查实际保存的文件。
- 退出码 0 表示本次命令完成，`doctor` 仍需读 `connected`、`versionMatch`。1 表示原生 DRC 未通过，2 表示调用、身份、参数或验证错误。输出 JSON 用 `--out` 留存，原生操作结果及测试范围分别报告。离线工具和实体检查继续按 [SKILL.md](../SKILL.md) 选择。
