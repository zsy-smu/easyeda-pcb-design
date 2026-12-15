# 从保存源码核对关键引脚和实际走线

用于双层或多层板的显式直线布线。摆放前记录独立设计目标，预留关键通道。首次试布后定位失败，改走或改摆，再用最终保存的 PCB 复测。与[控制板检查](controller-review.md)、[原生快照](official-cli.md#按网查看与改版对照)配合。

## 直接运行

安装[几何依赖](../scripts/requirements-manufacturing.txt)后，在仓库根目录运行下例。输出文件不能已经存在。

```sh
python scripts/check_critical_routes.py assets/examples/critical-source.json assets/examples/critical-rules.json --out ../critical-report.json
```

[示例快照](../assets/examples/critical-source.json)和[示例规则](../assets/examples/critical-rules.json)是刻意简化的合成数据，覆盖四条规则。应读到复位路径 3 mm、换层 0、两网最近同层线边 0.8 mm。把规则副本的 maxMm 改为 2，另存输出再运行应返回 1，失败项为 reset-cap。

## 实际板输入

1. 用官方 CLI 的 `source` 取得带 recordsSha256 的 PCB JSON 回执。核对项目、PCB 和两处已知尺寸。规则最外层写 `schema: easyeda-critical-routes/v1`、`project`、`pcb`、`sourceUnit`（mil 或 mm）、非空 `rules`。不同工程分别绑定目标身份，禁止为复用旧报告替换来源标识。
2. 每条规则明确 `id`、`basis`、`kind`、`net`。依据来自设计约束、准确手册或标明用途的比较实验。先用实物脚号列出供电、保护前后、散热焊盘、复位、时钟、两路终端和检测口。没有依据的数值不写成合格线。示例数值不能照搬到生产工程。
3. 工程原点、角度方向和真实焊盘中心从已核对的封装取得。不要用最近的走线端点倒推焊盘。根据原生坐标复核报告中的两端坐标。在各次改动中保持可比的规则，若位置不随封装刚体变换则先重新适配。

| kind | 另需提供的字段 | 检查结果和适用范围 |
|---|---|---|
| pins | pins 为位号.脚号数组，exclusive 为布尔 | 核实 PAD_NET。true 要求该网全部编号脚恰好与清单相同，适合独立跳帽中间网。false 允许其他脚，适合共用电源。分别核对每条网络。 |
| path | start、end 各写 pin、footprint 库标识及 offsetMm 两数，另写 maxMm、maxChanges | 仅顶面正交器件。相对偏移取器件原点到脚中心在 0° 下的向量，按原生角度逆时针转换。核对脚网和封装后沿同网导线中心线求最短路径，等长取较少换层。分别比较该路径的长度、换层次数。 |
| spacing | otherNet、minMm | 同层两网所有显式导线中心线的最短距离减两线半宽，返回最近线段 ID 及图层。无可比较同层线段时需复核，不能当作间距无限。 |
| layers | allowed 为活跃铜层 ID 数组，maxVias 为非负整数 | 汇总整网各层显式线长和 NORMAL 过孔，任何分支超出限制均不通过。原生 ID 2 是底层。层 ID 数值顺序不能代替叠层。 |

图中按层分别拆分相交直线和 T 形节点。只有同网普通通孔中心落在线上时才跨层。坐标按 0.00001 mm 取整以吸收序列化误差，临界间距需结合源精度复核。结果不计孔壁长度、焊盘扩散、铜区、实物回流和耦合。不能把叠在不同层的线当作连通。电源面、通孔焊盘或焊盘边缘接入等会导致查不到中心线路径，须转用相应的实体铜或原生核对，不能直接判定断网。

脚号重复对应多个物理焊盘、底面或非正交的 path 端点、已识别的铜层弧线等超范围输入会被拒绝。脚网检查不解析器件内部导通、方向、料值或跳帽状态。缺脚、错网、路径缺失、整网缺线和超限返回 1。范围内全部规则满足返回 0。输入错误、不支持、输出已存在或缺几何依赖返回 2。读取输出里的 checks、来源哈希、规则哈希及 fixedFillCounts。该工具不写入编辑器。

## 固定铜提醒

同一工程、同一 PCB 可用 `inspect_pcb_snapshot.py AFTER.json --source-unit mil --before BEFORE.json --out DIFF.json`。单位按实际值替换。存在固定铜区且孔、封装、器件位姿、脚网或层叠记录发生相关变化时，查看 fixedFillReview 中的层和触发对象。即使 FILL 也有改动仍需检查。保守提醒可能包含无孔贴片件。不同副本不能混用该对照，需分别提取和比较。没有提醒也不证明铜皮避让合格。
