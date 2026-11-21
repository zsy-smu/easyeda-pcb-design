# 布局试摆与局部理线

## 从参考工程提取可执行约束

1. 找到同型号或同拓扑的厂商资料，标出实际焊盘上的电流去程、返回路径和高噪声节点。Buck 候选优先比较换流环路，再看输出和反馈。不要只量芯片、电感、电容的中心距。[TI AN-1229](https://www.ti.com/lit/an/snva054c/snva054c.pdf) · [ADI AN-136](https://www.analog.com/en/resources/app-notes/an-136.html)
2. 从可编辑参考板记录功能组内的器件角色、对应焊盘、摆放面、局部方向、回流和禁布。复用时重新映射封装和网络。可用 RP2040 最小板学习双层 MCU 出线与 USB 分区，板厚、阻抗和焊盘几何按新项目重算。[树莓派官方 Minimal-KiCAD](https://pip.raspberrypi.com/categories/814-rp2040) · [嘉立创叠层](https://jlcpcb.com/impedance)
3. 每个候选先过机械与装配门槛，再用实际几何试走关键网。记录失败原因，例如哪个焊盘挡住出口、哪个位置参考地不连续。确认关键路径后再布普通线。USB、CAN 的差分、支路和终端条件来自各自规范与芯片资料。[ST AN4879](https://www.st.com/content/st_com/en/technical-documents/an4879-introduction-to-usb-hardware-and-pcb-guidelines-using-stm32-mcus-stmicroelectronics.html) · [TI CAN 物理层](https://www.ti.com/lit/an/slla270/slla270.pdf)

## 功能组摆位比较

用当前板的同一份几何做原位和少量有明确目的的试摆。将接口、安装孔、机械基准及锁定器件保持原位。将试验角度和位置交给脚本，比较外壳、引脚和可测距离。

~~~powershell
python scripts/plan_group_placement.py PLACEMENT_INPUT.json --out PLACEMENT_REPORT.json
~~~

| 输入 | 要求 |
|---|---|
| schema / unit / sourceRevision | easyeda-group-placement-input/v1、mm、当前已校准快照的 SHA-256 或稳定版本 ID。所有坐标为全局 XY，角度逆时针、Y 向上 |
| board / edgeGapMm | 板框多边形及本轮的统一板边退让。现有跨板边连接器宜锁定并放在移动组外 |
| components | 每项有 id、locked、origin [x,y]、angleDeg、最大本体多边形 body、bodySurfaces，以及实际 pads。焊盘用[归一化几何](ground-tool.md)的 kind=pad，补充全局唯一 id 和 surfaces。TOP、BOTTOM 表示实体占用面，通孔引脚或本体的背面凸出需明确建模 |
| group / pivot / candidates | group 是要一起移动的器件 ID 列表，pivot 是全局旋转中心。每个候选有 id、translation [dx,dy]、rotationDeg，先旋转后平移。支持 0/90/180/270°，最多 12 个候选，包含原位。只转其中一颗时用单器件组 |
| keepouts | 每项有 id、surfaces 和归一化几何。用实际垫片、插头和工具的投影定义禁区。至少提供全部可能受本次移动影响的邻件和禁区 |
| bodyGapMm / bodyToPadGapMm / padGapMm | 本轮明确的本体对本体、本体对邻件焊盘、相邻器件焊盘间的几何门槛。设值时考虑本体上限与装配空间。铜间距仍按实际网络/区域规则检查 |
| criticalPairs | 每项有 id、fromPadId、toPadId，可给 maxStraightMm。两端为同一命名网络的不同物理焊盘。分别列出换流去程、接地返回、旁路等关键段 |

报告列出每个方案的拒绝原因、最近间距和关键焊盘直线距离。GEOMETRIC_CANDIDATE 只表示所供平面几何达标。将 movedPadGeometry 的 x/y/rotation 合回原焊盘属性，复核移动后的孔、连接器方向、既有轨迹、回流与过孔通道，然后[试布](local-routing.md)。直线距离与实际铜长分别记录。

## 整理已布通的普通线

先保存源快照，选择一条连续、同网同层同宽的折线。优先用在蛇形折返过多的 GPIO、低速控制信号或普通支路。单独保留差分、时钟、Kelvin、关键功率和已调时序线路，需简化这类线路的 CAD 分段时用 equal-copper。

~~~powershell
python scripts/simplify_local_route.py ROUTE_INPUT.json --out ROUTE_CANDIDATE.json
~~~

输入共用[归一化几何](ground-tool.md)的 board、copper、holes、keepouts、clearanceByNet、edgeClearance。NC 用 JSON null，净距映射用 NC 键。输入包含编辑区同层所有相关线、过孔环铜、实铜填充、焊盘及跨层孔，适配器遇到未识别的铜、圆弧或孔型应停止。给同一外来网不同对象的规则不一样时，按所选区域可适用的较严值给本轮 per-net 检查，并在 EDA 复验实际规则。

~~~json
{
  "schema": "easyeda-route-cleanup-input/v1",
  "unit": "mm",
  "sourceRevision": "sha256-of-current-geometry",
  "copperLayers": [1, 2, 15, 16],
  "mode": "shorten-ordinary",
  "trackIds": ["line-a", "line-b", "line-c"],
  "start": [2.5, 8.0],
  "protectedPoints": [[5.5, 8.0]],
  "maxAttempts": 500
}
~~~

- trackIds 按同一连续链的真实顺序提供，start 为起始端点。工具拒绝断链、重复 ID、锁定走线和混合线宽。protectedPoints 可为必须保留的任意原中心线坐标，可选 editRegion 为替换铜限制多边形。copperLayers 显式使用该板实际铜层 ID，示例的数字只用于对应嘉立创层映射。
- equal-copper 只接受两者铜形互相覆盖的候选。shorten-ordinary 允许减少折返，尝试直接段和两个 45° 转角选项，保持端点、层、宽和现有同网接触范围，也阻止连接到先前未接触的同网铜。候选触碰其他铜、孔或禁区时保留原线并给出阻挡对象。设计灵感来自 KiCad 的拓扑保护、共线合并和碰撞重检，本脚本独立实现。[KiCad 路由优化源码](https://github.com/KiCad/kicad-source-mirror/blob/master/pcbnew/router/pns_optimizer.cpp)
- 返回 0 为离线 CANDIDATE，1 为保留现状的 UNCHANGED，2 为不支持或输入错误。报告比较中心线总长、段数与归一化铜形对称差。实际写回前按当前源确认原图元 ID，再在副本替换、重铺受影响铜区并核原生 DRC、逐脚网表和导出实铜。原生编辑器可能在焊盘或分支处重拆线段，用铜形和连通复验。

## 实板对照回归

CG‑01 电源区从真实焊盘与保存源读回进行离线验证。把 D2 旋转到新位置后，U3 开关脚到 D2 阴极的直线距离从 10.28 mm 降到 3.87 mm。只再向右 0.2 mm 的候选离 L1.1 焊盘只剩 0.035 mm，未过该次约定的 0.20 mm 本体到邻件焊盘门槛。这个门槛属于本次候选，不是通用工艺值。

同一块板原生同步把 5.781 mm 的 SW 支线直段拆在 D2.2 处。理线工具在等铜模式复现了两段合一、长度和同网接触不变。普通 KEY_START 的局部折线候选被相邻过孔铜挡住，工具保留原线。验证时使用明确声明的局部几何和间距，工具的输出未写入板子。把此模式继续用于新板时，再加一组真实双面或四层参考板，独立测量回流和差分约束。
