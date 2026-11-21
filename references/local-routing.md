# 局部固定线宽避障布线：把“走不通”反馈给布局

适用明确的一对焊盘、两层、已校准完整几何。此工具补充AI Bridge的画线原语，不是一次完成整板的自动布线器。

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

1. 外来铜按明确网络净距膨胀，孔/槽、机械和隔离空间按两面处理。PTH的环铜应在两面copper中存在，孔本身也单列；不能把异网通孔当作只在顶层的障碍。
2. 在板框范围内建立两层八邻域网格，端点精确保留真实pad中心，用合法短段接到附近网格。每条边用指定线宽的实际缓冲多边形检查，不能只检查中心线。
3. 换层只有当完整via铜盘在两面均满足净距/板边，钻孔到所有SMD焊盘和既有孔分别满足显式退让时才允许，输出实际via。同网SMD也不能默认钻进去。当前不支持via-in-pad和自动复用既有PTH；没有空间时不穿越，也不自动退成窄线。
4. 在maxExpanded内进行A*搜索；找到后再次检查输出的每一段和每颗via。**不移动器件、不拆旧线、不自动换宽、不写EDA**。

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

## 局部改板事务

若不同普通网络争抢共享出口，先用[联合试布](competitive-workflows.md#双层联合试布)撤回离线候选、调整布线顺序。对允许重摆且没有旧铜连接的贴片组，可以让出通道后重试整批，固定网络保持原样。

记录`受影响器件ID → 物理pad → 相关走线/孔/铜区ID`，并保存未修改部分的规范几何摘要。联合重排器件时先做本体/使用空间检查，再解引脚出口。候选失败保留原板；候选通过才小批写入，旧分支按ID及类型确认后删除。写入超时先读回，不重放整批。

两脚器件旋转保留引脚身份与极性。重新导出的pad位置变了就重新生成候选；不要把旧路线仅平移后当作避障仍有效。若多次局部试布都被同一磁件/大电解阻断，记录阻挡和最大外形，改变整个功能组，而不是无限缩小网格。
