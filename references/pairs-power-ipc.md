# 去耦微调、差分对和直流复核

## 调用顺序

按变更选入口。先核对当前工程身份、坐标单位、工艺、网类和数据来源。各脚本只读输入，最后加 `--out 新报告.json`。退出 0 表示本项通过、生成候选或保留原位，1 表示阻塞、超限或待核，2 表示输入无效或不支持。查看具体状态和输入 SHA-256，旧报告不能当成本次回执。可运行的最小输入见 [回归样例](../tests/test_design_studies.py)。几何工具用 Shapely 2，网表与直流工具只用标准库。

- 电源预算先查最低输入、最高输入、空载和并发负载。只算有数据的工况。关键参数缺失时保留未知项，不套用样板额定值。
- 摆放时先锁机械与接口。去耦同时看芯片引脚、供电入口、回流和元件包络。优先为差分对留下同面且参考连续的通道，再排普通网。选中某条候选后，把两根线同时作为障碍交给后续搜索，不能让普通网重走其中一根。
- 导出后从实际文件复测。逻辑、实铜、钻孔、叠层、线长、线距、参考面分开记录。需要写板时按已有授权在副本上做，重铺、保存、重开、复核实际改动和原生 DRC。只看 356A 无法定版。

## 去耦的三个连接

`python scripts/refine_bypass.py BOARD.json JOB.json --out OUT.json` 使用已有双层或四层外层几何，保留 placements、对象 ID、钻孔和原走线。v1 只做单颗已布去耦电容的同面平移。任务 schema 为 `easyeda-bypass-refine/v1`，带 sourceRevision、pcbUuid、move（元件 ID）、ref、railNet、returnNet。pin、feed、return 分别从电源焊盘到 IC 引脚、同一焊盘到电源过孔、地焊盘到地过孔。每项为 `{"pad":"焊盘ID","anchor":"固定对象ID","replace":["靠近电容的线ID","靠近锚点的线ID"]}`。逐段连续、同宽，进入固定端的原落点须在焊盘内且距中心不超过 0.00025 mm。遇同网分叉、铺铜并入或变线宽改做人工复核。

明确 stepMm、radiusMm、edgeMm、clearanceMm、holeToPadMm、maxReturnMm、maxExtraBends、bodyGapMm、bodySizeMm（当前板坐标轴向的居中宽高）、keepouts（坐标多边形列表，包含相邻本体与操作空间）。空列表只适合初筛。保持原孔、线宽与锚点，三个连接均不得加长，总长须减少。候选与原位都查局部间距。RETAINED 只说明当前搜索范围内没有接受的改动。多个候选不能盲目叠加。看弯折数、邻近信号、实际装配及内层回流，缩短中心线不能证明环路电感下降。

holeToPadMm 量的是孔边到贴片焊盘，不能代替铜环边距。若要求与同网圆形孔环保持间隔，可将孔环宽度（过孔铜外径减孔径后的一半）加上所需间隔作为孔边约束，多个孔取保守上界或逐孔核查。再查阻焊扩展、盖油和装配要求。切忌套用别的板的试验间距。

## 成对布线

`python scripts/plan_pair_channel.py BOARD.json JOB.json --out OUT.json`。两个独立网络、各两个未布同面 SMD 焊盘，两端各自成排且极性顺序一致。输入 `easyeda-epro-geometry/v1`、`easyeda-four-layer-outer-geometry/v1` 或明确标注的单面投影 `easyeda-pair-window/v1`。最后一种仅含 copperLayers=[1] 或 [2] 和当前面的 board、copper、holes，不能据此确认回流。保留障碍物，切段试验列出删去的铜。分支、多层换线、跨器件总通道另审。

任务 schema 为 `easyeda-pair-channel/v1`。paths 是 [[正起点ID,正终点ID],[负起点ID,负终点ID]]。提供 layer、axis（推进轴 x 或 y）、widthMm、gapMm（边距）、clearanceMm、edgeMm、maxSkewMm、minCoupledStraightMm、exitLengthsMm（每端候选直出长度列表）、samples（每种组合下的变道样本数）、keepouts。四层必须提供 reference，如 `{"net":"GND","marginMm":0.1}`，按实际相邻内层面及孔洞内缩检查，其他模式 reference 为 null。数值限于示意。先计算对称收束和 45° 平行偏移，再逐线检查障碍和参考。报告的直段重叠含焊盘区，不代表实际耦合率。无解返回 BLOCKED，不输出半对线。绝不能凭几何间距宣布阻抗合格。

## 电源工况

`python scripts/study_power_dc.py JOB.json --out OUT.json`。schema 为 `easyeda-dc-study/v1`。cases 中每个工况独立提交 name、basis（参数出处）、sourceV、maxInputA、series（上游供线、回线、保险或开关等，各含 name、ohm）、stage 和 loads。每个负载给 name、ohm（该支路单独的去回电阻）、amp、minV、maxV、maxA。共用电阻只算一次。

stage 指定 kind 和 minInV、maxInV。direct 代表直通。linear 另给 setV、dropoutV、iqA。regulated 用 setV、efficiency（0 至 1 的非零小数）、iqA，效率不含另计的静态电流。共享输入电阻 R，求高压支工作点 V，满足 V²−(Vs−R·Iq)V+R·Pout/η=0。无正裕量、掉压和越限均报告失败。正向恒流负载与定效率只是静态近似。对可求解工况另给可保存的数字化 .op 网表 spiceDeck，无外部执行。不能由此判断启动、反灌、负载瞬态、环路稳定、结温或短路安全。

## 导出独立复核

`python scripts/audit_ipc356.py SPEC.json BOARD.356a --out OUT.json`。SPEC 使用独立设计网表的 nets（网名到 ref.pin 列表）、noConnect（明确未连接脚列表）、可选 parts（每项含 ref）和 physicalCounts（重点脚名到预期实物焊盘数）。支持已观察到的嘉立创 CUST 0 英制 IPC-D-356A 子集，317、327、378 和 078。保留替代脚号、同号多焊盘、别名、拆网、并网及 NC 变化。只有整组成员完全相同才把异名列为重命名。人工检查重命名是否破坏网类约束。逻辑集合不能证明重复焊盘的实物数量和铜连通性，另核封装和制造文件。

`python scripts/review_pair_paths.py SPEC.json BOARD.356a JOB.json --out OUT.json`。先验证引脚，再对每个插向按有序端点还原单层树状走线。JOB 的 stack 给 layers、editorLayers（目标与实际铜层 ID 顺序）、target、editor（交错排列的 [层名,毫米厚度] 列表）、toleranceMm。逐项比较，不用总厚代替介质厚度。pairs 中逐项指定 name、nets、ipcLayer（从 1 起的物理层序）、widthMm、widthToleranceMm、maxSkewMm、可选 minEdgeGapMm、measure 和 variants。每个插向值为两条依次经过的脚名列表。应覆盖所有同网焊盘，不能漏掉反插路径。center 量焊盘中心路径，outsidePads 扣除估算的焊盘内长度。坐标量化为 0.00254 mm，近限值须用原生精度重测。超限 FAIL，叠层差异 HOLD，二者并存仍保留明细。没有给间距下限时仅测量。参考层、过孔桶长、阻抗、时序分别复核，需板厂确认的目标叠层与下单选项留证。

`python scripts/check_ipc_constraints.py SPEC.json BOARD.356a RULES.json --out OUT.json`。把原理图、设计备注或数据手册中明确的开关节点、线宽和层限制转换为独立规则。RULES 示例为 `{"schema":"easyeda-ipc-constraints/v1","copperLayers":4,"nets":{"SW":{"basis":"设计注明仅顶层且禁孔","allowedLayers":[1],"maxVias":0,"nominalWidthMm":1.016}}}`。物理层号从 1 开始。maxVias 与 allowedLayers 分别限制过孔和线段层。minWidthMm 是逐段硬下限，nominalWidthMm 只在窄于标称时提示复核。缺少线段时不能用空记录证明合规，涉及铜皮和并联分流时另查实铜。不得仅因局部存在细线认定温升超限。

## 依据与复验

独立实现。参考 [EasyBoard 固定版本](https://github.com/gjjjjjjjjjy/easyboard/tree/87c1af1480586c19d7d86e13b8f33b31274b80f9) 的功能分区、差分布线、直流模型和发版核对思路。对照 [四层 USB Hub](https://github.com/gjjjjjjjjjy/easyboard/tree/87c1af1480586c19d7d86e13b8f33b31274b80f9/docs/showcase/demo6-usb2-hub-4l) 的 spec.json、356A、impedance.json 和仿真记录。样板几何与限值不作为新板默认参数。运行 `python -m unittest discover -s tests -p "test_design_studies.py"`，再按[回归手册](regression-tool.md)执行全量回归。
