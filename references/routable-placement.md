# 用走线验证局部摆位

## 何时选择这个工具

遇到两层板上一颗普通贴片件的两端出线互相干扰、需要绕过附近焊盘，先确认哪些位置和方向允许改变。锁定接口、必须紧贴电源引脚的电容、反馈网络和机械定位件。两颗同封装器件只交换位置时优先用[换位对照](local-routing.md#同封装换位对照)。走线已存在、器件带孔、部分焊盘未建模、涉及多分支网、平面、差分、时序匹配或四层内层时停止套用这个模型。

```powershell
python scripts/plan_routable_placement.py GEOMETRY.json MOVE.json --out REPORT.json
```

工具仅读输入、写离线报告。最小可运行的数据见 [sample() 和测试](../tests/test_routable_placement.py)。使用同一修订的[工程几何](epro-geometry-adapter.md)、原生读回和按项目核定的规则。绝不能把存档演示的尺寸和间距直接套进新板。

## 输入

- GEOMETRY 为 `easyeda-epro-geometry/v1`，全板毫米坐标，含 `placements`、`componentCount`、`copper`、`holes`。物理铜层必须是 [1,2]。移动实例的原点、角度、面和锁定状态都要明确。
- MOVE 为 `easyeda-routable-placement-input/v1`。填写相同的 `sourceRevision`、`pcbUuid` 和实例 `componentId`。只有确认允许移动时才设置 `movable` 为 true。显式给出 `protectedNets`。
- `expectedPads` 的每一项是 `{"id":"物理焊盘ID","pin":"1","net":"网络名"}`。从独立封装焊盘清单和逻辑网络取得，记录 `expectedPadBasis`。核对网络别名。用同一份待查几何生成期望值会漏掉两边同时缺脚的问题。脚本核对清单一致性，来源独立性由操作者验证。
- `bodiesMm` 用全部实例 ID 映射至全局 [xmin,ymin,xmax,ymax]。以已确认的装配禁入包络为宜。`bodyBasis` 说明依据。`bodyGapMm` 规定移动本体到其他本体、固定焊盘、孔的最小间距，移动焊盘需避开固定本体。两面投影保守合并。未知高度、维修空间、伸出板边的外壳需另查。
- `stepMm` 为正，`radiusSteps` 为 1 至 4。以原点为中心在 X、Y 各正负指定步数枚举。`turnsDeg` 包含 0，可加入相对逆时针 90、180、270 度。使用板坐标，不直接抄屏幕坐标。`shortlist` 取 1 至 8，控制除原位外的实际试布数量。
- `rules`、`connections` 采用[连接组格式](local-routing.md#一组普通连接顺序试布)。必须明确 `allowVias`、`keepouts` 和全部间距。每次寻路最多展开 50000 个节点。仅支持每脚一个独立且未布线的同面双焊盘网，共 1 至 4 项。按实际长度要求填写 `maxLengthMmByNet`，无此要求时给空对象。没有指定限制时，指标按整组比较，单个网可能变长，需逐网复核。
- `preferClearBodies` 默认 true。按走线外缘检查非端点器件的外包矩形投影，统计网络与器件组合数。仅作布线偏好。禁止穿过的区域必须填入硬约束 `keepouts`。过孔、隔层、电气耦合和装配干涉另查。

## 比较方法

1. 先检查原位。用同一个刚性变换移动焊盘、旋转角和本体。剔除越界、本体冲突、焊盘净距不足、触碰既有铜和违反禁区的方案。通过预筛的摆位在试布前再从完整几何复核。
2. 以实际焊盘中心试两种水平、竖直和 45° 组合。分别记录两种折线路径都受阻的网络数、无论如何选折线都冲突的网络对数。按二者之和、八方向距离、位移量及转角选取候选。名额超过一个时为最短八方向距离的摆位保留机会。逐对相容不保证整组能同时走通。
3. 在相同约束下比较原位和入围摆位。每个摆位分别按给定顺序和反序试布，前面生成的铜和孔占用后续空间。只保留全连接且满足逐网长度限制的方案。依次比较过孔数、非水平竖直或 45° 线段数、异器件投影数、实际总线长、拐点和位移。原位可行时前五项均不得恶化，关闭投影偏好时忽略该项。
4. `baselineTrial`、`selectedTrial` 是 `trials` 的零基索引。对照 `lengthByNetMm`、`foreignBodyProjections`、`move.pads` 和实际折线。`BASELINE_NOT_SOLVED` 不能计算相对提升。`INCOMPLETE` 表示未找到合格解且存在预算耗尽。`NO_CANDIDATE` 不等于全局无解。
5. 需要写回时，先分别核验原生坐标、实例 ID、锁定、固件、引脚、装配和规则。仅在授权副本实施，再重建铺铜、比对网表、查实体铜及原生 DRC。实际投板需要独立工程判断。

## 研究依据与取舍

- [Cypress 论文](https://www.csl.cornell.edu/~zhiruz/pdfs/cypress-ispd2025.pdf)讨论固定件、方向、密度与网络交叉。借鉴固定件和方向约束，本工具在小窗口内枚举离散姿态，便于逐项还原。未使用其 GPU 全局优化器。
- [pyplacer 摆位实现](https://github.com/ajokela/pyplacer/blob/main/placer.py)及[拥堵估计](https://github.com/ajokela/pyplacer/blob/main/congestion.py)使用模拟退火和探测路径。这里直接测试焊盘周围两种折线的净距，避免为几条短网设定没有依据的格子容量。HPWL 仅作诊断。
- [OpenROAD 可布性文档](https://openroad.readthedocs.io/en/latest/main/openroad/gpl/README.html)区分快速拥堵估计和更昂贵的实际布线。这里用快速预筛减少试布次数，最终按走出的铜线评估。
- [八方向启发距离](https://webdocs.cs.ualberta.ca/~nathanst/papers/incnew.pdf#page=39)给出网格距离模型。若网格坐标差为 a、b，估计为 grid × (max(a,b) + (√2 − 1) × min(a,b))。新增焊盘入口的末段长度和必要的一次换层费用。简单折线快路径、预算限制、过孔后验检查及折线整理都可能改变解，不保证最优。
- [PathFinder](https://janders.eecg.utoronto.ca/1387_2015/readings/pathfinder.pdf#page=3)用历史与当前资源使用调节拥堵代价。[Freerouting 重布记忆](https://github.com/freerouting/freerouting/blob/master/src/main/java/app/freerouting/autoroute/pipeline/RipupMemory.java)记录反复互拆的网络对。当前只尝试两种顺序，未实现全局协商重布。后续实验要单独记录重复冲突、收敛轮次及最终净距，不能直接照搬 FPGA 资源占用模型。
