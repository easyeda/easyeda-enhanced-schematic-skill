# 通过原生 CLI 连接、绘制和回读

## 按任务分流

|任务|允许的下一步|何时停下|
|---|---|---|
|学习、检查或样式提取|识别活动页、只读快照、统计、看图|读到的对象不唯一或前后换页时丢弃该轮数据。未经请求不修改源图。|
|用户明确指定只试绘图效果|只在隔离副本用给定脚表验证外形、接线与排布|不能作为选型确认、原工程改动或生产放行。|
|已委托独立设计新板|在独立新目录生成可编辑草稿和原生预览，核对实际接线和看图结果|仅在用户已授权的功能和选型范围内试作。保留待核项，禁止改原工程或代签。|
|正式变更、改线、换型、重新布局|完成选型和确认，记录授权范围|未确认当前版本时仅整理需求、资料和电气方案。|
|受控试绘|已确认方案，且目标副本或新工程已获授权|检查目标和备份，未授权正式图时仅在允许的副本试排。|
|正式写入|独立候选通过脚本、原生网表、DRC 和看图，目标、版本与范围仍一致|任何改动超范围、检查缺项或快照过期都要重新核实。|

## 锁定唯一图页

从 PATH、安装目录和客户端帮助核实本机版本。以下命令从技能目录执行。`$Work` 须指向技能目录和工程目录之外的独立工作目录。所有输出使用新文件名。国际版将命令改为实际探测到的 `easyeda-pro`。

```powershell
$Cli = (Get-Command lceda-pro.exe -ErrorAction Stop).Source
& $Cli --help | Out-String
& $Cli doctor | Out-String
& $Cli mode query | Out-String
& $Cli open --help | Out-String
& $Cli session list | Out-String
& $Cli invoke --help | Out-String
& $Cli doc api --search getCurrentDocumentInfo | Out-String
& $Cli doc api --class-name DMT_SelectControl --method-name getCurrentDocumentInfo | Out-String
```

**只在本地试绘时先确认运行模式。** 先核对当前版本的 `open --help`。`ONLINE` 模式下打开工程路径可能触发在线导入。`mode query` 无会话参数时仅返回全局值。不要依赖这个默认值，也不要改全局设置。只做离线预览、图框校验或审阅已有导出文件时完全不需要 `open`。

仅在已授权打开、核实为独立本地副本且没有会话占用时，才可对副本使用 `open --path $Copy --headless true --mode offline`。这次模式选择仅作用于新会话。`$Copy` 必须是指定副本的绝对 `.eprj3` 文件路径，整个目录会双向同步。不要传原件，不要把输出写在工程目录中。已有专用会话时复用其 ID，避免重复打开。打开后先检查返回的 `sessionId`、`session list` 和 `mode query --session $Sid`，核实路径、`OFFLINE`、`alive`、`origin=cli` 与 `headless=true`。其他记录仍指向同一副本目录、会话身份或模式有变化时停止试绘，核实后再继续。离线库不可用时保留未核项，不自行转为在线导入。

核实 `connected`、`versionMatch` 和会话身份，不固定安装路径、端点或会话。多窗口时只读列出有焦点的图页，不能拿第一个会话或第一张图页。以 `sessionId` 设置 `$Sid`。同一工程可有多个同名图页，分别核对所属原理图、UUID、项目、活动 tab 和工程树。出现多处匹配且无法判定时再询问用户。

```powershell
$Read = @('-B','scripts/cli_snapshot.py','--cli',$Cli,'--session',$Sid)
python @Read current "$Work/target.json"
# 核对返回的窗口、工程、原理图、页名和 UUID 后继续
python @Read capture "$Work/target.json" "$Work/before.json" --png "$Work/before.png"
python -B scripts/style_profile.py "$Work/before.json"
```

`cli_snapshot.py` 只调用 doctor、会话列表、模式查询和只读 invoke。省略 current 的文件参数可以只打印身份。脚本用 stdin 传递本地 `visual.js` 和 `snapshot.js`，不会启动、切页、保存、关闭或切换运行模式。每一轮用新文件名。仅对单图页原理图使用 `--png`。单页 SVG 的文字取实际内容、字号、粗细、对齐、旋转和基线，以客户端 Canvas 测量。多页返回压缩包时脚本将视觉覆盖标为缺失，逐页取得原生矢量图并复核后再处理，不能直接拿第一张代表整本。

接入或升级后先按 `doc api --search 关键词`、`--class-name 类名`、`--method-name 方法名` 核对返回类型、枚举与限制。文件字段用 `doc format --class-name TMSheet` 等逐项查询。只认客户端当前定义。快照处理当前页的完整云端图元记录，原生网表读取 `components[Unique ID].pinInfoMap` 并交叉核对位号。不同格式、未加载图页、未解析图元或丢失引脚不能算通过。快照含工程数据，保存在用户本地。仅统计风格时输出 `style_profile.py`，分享前复核内容。

`capture` 可加 `--readers 2` 或 `--readers 4`，默认 1。只并行读取独立器件，空闲时再取下一件。按器件清单顺序汇总。读取失败时停止派发，等待已开始的查询结束。全部读取完成后才测图、取网表和复核图源。首次接入或客户端不兼容时用 1。切换窗口、测量不全或原生数据变化时丢弃本次采集。未要求彩图时省略 `--png`，验收时补原生图。

## 方案获准后的 A3 与 A4 模板

按功能选择自适应分区。以下按计划的模块顺序分区，默认用 A3，`sheet.paper` 也可选 `A4`。输出仅有图框和文字。离线 SVG 不能代替真实工程的符号、接线和网表。

```powershell
python -B scripts/design_review.py "$Work/plan.json" --approval "$Work/approval.json"
if ($LASTEXITCODE -ne 0) { throw '方案未通过或未确认' }
$Target = Get-Content -LiteralPath "$Work/target.json" -Raw -Encoding UTF8 | ConvertFrom-Json
python -B scripts/frame.py --plan "$Work/plan.json" --json "$Work/frame.json" --schematic $Target.schematic --source "$Work/new.esch2" --svg "$Work/new.svg"
if ($LASTEXITCODE -ne 0) { throw '图框生成失败' }
$Check = & $Cli format validate --file "$Work/new.esch2" | Out-String | ConvertFrom-Json
if (!$Check.ok -or !$Check.value.ok) { throw '查看 problems 后修正源文件' }
```

独立校验需要区分命令是否成功和文档是否有效。未给 `--schematic` 时父标识是临时占位，单页文件不能直接替代工程。已有图页使用真实父子关系和图元身份。不要向正在双向同步的工程目录写入测试文件。

## 从库器件到候选

操作前核对当前客户端的 API 签名。只读脚本没有写入开关。需要在授权副本上建立图框、放置库器件或设置已核实的 NC 时，为该目标单独构建经审查的 `invoke --session ... --code-file ... --args ...`，绑定已确认计划和真实目标，按阶段返回创建 ID 与回读结果。不得把网络返回的代码直接交给编辑器。

1. 用 `lib_Device.getByLcscIds` 查询实际 C 编号并保留多匹配，离线模式提供真实库标识。按厂商、型号后缀、库标识、设备版本、符号与封装选定唯一器件。用库几何确认锚点、引脚朝向、镜像和子部件。Source 放置使用库 UUID 与真实器件名，原生网表核对工程中的身份。不同库或版本不能静默替换。
2. 若为新画布，按顺序创建外框、内框、标题栏、功能框、标题及适用注释。现有页面按 ID 复用原有框。图框与文字需要精确样式时，先检查画布接口支持情况。仅在绑定的活动图页操作，返回空值立即停止。原生线型实线为 0，短划为 1，文字左上为 1。
3. 按 IC、紧邻阻容和接口组成一组放置，记录每个源图元 ID。以 `sch_SourcePin.getGeometry` 回读 `side`、`bodyBBox` 与连接点，检查 `sch_PrimitiveComponent.getAllPinsByPrimitiveId` 的 NC 状态。IC 外形锚点不能代替脚位。器件身份、位号及网络以批准方案为准。
4. 先完成本地外围实线，再跨模块扇出。拐点与分叉显式分段。核对已画出的导线后，才允许在空闲端点放置电源和地、信号网标或有方向的端口。只有手册和引脚表明确的未接脚才用 `sch_SourcePin.setNoConnect`。
5. 编辑既有电路先核对旧图元、共用节点和下游关联。保留身份用更新或替换，不按矩形范围批删。重建器件可能更换 Unique ID，影响 PCB 关联。只改授权的独立支路。失败或超时先查实已写入的部分，避免无条件重放。

## 静默试排与独立副本试绘

按排版与速度选择模式，按接线策略填写实际脚表。离线试排可读取已有布线的快照，生成的结果仅供独立空线副本使用。它会按脚表重建整个模块，不可追加到原图。普通绘图使用新输出文件，不向用户列出逐次试排冲突。

```powershell
python -B scripts/safe_draw.py "$Work/before.json" "$Work/plan.json" --output "$Work/draft.json" --preview "$Work/draft.svg" --strict-exit --diagnose
```

`phase=place` 表示需挪件或移字，此时没有任何导线或符号指令。`phase=wire` 为整批可试绘线段和标志。`phase=hold` 不含写入指令。`--strict-exit` 在待处理时退出 1，省略时保持旧版静默退出习惯。参数或输出路径错误退出 2。任何返回码都不能证明已经写入。禁止把估计边界代替客户端原生测量。

对**已授权、已用 CLI 独立打开的无界面副本**，使用其绝对 `.eprj3` 路径 `$Copy` 和唯一的 `$Sid`。该副本只含单页图框、模块、标题、器件、确定的 NC 和注释，尚未放置任何导线、标志或端口。按前述 `current` 命令单独采集该副本的 `target.json`，确认与方案目标一致。已接线的原工程和 GUI 会话不进入此流程。

先确认 `$Work` 在工程目录与技能目录之外，且每次输出为新文件。来自已有工程的副本必须同时指定源工程 `$Original` 与副本 `$Copy` 的绝对路径，目录不能相同或嵌套。目标 UUID 按本次副本采集，不能沿用另一窗口的 target。副本目录的 `sch` 树只能有一个独立 `.esch2`，不能使用重解析点、硬连接或共享文件。必要时在无布线副本准备完成后先核对其已落盘的器件与位置。

```powershell
$Stage = @('-B','scripts/stage_copy.py','--cli',$Cli,'--session',$Sid,'--copy',$Copy,'--original',$Original,
           '--target',"$Work/target.json",'--plan',"$Work/plan.json",'--output',"$Work/stage.json")
python @Stage --approval "$Work/approval.json"
```

如果确实是从零创建的独立工程，将参数数组里的 `'--original',$Original` 换成 `'--new-project'`，计划使用三个名称绑定，仍须使用采集到的实际目标和已批准的副本路径。此开关是调用者对新建工程的声明，无法判定目录是否已有内容，严禁用来处理原图。旧版确认缺少 `execution` 或 `draw-copy` 授权时，只能作方案核对。见确认范围。

仅当用户明确指定跳过方案确认、单独试看绘图效果时，改用 `python @Stage --visual-trial`。不要同时运行两条命令。视觉试验不能确认选型，也不得进入正式生产流程。

含阻容的页面必须经过 `stage_copy.py`。它核对会话、路径、图页、器件和快照，移动后自动重采、重算。最多五批，相同内容不重复执行。不得把候选 JSON 直接作为编辑器命令。脚本不打开、切页、清空或关闭会话。

1. `draw_stage.js` 写线前核对实测引脚、两端去向、逐段坐标与 `rcPaths`。缺任意一只阻容、目标脚错位、未接或绕线超限时不下发该批导线。
2. 等待客户端一致，重新读取图源中的每条 LINE 和器件引脚。完整线段集合、路径和末端符合后才放电源、地、端口和网名。随后回读实际网表与图形。要求 `rcVerified`、`rcPaths` 数量与全部阻容相符。
3. 默认 `status=capture` 只表示已回读。若已授权保存该独立副本，在上面的**同一条命令**加 `--save-copy`。脚本在保存前执行整页复核、单页 `.esch2` 库标识核对和两种原生 DRC 查询。`save_copy.js` 在每次查询前后核对活动文档和图源正文。保存后等待落盘，重采并核对路径。只有 `status=saved-copy` 且 `copySaved`、`persisted`、`drcPassed`、`diskVerified` 均为真才进入重开复核。最后一项比较磁盘和当前页的器件位置、导线段、标注与身份，`reopenedVerified` 在本进程始终为假。
4. `status=deferred` 时看 `reason`、`changed`、`copyTouched` 和 `copySaved`。失败没有自动回滚。若 `copyTouched` 为真或未知，隔离工作副本并回读实际状态。不能重放半批指令、跳过复核或用原生 `save()` 单独提交。客户端可能自行持久化临时图元，必须始终使用独立工作副本。

回执的 `elapsedMs` 计入本次授权检查与试绘流程，不含另行重开。成功退出 0，待处理退出 1，参数错误退出 2。`--readers` 只影响采集阶段。超时、保存失败或副本被其他程序改动后，应先核实磁盘与当前页，再决定如何处理。`approvedForProduction` 固定为假。

对于已有工程的授权局部改线，保留原图、干线与共享分叉，只处理指定支路。若有阻容，先取得经过整页接入检查的副本，核对原图与副本器件及每个引脚的网络差集。无法在授权范围内完成就不写回。此工具不拦截用户在编辑器中的手工操作。

## 等待与交付

逐个 await Source 业务结果，整批结束后调用 `sch_Document.waitForAllDocsConsistent()`，确认 `ok` 后再获取网表、DRC、SVG 等派生结果。文件夹工程交付前另检查 `sch_SourceDocument.waitForPersistReady({projectId})`。云端返回 notApplicable 不代表本地已有备份。按验收重采快照、核对标识、原生网表和图面。只关闭自己创建且不再需要的会话。
