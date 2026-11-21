# 自动试布、布局量化和改版验收

用于整板初布、窄通道堵线、外部路由器往返和有明确保护范围的改版。普通局部修改继续使用现有工具。所有输入按当前项目校准。

## 双层联合试布

```powershell
python scripts/plan_joint_route.py GEOMETRY.json JOINT.json --out PLAN.json
python scripts/check_route_readback.py BEFORE.json PLAN.json AFTER.json --tolerance-mm 0.001 --out READBACK.json
```

JOINT 沿用[顺序试布](local-routing.md#一组普通连接顺序试布)的 sourceRevision、rules、connections，schema 为 easyeda-joint-route-input/v1，每组最多 12 条普通连接。

| 字段 | 含义 |
| --- | --- |
| maxAttempts | 所有布局共用的单连接寻路次数上限，1～1024 |
| maxAttemptsPerPose | 单一布局可用次数，上限为 maxAttempts |
| maxExpandedTotal | 全部尝试共用的 A* 展开上限，1～2,000,000；rules.maxExpanded 仍限制单次 |
| protectedNets | 可选网名清单。冻结的电源、时钟、差分或采样网不能进入需求，也不能移动其焊盘 |
| groupMotion | 可选的一个授权刚体移动组。省略时固定摆放 |

原排网顺序先试。失败时撤回当前分支的新候选，试反向搜索和其他顺序。每步都把已选走线、孔和环铜纳入后续避障。所有原铜保留。只有同一布局、同一分支全套路径齐全才输出 CANDIDATE。INCOMPLETE 表示预算耗尽；BLOCKED 表示本次尝试范围内未成。这两种结果只含尝试、已解连接 ID 和失败诊断。直达走廊报告的障碍用于定位，替代通道仍需试布。

groupMotion.placement 使用 easyeda-group-placement-input/v1，提供同源板框、全部器件本体及物理焊盘、固定状态、禁区和关键距离。由工具生成 candidates。另给 axes（x/y 列表）、stepMm、steps（1～3）、rotationsDeg（允许的 0/90/180/270）和 maxPoses（1～12）。工具在原位不能闭合时比较单轴近邻和允许转角，保持组内关系。当前只接受无孔、焊盘未接固定铜的 SMD 组，受影响命名网须提供连通其所有焊盘的需求图。已布铜、通孔、锁定件、漏焊盘和不匹配快照会被拒绝。候选保留每条网的线宽、过孔和网距设定。

支持范围为两层普通单端连接、一个已声明 SMD 组和有限的顺序/反向搜索。四层联合搜索、差分与等长、自行识别功能组、任意同层备选路径和带旧铜随组移动均需单独实现。

## 写回后的验收

从保存后的原生工程重新导出同一 PCB，提取 AFTER。回读核对原始几何文件 SHA-256、源版本与 PCB UUID，比较原铜和孔、计划移动的焊盘、分段后的实际中心线、网、层、线宽、过孔环铜与镀孔。坐标容差由本编辑器量化误差给出，尺寸容差最多 0.0005 mm。另逐层从预期起点追到终点，有匹配实际 PTH 的同网对象才允许跨层。回读之后继续跑原生 DRC、实际覆铜、CAM 连通性与适用的工程重导入验收。

## 摆位规则和通道容量

- 原放置合同可加 distanceRules。每条给 id、basis（手册或本板要求）、metric（edge 或 anchor）、minimumMm/maximumMm 至少一项，以及 a、b 两端。每端用 {"kind":"pad","id":"物理焊盘 ID"} 或 body 类型的器件 ID。适用于去耦到供电脚、晶振、连接器到保护器件、IMU 到热源。规则跟随候选输出实际测量值和 ID；直线结果作为摆位筛选。
- check_route_channels.py CHANNELS.json --out REPORT.json。schema 为 easyeda-channel-input/v1，另给 unit（mm）、sourceRevision、实际 board、copperLayers、obstacles（规范形状及明确 layers）、sections。每个截面给 id/layer/from/to/widthMm/betweenMm/obstacleGapMm/edgeGapMm/requiredLanes。结果量化一类等宽线在截面的容量、可用中心线区间、最小束宽和阻挡对象。转角、过孔、不同线宽组合与参考层需要另行核对。提供正确四层几何时可独立量测各层；EPRO 提取仍限已支持的两层归档。

## 分段功率和 CAM 差分

- audit_power_path.py PATHS.json --out REPORT.json。schema 为 easyeda-power-path-input/v1，另给 sourceRevision、paths。每条路径给 id/currentA/copperTempC/stages，有实际预算时加 maxDropMv。各段给 id/kind/ratingA/ratingBasis。trace 用 lengthMm/minimumWidthMm/minCopperUm；viaBank 用 barrelLengthMm/finishedHoleMm/minPlatingUm/viaCount/effectiveViaCount；part 可给 resistanceMilliOhm。把回流计入路径，分支按实际合计电流分别核算。缺失额定或电阻会报告未完成，已知超限可以单独判失败。稳态压降和 I²R 估算需结合实测、保险丝曲线、脉冲和温升。
- compare_cam_revisions.py BEFORE.zip AFTER.zip CAM.json --out REPORT.json。schema 为 easyeda-cam-delta-input/v1，unit 为 mm，frame 为 gerber，members 逐项绑定 id/before/after/mode。冻结铜、钻孔、阻焊可用 bytes；局部实心直线 Gerber 可用 linearGerber，给 allowedRegions 多边形列表和 maxOutsideAreaMm2。结果报告新增、去掉及授权范围外面积与坐标框。先确认共同坐标原点及板向。弧线、混合/清除极性和宏等变更需用支持该格式的工具。把每个受影响或必须保留的成员写入合同，再做轮廓、孔及连通验收。

## 外部路由、原理图与发布做法

1. 只交给外部路由器授权普通网和允许的信号层。保护参考平面、关键支路和已有铜。按本板验证 DSN 网类、网名引号、单位、层映射、线宽和净距。退出路由范围的网保留在待连清单并另行验收。
2. 以截面与焊盘逃线检查筛除结构性堵点，以实际减少的待连分量看进度。区别进程退出、超时、失速和仍在写出的结果。接入 [DSN/SES 开源工具](https://github.com/daishuge/pcb-skill/blob/6e939b6/scripts/routing/README.md) 时先验证 SES 分辨率、保护线路、过孔及规划层，再按实际文件格式决定如何导回。现有 Skill 依赖用户明确可用的路由器与文件往返能力。
3. 保存可复用电路模块时同时保存准确器件、独立引脚/NC、原理图拓扑、封装、布局、关键回路、原验证边界和适用工况。模块位置或接口变化后重新核对回流和网表。对原理图写入采用检查、计划、写入、存后回读各阶段，并保留带证据的基线；回退前核对工程和页的身份。
4. 换后端先拿临时工程查版本、端口、只读能力、写回和保存重开。每轮发布保留真实输入、装配约束、可编辑工程、快照、DRC/CAM 报告、失败反例与人工介入次数。两层比共同布通和返工量；四层比参考铜、关键回路、叠层和装配。测试结论按覆盖范围记录。

参考 [easyeda-agent v1.19.0 求解器](https://github.com/zhoushoujianwork/easyeda-agent/blob/v1.19.0/pkg/pcbsolve/README.md)、[原理图与发布验证用例](https://github.com/zhoushoujianwork/easyeda-agent/blob/v1.19.0/docs/releases/evidence/v1.19.0/test-cases.md)、[daishuge 布局检查](https://github.com/daishuge/pcb-skill/blob/6e939b6/scripts/placement/README.md)、[studio-edul 布局、功率和制造检查](https://github.com/studio-edul/pcb-layout-skill/blob/6292162/README.md)。新增工具复用本 Skill 的几何、读回和 A*，以各项目的限定范围和验收为参照。
