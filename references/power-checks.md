# 可调电源的三项离线检查

设计流程与案例见[竞赛电源板](buck-power.md)。这三个工具只读输入，写入独立报告并记录输入 SHA-256。报告路径必须是新文件。退出码 0 为本项 PASS，1 为 FAIL 或 HOLD，2 为输入、依赖或格式不受支持。遇到 HOLD 需查偏差敏感的铜段，不能当通过。不要把其他板的门限、窗口、孔位或位号当默认。

## 过压关断、恢复与分压偏置

```sh
python scripts/check_ovlo.py assets/examples/buck-ovlo.json --out reports/ovlo.json
```

[完整可运行输入](../assets/examples/buck-ovlo.json)只需 Python 标准库。模型为被监测电源 Vs 通过 Ru 到 OVLO，Rd 到地，可选 Rb 到独立偏置 Vb。引脚电流 I 正向流入 IC。电阻用 Ω，容差 `tolerancePct` 填百分数，0.1 指 ±0.1%。电压用 V。用当前原理图和实际订货值分别核对分支、引脚与参考地。工具不从网名推断电路。

- `Vs(th) = Vth × (1 + Ru/Rd + Ru/Rb) − Vb × Ru/Rb + I × Ru`。普通双电阻分压将 `bias` 设为 null，删除含 Rb 的项。随输入变化的独立偏置用实际低/典型/高电压，`shunt` 设为 null。偏置和 Vs 同源、共用 UVLO 梯形网络、有正反馈、开关反灌或存在显著地偏差时，应列完整节点方程。禁止把本模型的结果当作这些电路的验收。
- `riseV`、`fallV`、`voltageV` 均为最小/典型/最大，`leakageAbsUA` 取绝对值上界。`modelSenseV` 声明所核算全范围，`operatingSenseV` 是正常范围，`recoverAtV` 是希望已恢复的电压，`latestTripV` 是最迟静态关断点。全部以实际被监测节点为准。`allowedPinV` 为采用的引脚工作或漏电规格适用范围，另核绝对最大额定值。各项要求正余量，贴边也报错。极限独立枚举，典型值只作参照。
- 若偏置为单独的并联基准，声明 `feedV`、限流电阻、`allowedMA`。核算 `Iz=(Vfeed−Vb)/Rfeed−(Vb−Vpin)/Rb`，无其他负载。低压不能维持基准或高压超流时，报告的门限只是假设性结果。温漂与偏差先折入输入范围。若存在表头等其他负载需另算。没有启用并联基准模型时输出 `shuntMA=null`，不证明偏置源合格。
- 示例计算分别得到约 9.35–9.90 V 关断、8.28–8.81 V 恢复。若将分压器改回 100 kΩ、11.3 kΩ、402 kΩ 且偏置改为 10–14 V，最坏的恢复余量转负。工具只做稳态计算，额外评估启动先后、关断延迟、瞬态峰值、重试和单点失效。

## 实铜输入与适用范围

```sh
python scripts/check_power_copper.py EXPORT.zip EXPECTED.json POWER.json --out reports/power.json
python scripts/check_return_branch.py EXPORT.zip EXPECTED.json RETURN.json --out reports/return.json
```

这两项需 Shapely 2.x。`EXPECTED.json` 采用[双层实铜合同](copper-tool.md)，要求明确 `expectedPadCount`、独立物理焊盘和全部钻孔分类，坐标为 Gerber 毫米。先在有孔的铜上核焊盘覆盖、NC、断网和短路，再做专项。基础不通过时先处理 `invalidBaseline`。只接受双层通孔板，禁止删内层冒充双层。更换版本要重出铜层与孔图，并复核坐标和需求。另保留原生 DRC 与重开检查。

`screenToleranceMm` 填 0 走严格直线渲染。对于部分专业版重铺文件，可显式设 ≥0.005 mm 开启**近似筛查**。只额外接收圆光圈非区域圆弧笔画及可按面积守恒拆开的回折环。报告注明数量。弧线用已有解析器离散，环修复面积差须不超过 1e−7 mm²。仍拒绝区域圆弧、宏、清除极性、未分类孔等。原有 `check_copper_connectivity.py` 默认拒绝的对象保持拒绝。近似筛查不能替代严格渲染或 CAM 复核。

筛查分别用原铜、同量腐蚀和膨胀后的铜检查，孔径不变。名义铜必须满足原焊盘覆盖合同，偏移场景只检查仍接触每个焊盘及分组、专项条件。名义通过但偏移结果不同标 HOLD。这个扰动用于寻找脆弱几何，不能解释为板厂公差、圆弧误差上界或工艺保证。检查脚本使用的每个限值必须有设计依据，示例仅用于展示格式。

### SW 与散热铜

[POWER 示例](../assets/examples/buck-power.json)。`switch` 可为 null，`thermal` 可为空数组，至少选一项。

- 以实际连到指定网焊盘的铜为准。SW 面积是两面钻后面积之和。`maxBarrels` 限制与该网接触的金属化孔数，包含元件孔。`maxUncoveredMm2` 限制指定 `face` 的 SW 在另一面缺少指定参考铜的面积，仅适用于明确要求覆盖的板。`minXYGapMm` 在两面合并投影上测最短距离，交叠即为 0。地网连通不能说明实际回流集中度。用手册决定是否需要局部禁铜、连续地参考或更细的耦合分析。
- 逐网声明各自 `windowMm=[xmin,ymin,xmax,ymax]`、`minAreaMm2=[顶,底]` 和最少通孔数。仅计完整落在窗口内、避开焊盘投影、两面孔沿均有该网铜的圆形金属化孔候选。元件孔、未接上的另一面浮铜、仅一面有环和窗外铜不能凑数。候选还需与原生 via 清单互证。面积不证明散热路径畅通，仍需查窄颈、孔壁镀层和热环境。

### 单点回流

[RETURN 示例](../assets/examples/buck-return.json)。从预期电路列出地网和每条局部支路的全部物理焊盘。每项只动一个位置，下一项重新从完整原铜开始。

- `viaMm=[x,y]` 选中唯一镀孔中心，模拟去除该孔的跨层导通，保留孔洞和两面铜。`layer` + `cutMm=[xmin,ymin,xmax,ymax]` 模拟在该层剪断一条铜颈。矩形须横跨单条铜、只穿过一对相对边，避开焊盘和所有孔。切错位置或用大框一次切断多路无法作为证据。
- 每个试验后目标网应恰好分成 `localPads` 与其全体补集，其他网络仍连通。误接到另一面、意外过孔、局部组夹入负载地、原本就断开均不可通过。多级回路分别检查汇合孔、支路孔和细颈。还需核这些连接是否确实位于指定星点附近。未带独立焊盘的枝节、并行电流分配和电磁性能不在分组证明内。
- 两个 CAM 示例需要对应版次的实物焊盘合同和制造 ZIP。公开仓库不附私人板档。用 `python tests/test_power_copper.py` 可在合成制造文件上重现错接、间隙敏感、悬空散热铜等反例。
