# 布线、实铜、三维和装配专项检查

遇到对应任务就用相关一节。已有工程先保留原件，离线候选不自动写入。新设计先查电路和机械，再保留关键通道，最后核对保存后的实物几何与制造文件。所有命令在技能目录运行，用项目 Python 调 scripts 下同名脚本，末尾加 `--out 新报告.json`。工具绑定输入 SHA-256，拒绝覆盖。0 表示本项 PASS、CANDIDATE 或 RETAINED，1 表示 FAIL、HOLD 或 BLOCKED，2 表示数据无效或不支持。报告中的 scope 限定结论。

输入优先使用 [原生几何](native-geometry.md) 的 mm 快照。双层用 easyeda-epro-geometry/v1，四层用 easyeda-four-layer-outer-geometry/v1，外层 1、2，内层 15、16。必须核对物理叠层与重铺后的有效铜，缺弧线、孔、挖空或跨层信息时列出缺项。路由用 Shapely 2，DC 还用 NumPy，三维精确体积用 NumPy 和 manifold3d。最小输入见 [路由和电源算例](../tests/test_specialist_routes.py) 与 [装配和审图算例](../tests/test_specialist_checks.py)。字段必须来自当前项目、工厂或有标注的试验工况。

## 布局与路由

1. 先锁连接器及机械禁布区。选择 [旁路三锚点](pairs-power-ipc.md) 试摆时，给 `refine_bypass.py board.json job.json` 增加 access，指定相邻固定 padIds、出线 widthMm、reachMm、统计窗口 radiusMm、允许占用率增量 maxOccupancyIncrease 及单位占用惩罚 congestionPenaltyMm。保留每脚原有八向直线出口，在引脚、供电、回流各段不增长的候选中比较总长与拥塞。原来就没有可用出口的脚仍需实际试布，同网铜不挡探测，出线数不代表全程连通。
2. BGA 先跑 `plan_ball_escape.py board.json job.json`，选择同面 padIds。按实际矩形等距阵列半节距 halfPitchMm、线宽、孔径、盘径、环宽和间距搜索四个斜向狗骨。先处理可选出口最少的焊盘。未全数分配不输出半套。只生成到通孔的扇出，过孔还需核对内层反焊盘、参考切口和后续走廊。不得据此批准盘中孔。
3. 两端差分用 plan_pair_channel。三到十二个对齐站点用 `plan_pair_chain.py board.json job.json`，沿用两端参数，schema 改为 easyeda-pair-chain/v1，paths 两行分别列 P、N 各自的有序焊盘 ID。两网必须没有别的支路或旧线。单面窗口必须标出投影缺项。全长复查间隙、偏斜；分叉、换层、AC 耦合器件跨网分开做拓扑审查。局部搜索失败只表示这批候选没通过。
4. 总线先跑 `plan_bus_bundle.py board.json job.json`。同面平行两排同序焊盘，沿 x 或 y 正方向，按横向坐标递增给 paths。offsetsMm 枚举平移绕障，整段按束宽预留。对较短支路用最多八个 45° 梯形补偿。plateauMm、maxAmplitudeMm、gapMm、maxSkewMm 按时序和串扰约束指定。全束通过才把 reservedPolygon 作为后续普通网禁布区并保留与边缘的间距。其他组的过孔、轨迹也要加入后续障碍。不能把几何等长当作延时匹配。
5. 写回后重新铺铜、保存并重读，做网表、原生 DRC、未连和实铜检查。用 `grade_saved_routes.py board.json job.json` 按各网 lengthMm、vias、bends、acute、non45 的项目上限对照。精确端点相接的两段才计转角，分叉另查。native 取相同 pcbUuid 和 sourceRevision 的实查计数和证据位置，缺失写 null，禁止补零。警告留待解释，不依赖加权总分掩盖违规。

## 原理图与电源

- `audit_pin_intent.py netlist.json job.json` 读取原生 pinInfoMap 或 [规范网表](../scripts/compare_netlists.py)，按手册逐脚写 pins，NC 写 null 且须有明确标志。列出 rails、grounds、互斥驱动 exclusiveOutputs、应相互隔离的 isolatedPins。双电阻反馈取样分压在 dividers 声明 FB、上臂、下臂、目标和 EN 驱动来源。仅适用 Vout = Vref × (1 + R上/R下) 的稳压器。开漏总线、内部上拉、专用拓扑另查。阻值和容差独立核 BOM。
- `solve_copper_dc.py board.json job.json` 对重铺后的一个网络做直流估算。指定 sourcePad、各负载 loadsA、每层 copperUm、rhoOhmM、stepMm 与 basis。viaSegments 逐个钻孔 ID 列出 land、实际接通层 layers 和相邻接通层之间的电阻 mOhm。电阻用实测或按镀层截面积与跨距推算并列依据。缺铜厚、镀层或电流不可给出实板压降。回流须独立分析。
- 网格以材料内的中心点组成，检查每条连边不跨空槽。四邻域方格电导为厚度除电阻率，焊盘和孔环各视为等势区。输出端口压降、损耗、各过孔分段有向电流与每层各轴峰值位置。至少将步长减半复算，比较误差、孤岛、最窄连接和热点位置，不能靠粗网格断定断路、载流或温升。当前限 20 万金属单元，超限换求解器或按有依据的边界条件建子问题。

## 机械、制造与装配

- `audit_obj_clearance.py export.obj job.json` 也接收单 OBJ 的 ZIP。使用原生三角面导出，确认 mmPerUnit，按 o、g 或 islands 分组，mapping 映射到位号，expectedRefs 来自独立装配清单，含外壳等检查对象。未知分组可先用空 mapping 读 boxesMm，再按实体核对。按坐标焊接的 islands 可能合并接触件。包围盒仅筛选，闭合网格用实体相交体积复核。模型缺失、网格不闭合、缺引擎或间隙可疑时人工复查。另查线束、插拔行程、螺钉工具和允许接触。
- `audit_mask_vias.py --gerber board.json job.json top.gts bottom.gbs` 对同原点毫米 C/R/O 正片闪孔和支持的直线区域直接检查，复杂文件改用经复核的逐开窗 openings，去除 --gerber 和两个文件名。分别检查两面阻焊扩展、桥宽、孔边距、露孔、钻孔到焊盘。异形、连窗、阻焊定义焊盘单独复核。只有板版本、钻孔、焊盘、网络、filled-capped 工艺、依据和批准记录全部对应时才能豁免该对。日志须核对真实批准文件。
- `audit_cpl_sourcing.py board.json job.json cpl.csv` 将贴片表转换为 UTF-8 的 Ref,Side,Xmm,Ymm,Rotation,MPN 六列，Side 为 Top/Bottom，板坐标逆时针。按厂商零度图定义 localPinsMm、pin1 和 zeroCorrectionDeg，底面 bottomMirror 用 x 或 y 表示先取反对应坐标，none 表示已换算。校准原点后复投所有编号焊盘，DNP 和非贴装器件逐项列 excluded。更换 MPN 需在 alternates 列出 package、pinMap、ratings、function、lifecycle、supply、approval 的证据。脚本只查证据项是否齐全，仍要人工核对手册、包装方向、料盘和实际库存。

## 复测和出处

公开样板的固定入口为 [双层基准清单](../assets/specialist-suite.json)。把清单复制到独立复测目录，与 assets/board-corpus.json 指定哈希的 ads1015.brd 和 stm32.brd 放在同一级。运行 `python scripts/benchmark_specialists.py 复测目录/specialist-suite.json --out 新报告.json`。新增四层任务时，给 cases 添加 kind 为 chain 或 bypass 的条目，指定同目录下 board 和 job 的文件名及 sha256 表，max 分别包含 longestMm、skewMm 或 totalMm、lostExits、occupancy。先固定输入和对照值，复跑时不反向修改上限。HOLD 需分析取舍；已调过的样板只能用于回归。

新增规则同时运行正例与错层、短路、断铜、镜像、缺证据等反例。使用 [固定任务复测](../scripts/benchmark_specialists.py) 对照同一输入哈希、同一搜索预算下的长度、过孔、拥塞与失败情况。双层案例采用 assets/board-corpus.json 的 ads1015 和 stm32 原始 BRD，四层案例由项目保留离线几何和任务输入，合成阵列仅检查算法行为。样板子集不能代表整板成功率。

以下项目提供方法参考，按本技能数据格式独立实现，未加载其可执行代码。

- [drandyhaas/KiCadRoutingTools](https://github.com/drandyhaas/KiCadRoutingTools/tree/92fc265919397a21f221d9e5e933057e96277ea0) · 有序差分、总线、逃线与去耦约束
- [staystrongluo-eng/lceda-layout-skill](https://github.com/staystrongluo-eng/lceda-layout-skill/tree/8ae211422cc296a98d94315be5f0fe1424819390) · 盘中孔与布线量化检查
- [hminhphi/kicad-pcb-workflow](https://github.com/hminhphi/kicad-pcb-workflow/tree/7d457ccd2f8246f9cb9e9ef71db79e9de0bae45d) · 实铜离散和过孔电阻
- [easyeda/easyeda-eprj3-skill](https://github.com/easyeda/easyeda-eprj3-skill/tree/93c2598e19ca433f833a32ad727aaaf3543c37ac) · 三维导出与碰撞筛选
- [easyeda/easyeda-schematic-review-skill](https://github.com/easyeda/easyeda-schematic-review-skill/tree/e025efc9dae1bd7018b4184426a0ee234ba2f811) · 原理图规则检查
- [daishuge/pcb-skill](https://github.com/daishuge/pcb-skill/tree/f94a2e9453aee1442a2965805b3e8f33a91c6a04) · 阻焊和机械制造检查
- [Keitark/pcba-design-skills](https://github.com/Keitark/pcba-design-skills/tree/d41e9996f052016727403236cf0f7476f8f23a1b) · CPL 方向与替代料证据
