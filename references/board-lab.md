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

## 四层外层试布

在 `check_reference_projection.py PROJECT.epro CAM.zip SETTINGS.json --out projection.json` 后附加 `--geometry-out four.json`。源文件与 CAM 必须是同版。仅支持物理顺序 1、15、16、2 和已覆盖的记录。内层用受支持的源填充与成品铜交集，再扣去异网几何及孔。封装多层圆形填充按全层障碍处理，特殊多边形焊盘只作固定障碍。报告 REVIEW 时先审查风险，导出仅供离线比较。

- 试布请求增加 `"reference":{"net":"GND","marginMm":0.1}`（仅示例）。该网应受保护。设置 `allowVias=false`、`maxViasPerConnection=0`，移除 `viaProbeCost`。路径按半线宽和余量收缩后的相邻参考区搜索，每个网只走一个外层，不自动钻穿内层，不跨面借道通孔。
- 可在投影检查设置中增加正数 `stitchMaxMm`。仅当两面相邻参考网相同、钻孔唯一匹配且环带与两层参考铜均有面积重合时记录附近回流孔候选。结果并不证明镀通或参考面全局连通。参考网不同需按真实层叠检查回流路径，不能靠最近的地过孔消除。原理见 [TI 布局指南](https://www.ti.com/lit/an/spraar7j/spraar7j.pdf)。

## 多器件布局

`python scripts/anneal_board_placement.py board.json placement.json --out poses.json` 只处理未走线的双层板。输入字段见 `tests/test_board_lab.py`。按 componentId 提供全部 `components`，每项填写绝对原点 origin、绝对本体矩形 body、所在面 layers、明确锁定状态 locked。仅把授权的单面贴片件加入 movable，逐项给出绝对区域 bounds、相对转角 angles（含 0，限直角）和步距 pitch。矩形为 [左,下,右,上]。把插拔与工具空间纳入 keepouts 或本体包络。原始固定件之间的冲突另审查。

`routing` 采用上节双层请求。明确 `deferredNets` 表示允许移动焊盘、后续单独布线的网，不得挪用受保护网络。填写 `bodyGapMm, keepouts, limits, seed, iterations, shortlist, cellMm, congestionWeight`。limits 每项为焊盘 ID 对 a、b 和最大直线距离 maxMm。检查参考坐标、机械间距和距离限制后，退火比较半周长与公共网格占用，再对初态和不同的备选布局实际试布。按完成度和实际代价选择。移动记录与其 plan 必须一起审阅，禁止把走线套在原坐标上。

## 电源去回路径

`python scripts/review_power_geometry.py board.json power.json --out power-review.json`。支持双层几何，按芯片手册和引脚功能指定每一个换流或去耦回路。见 [ADI AN-136](https://www.analog.com/en/resources/app-notes/an-136.html)。以下 ID 应换成实际物理焊盘，限值需有可追溯依据。

```json
{"schema":"easyeda-power-geometry-input/v1","pcbUuid":"board","sourceRevision":"demo",
 "loops":[{"id":"input","supply":["Cin+","VIN"],"return":["PGND","Cin-"],
 "maxSpanMm":null,"maxHullMm2":null,"maxLayerChanges":null,"minTrackMm":null,"minCorridorMm":null}],
 "separations":[{"aggressor":"SW","sensitive":"FB","minMm":null,"includeOpposite":true}]}
```

检查两条同网路径，优先少换层，列出见证对象和显式窄线。异面间距为平面投影。焊盘凸包面积只衡量端点分布。可选 minCorridorMm 按给定直径，在扣孔后的同面铜区内收缩半径并检查是否有连续区域触及两端焊盘。适合筛查细颈，保守近似会把等宽临界情形列入复核。换层、焊盘本身过窄也可能导致找不到同面通道，不能据此判定断路。缺参数保留 null 并标为 REVIEW。结合数据手册、实际负载、铜厚、压降、热与纹波测量另行评估。
