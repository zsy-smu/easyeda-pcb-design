# 从器件布局到多网试布

## 先确定能改变的对象

只读输入，报告另存。先记录工程、PCB UUID、版本哈希、层序、网络和焊盘清单、线宽、最小间距、板边、钻孔、机壳及禁布。锁住结构、插拔空间、测试点、关键电源回路与专用信号。差分、高速、时钟、模拟和电源需先单独设计，普通网没有自动识别或替用户授权的能力。未知规则不得沿用下方实验值。

先按硬约束淘汰候选，再比较布通的完整网数、总长、过孔、弯折、最紧间距余量及改动量。禁布穿越、方向错误和参考面缺口都不能抵扣。保存失败清单和原方案。候选只在所给几何和预算下成立。回到 EDA 必须按现有流程在副本重建铺铜、重读网表、运行原生 DRC、复查回流和制造数据。不要把试布 JSON 当整板工程或投板资料。

## 公开板复现

取 [Adafruit BMP280 Breakout PCB](https://github.com/adafruit/Adafruit-BMP280-Breakout-PCB) 中的原始二进制字节，保留作者和上游许可。脚本检查 Git blob SHA-1，不能把换行改成 CRLF。两个文件属于同一产品家族，按开发样例解释。仅使用焊盘、钻孔、轮廓和连接关系生成候选，生成后才统计作者的原走线。电源、地、原铺铜及外壳约束不参加对照。全连仅限指定子集，比较长度时注意原线宽可能混用。以下命令在 skill 根目录运行，分别写到不存在的新文件。

```text
python scripts/benchmark_sensor_boards.py "Adafruit BMP280.brd" --out bmp.json
python scripts/benchmark_sensor_boards.py "Adafruit BMP280 STEMMA QT.brd" --out qt.json
python scripts/benchmark_sensor_boards.py "Adafruit BMP280.brd" --hide-placement 421 --out seed421.json
python scripts/benchmark_sensor_boards.py "Adafruit BMP280 STEMMA QT.brd" --margin-mm 0.025 --polish-attempts 24 --out qt-margin.json
```

- 原版 blob 为 `a180c356eee83106f7606026c6d7328435b50297`，QT 版为 `d562f51703abefaa66fe5d92005fac4db0fcce42`。请从源文件校验，不接受通用 EAGLE 导入。
- 两处安装孔和两处基准点的封装限制图元均按实心禁布圆盘保守应用于双面。QT 板 SJ1 的两块附加铜形分别绑定相交的单个焊盘。遗漏这些约束的旧成绩作废。额外间距和后处理仅在显式启用时生效。留意最紧对象、约束值和剩余裕量。
- `--hide-placement` 只用于原版。丢弃 R1、R2、R4、R7、R8、D2 的原坐标，保留封装相对焊盘及初始朝向。用焊盘外包框近似本体，随机生成初态，固定其他器件。先比同一随机种子的初态和入选方案，再换 1729 等种子复测。真实外壳需要实测尺寸。对照中把总线当普通几何任务，不能据此交付总线布线。

## 多网试布

`python scripts/plan_board_routes.py board.json job.json --out result.json`。输入为 [双层快照](local-routing.md) 或下节的四层快照。例子为测试值，单位 mm，按输入完整列出各网间距，包括 NC。源板只保留已有铜。指定网必须尚未走线。遮线实验请在内存副本清掉指定网相关导线、泪滴、过孔及钻孔，保留焊盘，锁定原始哈希和新输入哈希。不得对生产工程执行此步骤。

```json
{
  "schema":"easyeda-board-routing-input/v1","sourceRevision":"demo","pcbUuid":"board",
  "protectedNets":["GND"],"widths":{"A":0.2},
  "maxPasses":3,"maxAttempts":32,"maxExpandedTotal":20000,"maxViasPerConnection":2,
  "rules":{"allowVias":true,"grid":0.2,"edgeClearance":0.3,"viaDiameter":0.65,
    "viaHole":0.3,"viaCost":3,"viaDrillToSmdClearance":0.2,"viaHoleToHoleClearance":0.25,
    "npthClearance":0.3,"keepouts":[],"clearanceByNet":{"A":0.18,"GND":0.18,"NC":0.18},"maxExpanded":3000}
}
```

- 按物理焊盘生成初始最小生成树，估计共享走廊，逐段试布。拥塞时换顺序、反向、换接子树或撤回本轮候选。可加 `reserveMarginMm` 保留间距余量，允许过孔时可用较低的正 `viaProbeCost` 二次搜索。最终评分始终按原 `viaCost`，每条连接独立限制过孔数。最多 128 网、每网 128 个端点、合计 512 条连接、12 轮，搜索预算见脚本。无法保证找到全局最优。
- 复核所有端点，逐段重放几何，扣除孔后按同层重叠和配对镀孔重建铜连通。任一网失败不交付局部走线，查 `unresolved`、`passes`、`attempts`。超预算不代表不可布。退出码 0 为候选或符合已声明几何限值，1 为未完成或需复核，2 为输入错误。CLI 只写新报告。

可选的 `polishAttempts` 为 0 到 96。只有找到完整候选且预算有剩余时，才会撤下局部候选边尝试少孔连接。仅接受整板重新检查通过、过孔和计入换层代价的总成本同步降低的版本。报告 improvements 为空表示没有接受新的替代走线。

当多条线竞争同一个出口，可在请求顶层填 `"firstNets":["STATUS","LED0"]`。只接受本次试布范围内的唯一网名，按指定顺序优先尝试，局部让位时不移除它们。整轮回退仍会重新搜索。以 `passes[].edgeOrder` 为实际调度记录。优先级不赋予换层权限。

## 四层外层试布

在 `check_reference_projection.py PROJECT.epro CAM.zip SETTINGS.json --out projection.json` 后附加 `--geometry-out four.json`。源文件与 CAM 必须是同版。仅支持物理顺序 1、15、16、2 和已覆盖的记录。内层用受支持的源填充与成品铜交集，再扣去异网几何及孔。封装多层圆形填充按全层障碍处理，特殊多边形焊盘只作固定障碍。报告 REVIEW 时先审查风险，导出仅供离线比较。

- 试布请求增加 `"reference":{"net":"GND","marginMm":0.1}`（仅示例）。该网应受保护。设置 `allowVias=false`、`maxViasPerConnection=0`，移除 `viaProbeCost`。路径按半线宽和余量收缩后的相邻参考区搜索，每个网只走一个外层，不自动钻穿内层，不跨面借道通孔。
- 可在投影检查设置中增加正数 `stitchMaxMm`。仅当两面相邻参考网相同、钻孔唯一匹配且环带与两层参考铜均有面积重合时记录附近回流孔候选。结果并不证明镀通或参考面全局连通。参考网不同需按真实层叠检查回流路径，不能靠最近的地过孔消除。原理见 [TI 布局指南](https://www.ti.com/lit/an/spraar7j/spraar7j.pdf)。

### 受限换层

保留上面的单面方案作为基线。确认两侧实际参考铜和换层理由后，才在副本中对明确列出的普通点对点贴片网络试用下列字段。数值只用于说明输入格式。晶振、差分、敏感模拟线、关键电源和未分类网络留在专门的设计与审查流程。

```json
{
  "adaptive": true,
  "maxViasPerConnection": 2,
  "reference": {
    "net": "GND", "marginMm": 0.1,
    "transitions": {
      "nets": ["LED0"], "bottomNet": "3V3",
      "clearanceMm": 0.24, "webMm": 0.16,
      "basis": "教学样例，实际填写层叠和间距依据，记录回流转换审查位置"
    }
  }
}
```

在原 `rules` 中设置 `allowVias=true`。L2 和 L3 的网名必须分别等于 `net` 与 `bottomNet`，均纳入 `protectedNets` 并明确各自间距。只接受恰有两个单面贴片焊盘且无其他本网络铜的换层网。其余普通网仍受单面限制。双层模式不使用这些参考面字段。

1. 反焊盘半径按过孔外径的一半加 `clearanceMm` 计算，间距至少覆盖相关网络含预留余量的规则。两个内层扣孔后都要留出 `webMm` 的连续铜边。避让固定焊盘、导线、圆形铜及焊盘延伸区的投影。其他铺铜的电流通道仍需独立审查。
2. 新孔避让先前路径，后续线避让先前开窗。全部走完后重新逐条与其他候选比对，只允许相连的两段进出自己的开窗，检查完整线宽和余量。换层数量不同的搜索路径分开保留，同一位置、同一数量只保留一种历史，仍可能漏解。
3. 开启 `adaptive`、未指定 `viaProbeCost` 且仍可尝试两次时，正向轮次共享单次节点上限。同面贴片两端、每条允许两孔且剩余单次额度至少 1536 时，约三分之一按原价试布。若耗尽，余下额度从两端向中间搜索，每端最多钻一次，交会时检查孔距与开窗间铜边。其他情形约三分之二按原价、余下单向重试。反向轮次沿用原搜索，最终成本按原价计算。双向搜索每个网格位置与面只保留一条到达路径，可能漏解。通过 `attempts[].viaSiteChecks` 定位首个失败原因和坐标。计数含重复检查和终检，不能当成不同孔位数。先查 `planeOrWeb` 的开窗和铜边，再看 `fixedProjection`、`priorRouteOrCut`、外层铜、孔距和板边。
4. 按 `metrics.planeReview.proposedAntipads` 中的层号、网络、坐标和半径逐个审查。每处换层均要确认实际回流路径，特别是参考网改变时。脚本只输出候选，未建立回流器件、修改内层或写回工程。回到副本重建两层实际铜，重跑投影、连通、原生 DRC 与制造文件检查。不能据此推定电源完整性或实物性能。

在上述自适应正向轮次中，若单次可用预算至少为 1536 个节点且余下尝试至少 3 次，先从目标焊盘反查最多 64 个节点，计入原价搜索预算。仅在已穷尽当前网格上的可达区域且没找到可用换层点时记录 `exitPadId` 和 `exitPad`。用后者查看受困端的位号、脚号、毫米坐标和层号，缺少位号或脚号时保留空值。不要用连接的原始起终点次序推断反查方向。反查超时会继续正常搜索，不能把它当作出口被封。查到受困焊盘后，优先复查该脚周围的固定铜、孔位及参考层缺口。

保留旧开窗与按剩余铜重新估算平面属于两种不同实验。须分别记录输入哈希、规则、失败网和预算，不能合并计算成功率。重新估算的铜不得当作实际 CAM。

## 受控重试

先保留不改规则的整组试布。若单网独立可走、多网合并后某个脚被堵，检查第一次失败时占用出口的候选。原本受限的焊盘优先核对元件方向与固定障碍。不能用删铜、缩线、换参考网或碰运气增加过孔替代审查。

下列键值放在 `easyeda-board-routing-input/v1` 请求顶层。预算仅示例，需要至少覆盖原请求的一次 `maxExpandedTotal` 和 `maxAttempts`。使用 `python scripts/recover_board_routes.py board.json retry.json --out retry-report.json`，无需先手动再算一次原方案。

```json
{
  "recovery": {
    "maxExpandedTotal": 60000,
    "maxAttempts": 96,
    "variants": [
      {"retryUnresolvedFirst": true, "gridPhase": [0.5, 0]},
      {"retryUnresolvedFirst": true, "gridPhase": [0, 0.5]}
    ]
  }
}
```

- 先试原条件，再按序尝试最多 7 个去重选项。每组从原板重算，受原单组上限与总剩余额度的较小者限制。整个过程最多 2,000,000 个展开节点、1024 次尝试。首组完整解立即复核，逆序输入连接并按原规则验算。只有 `plan` 中的完整候选可审阅。顶层 `trials`、`expansions`、`attempts` 统计总成本，不能拿多轮的结果宣传为单轮通过。
- `retryUnresolvedFirst` 只影响重试的首轮顺序，依据原始一轮试布留下的未完成网。设计者指定的 `firstNets` 优先，重试提示不赋予网络额外锁定权。每个选项独立基于原始请求，不能更改物理约束或层叠。
- 若相同起点偏移仍错过狭窄通道，可在单个重试选项中显式给出正数 `searchGridMm`。它只改变搜索采样步距，不能覆盖导线宽度、间距、过孔、搜索上限或参考面。不要默认越细越好。对窄余量另起一组设置有依据的 `reserveMarginMm`，保留原组结果，用各自的 `trials[].gridMm` 和合计开销比较。
- `gridPhase` 是按网格间距计的 X、Y 起点偏移，各在 [0, 1) 内。它只改变采样位置。单次试布也可单独指定。网格太大时可在原请求顶层显式设置 `localGrid: true`，将搜索限制在同时容纳两个焊盘的整数索引窗口，保留所有障碍。看 `attempts[].localGrid` 的范围和节点数。局部搜索失败只代表该窗口内未找到解。窗口连两端及其出口都装不下时应重新划定工作区域。
- 双层开了 `adaptive`，优先把 `variants` 换成 `[{"twoLayerStrategy":"pin-first"},{"twoLayerStrategy":"pin-pair"}]`。前者在正向轮次优先从可用面更少的一侧出发，后者仅在已明确给定低价 `viaProbeCost` 且每连接允许两孔时才可用，低价探路从两端搜索。无授权时省略后一项。不能用低价估算实际代价。焊盘重叠提示的确认方式见 [封装接触](adaptive.md)。

## 焊盘出口

当多次搜索都卡在同一个焊盘时，使用 `python scripts/review_pad_escape.py board.json probe.json --out escape.json`。输入示例中的 routing 换成完整的普通试布请求，去掉外层 recovery 配置。padIds 填请求中实际待连的端点 ID，可列 1 至 32 个，探测距离 reachMm 须大于 0 且不超过 50 mm。

```json
{"schema":"easyeda-pad-escape-input/v1","routing":{},"padIds":["U1.7"],"reachMm":2}
```

从焊盘中心沿坐标系正 X 方向起，每 45° 逆时针检查一次。对整段线做检查，逐步缩小首个受限位置的区间，输出最后可行长度 clearMm、首个阻挡对象 firstBlock、位置与间距要求。起点即受限时两者长度均为零。首个区间内遇到多个限制只列一项。算法的数值区间不代表制造精度。

- 出现 reference 时，核对相邻参考层、原铜开窗和过孔是否仍对应当前方案。若只在几何副本中移除了旧线与过孔，原参考层可能还留有开窗。确认真实重铺前继续保留约束。
- 出现 copper、hole、board 或 keepout 时，先核对实物位号、孔、板边及装配限制，优先调整授权范围内的出线顺序或布局。报告使用请求前的固定几何，不包括尚未写回的其他候选。
- 仅诊断直线起步，不尝试转弯、换层或移动器件。全方向受限也不能断言无解。报告为 `REVIEW`，退出码 1 表示待复核，2 表示输入或执行错误。

## 逐网复核

出现两孔之间的短折线时，可在允许过孔的板级请求中显式设置 `alignAttempts`，默认 0，最多 16。仅在整组已经连通后尝试微调新提出的过孔，每次位移不大于两格且不大于过孔外半径。跳过有中途接点的整网。每次候选都消耗一次 `maxAttempts`，不新增网格展开。必须减少拐弯，保持总线长不增、孔数不变、全组最小余量不降，且全部网络与参考面复核通过才能采用。看 `improvements[].movedVia` 和 `attempts` 中的拒绝原因。成功后仍应复查变化位置的实际工艺与各自余量。不得借此移动工程已有过孔。

用 `python scripts/render_board_routes.py board.json retry.json retry-report.json --title "Board A" --out review.html`，普通试布也可用其原请求与配套报告。页面直接离线打开，点网络聚焦，开关原铜、外层及参考层，滚轮缩放，拖动平移。页面分别给出原规则余量和额外预留后的余量。点“定位最窄处”查看测距两端，涉及两条候选网时同时高亮。按约束分别取铜边、孔边、板边或禁布区边界，计入模型声明的公差。若目标编号不唯一或测距不符，保留数值并省略定位。图中原有铜面和拟开窗分开显示，不能当成重铺铜后的实际效果。图形只用于人工复核，不用于制造。

## 多器件布局

`python scripts/anneal_board_placement.py board.json placement.json --out poses.json` 只处理未走线的双层板。输入字段见 `tests/test_board_lab.py`。按 componentId 提供全部 `components`，每项填写绝对原点 origin、绝对本体矩形 body、所在面 layers、明确锁定状态 locked。仅把授权的单面贴片件加入 movable，逐项给出绝对区域 bounds、相对转角 angles（含 0，限直角）和步距 pitch。矩形为 [左,下,右,上]。把插拔与工具空间纳入 keepouts 或本体包络。原始固定件之间的冲突另审查。

`routing` 采用上节双层请求。明确 `deferredNets` 表示允许移动焊盘、后续单独布线的网，不得挪用受保护网络。填写 `bodyGapMm, keepouts, limits, seed, iterations, shortlist, cellMm, congestionWeight`。limits 每项为焊盘 ID 对 a、b 和最大直线距离 maxMm。检查参考坐标、机械间距和距离限制后，退火比较半周长与公共网格占用，再对初态和不同的备选布局实际试布。按完成度和实际代价选择。移动记录与其 plan 必须一起审阅，禁止把走线套在原坐标上。

给出 `siteBudget` 可启用候选位置筛选，取值从可动器件数至 50000。先按引脚限制、机械禁区、固定邻件和铜间距排除不可放的位置，再从选择最少的器件开始回溯。筛选次数与组合尝试各受该值限制，退火和试布另计。看 `siteReview.parts` 的检查覆盖率、被拒原因和具体邻件。全量检查后单个器件无位置才标 `no_legal_site_in_domain`。抽样用尽、组合额度耗尽和已筛位置不相容分别是 `site_budget_exhausted`、`assignment_budget_exhausted`、`no_compatible_screened_seed`，均不代表整个板型无解。

有可用布局时建议同时使用 `"siteBudget":4096,"preserveBaseline":true`（次数为示例）。先按原方法实际试布，再对筛选后的候选池试布，每池各自受 `shortlist` 限制。新解要有明确改善，且总长度、孔数、拐弯、原价、最小间距余量、功能组加权距离、每个去耦/反馈/滤波引脚对距离都不能变差。距离只反映端点间距，不能证明电流回路。检查 `refinement.selectedPool`、`rejectionReasons` 和两池合计 `totalExpansions`，不能只报被选方案的开销。最终重建变换后的焊盘，逐个核对固定件并复算布线。原布局、移动记录与相应走线要成套保留。

若放置步距允许调整，可在已有 `siteBudget` 的请求中显式加 `"refineEmptySites":{"R1":2}`。只有 R1 原网格已查完且一个合法点也没有时，才用剩余次数补查半步网格。只列允许细化的可移动位号，分母为 2 至 4 的整数。细化后的网格含角度组合每件至多 25000 个位置。保留角度、边界、固定件、引脚距离和禁区，不改变布线网格。检查 `siteReview.parts.R1.subdivision` 的新增计数，已计入外层合计。若步距是机械定位硬约束，或原网格尚未查完，保持原步距。

## 电源去回路径

`python scripts/review_power_geometry.py board.json power.json --out power-review.json`。支持双层几何，按芯片手册和引脚功能指定每一个换流或去耦回路。见 [ADI AN-136](https://www.analog.com/en/resources/app-notes/an-136.html)。以下 ID 应换成实际物理焊盘，限值需有可追溯依据。

```json
{"schema":"easyeda-power-geometry-input/v1","pcbUuid":"board","sourceRevision":"demo",
 "loops":[{"id":"input","supply":["Cin+","VIN"],"return":["PGND","Cin-"],
 "maxSpanMm":null,"maxHullMm2":null,"maxLayerChanges":null,"minTrackMm":null,"minCorridorMm":null}],
 "separations":[{"aggressor":"SW","sensitive":"FB","minMm":null,"includeOpposite":true}]}
```

检查两条同网路径，优先少换层，列出见证对象和显式窄线。异面间距为平面投影。焊盘凸包面积只衡量端点分布。可选 minCorridorMm 按给定直径，在扣孔后的同面铜区内收缩半径并检查是否有连续区域触及两端焊盘。适合筛查细颈，保守近似会把等宽临界情形列入复核。换层、焊盘本身过窄也可能导致找不到同面通道，不能据此判定断路。缺参数保留 null 并标为 REVIEW。结合数据手册、实际负载、铜厚、压降、热与纹波测量另行评估。
