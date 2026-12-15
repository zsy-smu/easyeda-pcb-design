# 双层普通信号共享通道试布

适合两个到十二个明确的普通网络，每网一对实体焊盘。初次试布先用[顺序试布](local-routing.md#一组普通连接顺序试布)。如果先走的线占据走廊中间，换序也失败，或要比较共同让位的选择，就用本工具。始终保留基线。新工具可能消耗更多搜索节点，也可能找不到顺序方案已有的解。

## 先核对输入

- 只用铜层为 `[1,2]`、单位为 mm 的 `easyeda-epro-geometry/v1`。指定 `pcbUuid` 与 `sourceRevision`。若快照过期、散列不一致或只含焊盘，限离线试验。真实改板前从目标工程重新导出完整铜、孔和禁布，并复核板框。内层不可丢掉后冒充双层。
- 按网表与设计要求确定受保护网，先固定连接器、机械空间、电源与回流。差分、阻抗、时序、隔离、高电流和开关回路等需要专项规划的线路不能按本工具的普通两点连接验收。调用者负责分类。未建模的特殊规则应停下核实。
- 从已有 `GROUP.json` 复制到新文件，沿用 `sourceRevision`、`connections` 和 `rules`。每条连接仅含 `id/net/fromPadId/toPadId/width`。多脚网指定一对只覆盖这一段。按以下字段调整请求。

| 字段 | 写法 |
| --- | --- |
| schema | `easyeda-negotiated-routing-input/v1` |
| pcbUuid | 与该几何文件完全相同 |
| protectedNets | 显式填写不能参与试布的网络名数组。确认没有才填空数组 |
| maxAttempts / maxExpandedTotal | 全批试布次数 1–256，以及全批搜索节点 1–2000000。失败和重试都计入 |
| maxViasPerConnection | 每条最多新打 0–32 个过孔。为 0 时 `rules.allowVias` 必须为 false，正数时为 true |
| viaProbeCost | 可选。允许换层时，填写小于 `rules.viaCost` 的正数，单位为等价线长 mm。未提供就关闭额外试探 |
| reserveMarginMm | 可选非负额外余量，默认 0。只增大异网、板边、非金属孔、钻孔到贴片、孔间及禁布间距。依实际精度与设计目标确定 |

`rules` 必填 `clearanceByNet`（所有网络，含存在的 NC）、`grid`、`edgeClearance`、`viaDiameter`、`viaHole`、`viaCost`、`viaDrillToSmdClearance`、`viaHoleToHoleClearance`、`npthClearance`、`allowVias`、`maxExpanded`（单次最多 200000 节点）与 `keepouts`（明确的双面禁布数组）。另可设 `maxGridNodes`（上限 5000000）、`gridHeuristic`、`preferSimple45`。其余字段拒绝执行。每个被动保留的旧焊盘、铜形、孔都须有独立 ID。

```powershell
python scripts/plan_negotiated_routes.py GEOMETRY.json REQUEST.json --out NEW_REPORT.json
```

## 如何判读

1. 先独立走各条线，再按同面线段、过孔盘与孔壁间距构造冲突图。优先处理冲突多、单面端点多、路径长的网络对。尝试让其中一方绕开其余全部候选。以网名稳定排序，变动连接数组顺序不应改变几何结果，报告仍按输入顺序返回各连接。双方原代价搜索都失败时，才在授权范围内试较低的换层搜索代价。每次实际尝试见 `attempts`，用原代价计算 `nominalCost`。
2. 若仍有平行冲突，沿重合区段放入临时障碍，把缺少的间距分摊到两侧。先走一条，去掉临时障碍后，让另一条避让第一条的实际铜与孔。只接受冲突对减少的修改。不会删除已有铜、挪器件或调小线宽。属于有界启发式搜索，无法穷举多条线同时挪动的所有解。
3. 退出 0 的 `CANDIDATE` 才有全组候选。输出沿用 `easyeda-joint-route-report/v1`，标记 `algorithm=negotiated/v1`。重新核对原铜、实际折线和过孔，见 `metrics.tightest` 的网络、层、目标 ID、实际间距、含附加量的要求及剩余余量。`primitive` 从 0 开始，依次为该网各线段和过孔。应将最小余量与目标 EDA 和制造输出的实际精度对照。余量不足时换出口、调布局或增加搜索余量并复验。
4. 退出 1 的 `INCOMPLETE` 或 `BLOCKED` 均无可交付路线。对照 `conflicts` 与 `attempts` 判断预算、通道及过孔上限。搜索失败不能证明物理无解。退出 2 检查输入或输出路径。
5. 任何工程写回都另按[官方 CLI 工作流](official-cli.md)确认目标与授权。重新读取实际焊盘、线、孔和未连网络，重建铺铜，检查参考地、机械间隙、制造输出及原生 DRC。总线更短或连通率更高都不能覆盖这些要求。
