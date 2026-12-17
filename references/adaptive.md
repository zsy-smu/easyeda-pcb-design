# 功能布局、拥堵绕行与公开板复现

## 怎样使用

布局重排时结合 [位置筛选与原方案对照](board-lab.md#多器件布局)。公开板复现可用 `--hide-placement 421 --site-budget 4096 --preserve-baseline`。分别保留原池和额外试布的次数。固定布局试布先保留默认结果，失败时可在相同输入上独立试 `--two-layer-strategy pin-first` 或 `--two-layer-strategy pin-pair`。同一组同时试多个选项应披露合计成本。复用同一批公开板调过参数后必须标作复测。

未完成报告中的 `possiblePadContacts` 最多检查 4096 对同器件同网的通孔焊盘并返回 64 对待核对位置。按模型内接圆，在板内扣孔和禁区后检查公共铜。只显示线索，`modelDiscMm` 不能直接替代经封装图纸确认的 `innerDiscMm`。先核对原始圆形或长圆焊盘、孔金属化与板边工艺，再按下文单列显式接触实验。缺少依据时保留未完成状态。

有本体尺寸和约束时，在 [布局请求](board-lab.md) 中加入功能组和插头通道。先固定接口、定位件和禁区，优先确定关键电容和采样对的位置，再移动经授权的普通贴片器件。需要的通道宽度、最大距离和层叠来自图纸或用户。缺少依据时列为待查，不把样板的试验参数套到产品。

```json
{
  "functionalGroups": [
    {"role":"decoupling","anchor":"U1.7","members":["C3.1"],"maxMm":3.0,"weight":2.0}
  ],
  "portAccess": [{"componentId":"J1","side":"right","marginMm":2.0}]
}
```

以上为字段示例。锚点与成员必须是不同器件的实际焊盘 ID。支持 decoupling、feedback、filter、bus 和 local，角色用于记录设计意图。每个成员都必须满足平面直线距离上限。加权距离同时参与粗选和实际走线排名。固定锚点会先裁掉超界位置。必要时分别约束供电和地端，复核回路面积、地过孔和实际走线。不要靠角色名称推断电容功能或电气规格。

接口需锁定。left、right、top、bottom 指板坐标中朝负 X、正 X、正 Y、负 Y 出线。程序从本体边沿向外预留矩形，横向两边各扩 marginMm，并按 bodyGapMm 避让相邻器件及其焊盘。固定冲突报错。通道保守跨两面，线束弯折、插头高度、外壳与工具空间另核三维模型。

## 普通信号试布

沿用 [请求和边界](board-lab.md)。单独布线在请求顶层增加 `"adaptive":true`，布局联动时放在 routing 内。旧请求继续走原算法。只在副本离线试验，绝不自动写工程。分别保留同约束的两份结果，先比较完整性、最小剩余间距，再看过孔、长度、折角和实际回流。未声明的电源、敏感和差分网络不能自动纳入。

- 网格搜索对转折和其他失败网的拥堵走廊计费。后续轮次会调整高扇出树和焊盘出口优先级。借鉴 [PathFinder 的拥堵协商](https://janders.eecg.utoronto.ca/1387_2015/readings/pathfinder.pdf)，走廊按直连估计，只对网格搜索加软代价。直达捷径仍按合法性和余量选取。加权搜索无全局最优保证。
- 近端网格没有合法落点时尝试先沿轴向出焊盘再转 45 度。多端网可投影到已生成主干的内部点。报告的 fromPadId 表示树上的逻辑连接，带 junction 时实体起点取 junction.point。复核父线、层、网和实际扣孔铜。限一层分支，不递归，不保证最短 Steiner 树。旧导入工具若不识别 junction 就停止，不得擅自把起点连回焊盘。
- 双层板遇阻时，最多挑两条相邻候选尝试让路。先试移开正交直线中段，保留两端，再尝试撤回并重布单条受阻边。只有双方都合法才保留。displacements 是搜索历史，包括后来可能撤回的轮次。原板铜、已用分支的父线和四层参考掩膜下的候选不参加推挤。四层仍限外层及给定连续参考投影。
- maxAttempts、maxExpandedTotal 等上限仍有效。BLOCKED 或 INCOMPLETE 仅用于定位失败，不能把 bestCompletedNets 当成交付。CANDIDATE 仅说明声明子集通过离线几何复查。还需原生 DRC、全网连通、叠层、阻抗、回流、载流、热和机械检查。

## 公开板实验

从 [固定样本清单](../assets/board-corpus.json) 按键取文件。清单提供仓库、路径、Git blob、SHA-256、测试网和分组。公开源文件保留原许可证，未随 Skill 分发。以下命令在 Skill 根目录执行，输出路径必须未使用。可使用 Python 3.10+ 及 Shapely 2.x。无需连接编辑器。

```sh
python scripts/benchmark_board_corpus.py ft232 ft232.brd --out ft232-new.json
python scripts/benchmark_board_corpus.py ft232 ft232.brd --baseline --out ft232-control.json
python scripts/benchmark_board_corpus.py ds1307 ds1307.brd --hide-placement 47 --out ds1307-place.json
python scripts/benchmark_sensor_boards.py qt.brd --margin-mm 0.05 --adaptive --out qt-new.json
```

只解析清单中哈希一致的 24 份 EAGLE XML 双层文件。16 块开发、8 块留出。来源集中在 Adafruit，留出组在解析阶段检查过坐标，仅对算法调优留出。格式处理可参照 [KiCad EAGLE 导入说明](https://dev-docs.kicad.org/en/import-formats/eagle/)。相同仓库新版本不能直接替代。依据 contactref 构建网表，保留焊盘和孔，原始走线、线间过孔和铺铜不参加搜索。圆弧折线近似，异形焊盘保守包络，限制区投影到双面，板边内缩 0.002 mm。板边半孔、异形铜和双面限制可能造成假阻塞。端点命中核对和原作者中心线总长在搜索结束后才取。原板包含更多网络且线宽和规则不同，长度不能直接当作超越作者的依据。

固定位置试验每板只统计清单所列普通信号，整组通过才计一板。统一试验线宽和网格各 0.2 mm，过孔外径 0.7 mm、孔径 0.3 mm，采用该板多项间距的最大值，每板最多 96 次尝试和 24000 次节点展开。没有验证 USB 差分、CAN 差分、开关回路、阻抗或通电性能。

隐藏布局另算。在没有封装附加铜的合格样板上，按位号排序挑至多两个相关贴片电阻或电阻阵列，擦除原平移，保留方向，从板框中心重新选位。优先靠近同网固定件中引脚较多者。所有附带未布网络逐项列为 deferredNets，仅供合成实验。对其中仅有两脚且连接固定件的 N$ 辅助网，试验给定 5 mm 直线距离上限，走线仍未验证。每次最多比较三组实际试布。第 0 个也可能是重新搜索的起点。器件按焊盘和封装 21、22、51、52 层非文字图形的联合矩形避让，无焊盘标志按双面禁摆区处理。可能误挡另一侧的空位。文字、板级图形、实际高度和电池更换空间须另查。没有找到合法初始位置时记录失败，不降低约束。只看局部重排可行性，不能据此断言能从零布局整板或批准生产。

## 首轮失败的复核

固定预算和事后补测分别记录。保留原输出，以下补测另存文件。

```sh
python scripts/benchmark_board_corpus.py esp32c3 esp32c3.brd --edge-contacts --out c3-repeat.json
python scripts/benchmark_board_corpus.py canbff canbff.brd --edge-contacts --extended --out bff-repeat.json
python scripts/benchmark_board_corpus.py mux mux.brd --extended --out mux-repeat.json
```

`--extended` 把每次展开上限改为 12000，全局上限 160000，最多 192 次、6 轮。没有降低间距或改变线宽。`--edge-contacts` 根据 1X07_CASTEL 封装圆形和长圆焊盘显式直径，确认板边焊盘与内侧焊盘是否已有实体接触。已经连通的一对只取内侧焊盘作为搜索端点。其他焊盘、钻孔与原有铜全部保留，整网只有这一对时列入 alreadyConnected。至少需一条待布边。

普通双层 adaptive 请求可选 `"fixedPadContacts":[{"anchor":"JP1.7","member":"JP1.7C","innerDiscMm":1.778}]`。数字只适用于经图纸确认的示例，含义是两焊盘各层可保证的同心内接铜盘直径，先按未钻孔尺寸取值。限同器件、同网、同心镀通孔。在板内取两盘交集，扣除所有孔及禁区，检查仍能内缩 0.025 mm，并在加入新过孔后复算，再独立检查全网实际连通。没有可靠内接圆依据就不要启用。此项只证明局部几何接触，板边电镀和半孔工艺另查。
