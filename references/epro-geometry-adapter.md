# 从嘉立创专业版工程提取局部布线几何

## 先确认数据从哪里来

板级焊盘枚举可能不包含封装内焊盘或 USB-C 封装内的定位图元。封装源码接口也可能返回空列表。本地带有几十个元件的板页出现过空返回，不能据此推断板上没有封装。手边有原生工程包时，用 `project.json` 锁定 PCB UUID，再把板页的元件实例、引用的 `.efoo`、`PAD_NET` 和实体铜一起读。优先按封装物理焊盘 ID 匹配，保留同编号多焊盘和显式未连接的铜焊盘。[嘉立创焊盘 API](https://prodocs.easyeda.com/en/api/reference/pro-api.pcb_primitivepad.getall.html) · [嘉立创封装源码 API](https://prodocs.easyeda.com/cn/api/reference/pro-api.sys_filemanager.getdocumentfootprintsources.html) · [KiCad 导入器格式说明](https://dev-docs.kicad.org/en/import-formats/easyeda/)

旧版 `.epcb/.efoo` 1.8 的常规几何数值按 mil 转换为 mm，即使编辑器当前显示 mm。层号 1 和 2 对应顶底铜。底面实例先镜像封装局部 Y，再按实例角旋转和平移。贴片焊盘随实例翻面，贯通焊盘保留两面。槽孔用实际中心线和短径描述，槽角相对焊盘角，孔心偏移先随焊盘转，再随实例镜像或旋转。至少用同一版本的不同朝向焊盘读回和钻孔验证。[嘉立创专业版格式总览](https://prodocs.easyeda.com/en/format/index/) · [KiCad 专业版导入器源码](https://docs.kicad.org/doxygen/pcb__io__easyedapro__parser_8cpp_source.html)

旧版 `POUR` 保存规划轮廓，`POURED` 保存实现铜面及热焊盘辐条。填充轮廓和辐条宽度使用 10 mil，母铺铜的实心铜生产优化宽度使用 mil。当前样本中 Gerber 沿填充边界绘制生产优化宽度的轮廓线，铜面和避空都受影响。路径使用奇偶填充保留孔洞，再重建边界铜和辐条。弧线以 0.00025 mm 弦高逼近，局部路由避障再留 0.001 mm 的几何余量。[嘉立创铺铜数据格式](https://prodocs.easyeda.com/en/format/pcb/shape/) · [嘉立创覆铜区生产优化](https://prodocs.easyeda.com/en/pcb/place-copper-region/)

## 运行

```powershell
python scripts/export_epro_geometry.py PROJECT.epro --pcb PCB_UUID --out GEOMETRY.json
python scripts/export_epro_geometry.py PROJECT.epro --pcb PCB_UUID --route-settings SETTINGS.json --out ROUTE_INPUT.json
python scripts/plan_local_route.py ROUTE_INPUT.json --out ROUTE_CANDIDATE.json
```

需要 Python 3.10+ 和 [Shapely 2.x](../scripts/requirements-manufacturing.txt)。单板工程可以省略 `--pcb`；多板工程明确选择 UUID。几何文件记录工程 SHA-256、PCB UUID、板框、实体铜和孔。用 `ref` 和 `pin` 查到目标实体，再把对应 `id` 填入 `fromPadId` 和 `toPadId`。同一引脚有多个物理焊盘时按坐标和连接目标选。这个 ID 供离线工具使用，写回前按原生图元 ID 重新核对。

SETTINGS.json 按[局部路由合同](local-routing.md)填写，使用 `easyeda-local-route-input/v1`。显式给出目标网、线宽、过孔及间距、搜索预算和装配 `keepouts`，再给出 `npthClearance`。没有额外机械禁区时明确用 `[]`。异网间距覆盖实际出现的异网，包括 `NC`。工程快照提供几何和身份，项目规则提供间距和约束。拆除旧线或替换分支时，仍按[局部改板事务](local-routing.md#局部改板事务)保存基线和回读。

## 支持范围与实板核对

1.8 板页可在唯一 PCB 正文前包含按 HEAD.uuid 区分的本地 FOOTPRINT。重复、缺失或与外部文件冲突的 UUID 会阻止提取。用 `embeddedFootprints` 和 `placements` 核对封装来源、原点、面、角度和锁定状态。有网络的闭合 TEARDROP 按普通 mil 比例解析为铜障碍，检查已给出的 CONNECT。其比例与 POURED 不同。

板框还支持轴对齐矩形、圆角矩形 R 和整圆 CIRCLE。圆弧按内接折线逼近。任意拼接圆弧、旋转矩形和多板框仍需单独验证。实板对照时统一单位和 Y 方向，再按坐标、直径、孔型和金属化一一匹配，槽孔还要核对两端点。

目前支持旧版 `.epro` 双层板上的顶底面器件、闭合直线板框、直线走线、贯通过孔、常见焊盘和镀铜槽。支持单轮廓实心 `FILL` 和带实际 `POURED` 的实心铺铜。遇到外置 `.ecop`、只有规划轮廓的铺铜、网格铺铜、内层、原生圆弧板框、封装层 12 的独立挖空、复杂焊盘、铜文字或未知禁布区域时停止。补适配时保留全部障碍，按同一保存版本的原生与制造输出校准几何。

CG‑01 的一份改版工程快照提取出 81 个器件、243 个器件焊盘、891 段走线、107 个过孔和 55 个实心铜区。与旧版独立焊盘导出核对时排除已移动的 D2，其余焊盘的中心、尺寸、旋转、层和网络在设定容差内一致。54 个器件镀通孔的孔心和孔径与旧版 PTH 钻孔文件交叉一致。这次核对针对指定快照，不给工程签发制造验收结论。

同一快照按显式试布参数交给局部路由器，BOOT0 的 JP1.2 → R2.1 得到一条单层候选。LED_RUN_A 的 D3.2 → R7.2 在该线宽和网格下返回未找到路径，原有走线仍保留。试布参数只用于验证工具衔接，候选未写回。

RoboMaster CAN 分线板核对了 84 个焊盘、8 个底面器件以及两处镀铜槽。模块化 PDB 样本的 2 个动态铺铜区包含 5 个填充对象和 186 段热焊盘辐条。扣除钻孔后，两份工程的铜形分别与对应 Gerber 在 0.005 mm 边界容差内相符。动态铺铜的 Gerber 每层各有一个轮廓以重复边连接外边界和孔洞，这次独立比较从线段重建轮廓；常规制造审计仍按原有严格范围执行。
