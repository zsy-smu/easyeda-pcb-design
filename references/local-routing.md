# 局部固定线宽避障布线：把“走不通”反馈给布局

适用明确的一对焊盘、两层、已校准完整几何。此工具为官方 CLI 调用的 PCB 画线 API 生成离线路径候选，不是一次完成整板的自动布线器。

```powershell
python scripts/plan_local_route.py ROUTE_INPUT.json --out ROUTE_CANDIDATE.json
```

已有受支持的专业版工程包时，先用 [EPRO 几何适配](epro-geometry-adapter.md) 自动提取实际焊盘、轨迹、实心铜区和孔，再给定目标、布线约束与装配禁区。

输入共用[地铜工具的几何合同](ground-tool.md)，示例见[geometry-input.json](../assets/examples/geometry-input.json)。改为`schema=easyeda-local-route-input/v1`，保留unit/sourceRevision/board/copper/holes/keepouts/clearanceByNet/edgeClearance；另提供：

```json
{"net":"5V", "fromPadId":"J1.1", "toPadId":"J2.1",
 "width":0.8, "grid":0.25, "viaDiameter":0.8, "viaHole":0.3,
 "viaCost":3, "viaDrillToSmdClearance":0.2, "viaHoleToHoleClearance":0.25,
 "maxExpanded":40000, "maxGridNodes":2000000}
```

这些是接口字段示例，不代表5V或大电流应使用该宽度/过孔。线宽和孔应由本板电流、温升、铜厚/制造及封装决定。`viaCost`是长度代价（mm），控制候选偏好，并非电气via电阻；maxExpanded和grid限定计算预算。不要凭网络名称正则猜电流或线宽。

## 算法实际做什么

网格寻路默认采用 `gridHeuristic=octile-exits`。对能安全进入目标焊盘的各邻近网格点，按八方向距离加最后一段真实长度估算剩余代价。不同面时再计一次换层代价。取各合法入口中的最小值。近似等价的节点优先向目标推进。对照历史结果可显式指定 `gridHeuristic=euclidean`。两种搜索可能给出不同路径。比较时固定端点方向、几何、预算、规则和快速路径开关。详见[局部摆位与试布](routable-placement.md)。

1. 给出本网络和异网的最小净距时取两者较大值。旧输入只给异网时，该值须已涵盖两网要求。针对已支持的几何，用点、轴线、线段或多边形原形求距，计入双方半径、指定净距和铜几何误差。空间索引仅筛选邻居。孔、槽和禁区作用在两面，异网 PTH 还要提供两面环铜。
2. 默认先在可共用的铜层上试直达和两种 45° 折线，满足硬约束后优先选最小剩余间距较大的路径。快速命中计一个预算单位。否则在板框内进行两层八邻域网格搜索，保持两端焊盘中心坐标。
3. 换层只有当完整via铜盘在两面均满足净距/板边，钻孔到所有SMD焊盘和既有孔分别满足显式退让时才允许，输出实际via。同网SMD也不能默认钻进去。当前不支持via-in-pad和自动复用既有PTH；没有空间时不穿越，也不自动退成窄线。
4. 网格搜索受 maxExpanded 限制。合并同向共线点后，每段同层折线至多取 32 个点，整条连接最多取 64 个点。优先保留偏离弦线较远的拐角，按原顺序试走水平、竖直与 45°。保留端点与过孔，逐段复核。离网格端接规范化可能略微增加线长。无合适替代时保留网格结果。用 `preferSimple45=false` 关闭快速路径与折线整理。两种方案都检查净距。用 `allowVias=false` 禁止新增过孔。单网工具不移动器件、不拆旧线、不自动换宽、不写 EDA。

## 同封装换位对照

普通信号交叉时，先确认能否移动器件。固定接口、去耦和反馈等有位置约束的器件。只比较 2–4 个可移动、同封装、同面、同角度、相对焊盘几何和本体包络相同的贴片件。保留位号、物理焊盘 ID、引脚和网络。已有铜连接、锁定状态未知、关键网络或归属不明时，先回查原生工程。

运行 `python scripts/plan_slot_assignment.py GEOMETRY.json ASSIGNMENT.json --out REPORT.json`。使用[工程几何](epro-geometry-adapter.md)导出的 `placements` 和完整铜、孔。按连接组约定填写 `rules`、`connections`。最小可运行样本见 [fixture](../tests/test_slot_assignment.py)。

- `schema` 用 `easyeda-slot-assignment-input/v1`。从同一快照复制 `sourceRevision` 和 `pcbUuid`。不能拼接不同修订的坐标用于写回。
- `components` 每项有实例 `id`、`movable: true` 和全局毫米外包框 `bodyMm: [xmin,ymin,xmax,ymax]`。包络相同只表示占用空间不变。
- `protectedNets` 列出禁止触及的网络。`invariantNets` 列出所有对应引脚同网且焊盘位置集合保持不变的网。两项都需显式填写，可为空数组。其余每个网必须恰有两个未布线焊盘且有一项连接任务，最多 8 条连接。
- 显式选择 `rules.allowVias`。每次网格搜索的 `rules.maxExpanded` 取 1–50000。按相同规则对每种摆位尝试原顺序和反序布线。成功连接为后续连接保留实际铜和孔。只对全部走通的方案排序，依次优先少过孔、少非标准线段、短总长、少拐点。平局保留原位。有完整原位结果时，换位的四项指标均不得变差。
- `baselineTrial`、`selectedTrial` 从 0 开始。按 `moves`、`baselineRoutes` 和 `connections` 逐焊盘复核。`BASELINE_NOT_SOLVED` 表示当前搜索未解出原位，不能计算节省百分比。`budgetExhausted` 表示至少一项试布耗尽预算。只在授权副本实施，移动后重新核对丝印、邻件、地回路与受影响网络，重铺铜、比对网表并跑原生 DRC。

比较同样端点、线宽与障碍下的 `metrics`，包括中心线长度 lengthMm、折点 bends、过孔 vias、非水平/垂直/45° 段数 non45Segments。存在非标准端接时定位实际焊盘，不宣称全程 45°。每条候选也要检查对后续连接的影响。差分、等长和开关电源关键回路禁止仅凭这些数字自动择优。

返回0是`CANDIDATE`，1是`BLOCKED`，2为输入/依赖不支持。候选保持原width，`widthFallbackUsed=false`。阻挡原因区分端点出口、预算耗尽、固定网格/线宽无路径；网格无路径不是连续几何上无解的证明。不要看到BLOCKED就减小电源线宽；先看具体功能组是否挡住出口/层间via、局部布局是否需要调整，再决定一次有依据的候选。

新生成via之间也必须满足孔边距。当前在整条路径产生后做两两检查，冲突返回`BLOCKED/via_pair_clearance`，不会保留不合格候选；它没有把全部历史via集合加入A*状态穷举其他路线，必要时调整功能组/允许走廊后重算。

## 一块完整板怎样推进

- 先人工规划/确认电源、开关、驱动、反馈/采样与去耦的**端点、返回路径及禁走区域**，保存为固定种子铜。最短路不能替代开关环路或Kelvin取样。
- 用每次最新完整铜快照生成一条普通连接候选。接受后把它的track/via纳入下一次输入；不能把多条各自在空板上得到的路线一起写回，它们会彼此撞线。
- 同网多点用明确的分支方案拆解，分别检查实际所有焊盘是否同一铜分量。现有同网铜允许重叠，但工具不会因为网名相同就认为两块铜已接通。
- 对功率宽线检查端子/焊盘出口、过孔环铜、辐条与唯一细颈；此工具没有为整条电流路径作热或载流批准。差分、高速阻抗、HDI和特殊过孔不在支持范围。
- 写入前复核sourceRevision；新线少量写、读回路径/层/宽/网/孔，再删除**确认被替代**的旧分支。最后重建地铜、导出实际铜并检查，原生DRC一起验收。

已布通的普通链可用[局部理线](placement-routing-quality.md#整理已布通的普通线)减少折返。关键线路的共线段仅在铜形等价时合并。

## 一组普通连接顺序试布

```powershell
python scripts/plan_route_group.py GEOMETRY.json GROUP.json --out GROUP_REPORT.json
```

`GROUP.json` 使用 `easyeda-route-group-input/v1`，填入与 GEOMETRY 相同的 `sourceRevision`。在 `rules` 放入本页的通用路由参数、`clearanceByNet`、`keepouts` 和 `npthClearance`。把各条连接的 `id/net/fromPadId/toPadId/width` 写入有序 `connections` 数组，每组最多 32 条。异网净距取两网指定最小值的较大者。需要单独成对约束的线路应分开处理。

每个成功候选的线、过孔盘和钻孔立即占用后续连接的搜索空间。原工程铜保留。结果按连接给出候选或阻挡原因，部分成功时返回 `PARTIAL`。失败项最多列出 12 个与直达走廊有间距冲突的实际对象，可按图元 ID 和焊盘位号回查。该列表只描述直达走廊，替代通道是否存在仍受网格、搜索预算和当前布局影响。改动顺序前先识别共享出口和关键线占用。

CG‑01 的普通连接试验依次得到 BOOT0 与 LASER_RX 候选，LED_RUN_A 返回阻挡。合成对照用例中，第二条线独立运行可布通，加入第一条已接受的铜后被挡住，验证了候选之间会互相避让。

## 双方共用狭窄通道

换顺序仍走不通、先走的线占据了通道中央时，按[共享通道试布](negotiated-routing.md)比较双方共同让位的方案。先固定板框、引脚、已有铜、禁布和回流要求。在相同预算下比较完整连接、换层次数、长度及最紧位置的余量。冲突未清时保留原布局和未连清单。

## 局部改板事务

若不同普通网络争抢共享出口，先用[联合试布](competitive-workflows.md#双层联合试布)撤回离线候选、调整布线顺序。对允许重摆且没有旧铜连接的贴片组，可以让出通道后重试整批，固定网络保持原样。

记录`受影响器件ID → 物理pad → 相关走线/孔/铜区ID`，并保存未修改部分的规范几何摘要。联合重排器件时先做本体/使用空间检查，再解引脚出口。候选失败保留原板；候选通过才小批写入，旧分支按ID及类型确认后删除。写入超时先读回，不重放整批。

两脚器件旋转保留引脚身份与极性。重新导出的pad位置变了就重新生成候选；不要把旧路线仅平移后当作避障仍有效。若多次局部试布都被同一磁件/大电解阻断，记录阻挡和最大外形，改变整个功能组，而不是无限缩小网格。
