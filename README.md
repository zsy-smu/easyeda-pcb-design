# EasyEDA PCB Design Skill

面向嘉立创 EDA 的原理图与 PCB 设计 skill：把工程经验、按需参考文档和可执行检查工具放在一起，帮助 AI 从需求走到可编辑、可复核的交付结果。

[![Software checks](https://github.com/zsy-smu/easyeda-pcb-design/actions/workflows/pcb-skill-checks.yml/badge.svg)](https://github.com/zsy-smu/easyeda-pcb-design/actions/workflows/pcb-skill-checks.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**适用场景：** 新板设计、原理图整理、PCB 布局布线、改板、审查及有资料支持的复刻。重点是连接正确、机械可装、保存有效、检查范围清楚。

This repository provides a Chinese-first agent skill for EasyEDA workflows, a guarded adapter for the official EasyEDA Pro desktop CLI, offline validators, a bounded fixed-width two-layer connection planner, and an anchored plane candidate generator. It does **not** bundle the EDA extension/server or a complete autonomous board-placement/routing engine. Hardware examples describe historical lessons, not qualified reference designs.

## 包含什么

| 内容 | 作用 |
|---|---|
| [SKILL.md](SKILL.md) | 工作入口：判断当前阶段，只加载相关参考 |
| [references/](references/) | 电气审查、原理图连接保持、PCB 布局、原生保存与接口差异 |
| [官方 CLI 操作手册](references/official-cli.md) | 选择已有会话或打开本地副本、核对文档、执行脚本、读回和导出 |
| [完整任务执行手册](references/execution-playbook.md) | 从需求/选型到原理图、布局、布线、实铜与往返验收的执行步骤 |
| [联合试布与定量验收](references/competitive-workflows.md) | 双层多网回退与功能组让位、布局距离、通道容量、原生回读及制造改版检查 |
| [竞赛电源板](references/buck-power.md) · [三项电源检查](references/power-checks.md) | 可调 Buck 反馈与端口压降、过压关断和恢复、开关节点、散热孔与同名地旁路 |
| [控制板首版与改版检查](references/controller-review.md) · [关键走线](references/critical-routes.md) | 保护与压降、复位及供电支路、晶振与 ADC、双 CAN 端接、固定铜区避让 |
| [整板布局与试布](references/board-lab.md) · [共享通道](references/negotiated-routing.md) · [自适应试布](references/adaptive.md) | 明确参考层与布线范围，按真实几何比较候选，保留未布通原因 |
| [布局方法](references/layout-method.md) | 最大本体、操作空间、功率/反馈回路、候选比较及常见挤压/绕线问题 |
| [基础核对](references/design-foundations.md) / [完整故障处理案例](references/worked-failures.md) | 电源预算、启动/脚网、去耦/回流，以及双板实际问题的证据、操作与复验 |
| [局部路由](references/local-routing.md) / [地铜生成](references/ground-tool.md) | 固定线宽避障、真实via、受限搜索、真实锚点和孔洞保持；只生成离线候选 |
| [实际铜检查](references/copper-tool.md) | 真正Gerber+PTH/NPTH逐焊盘覆盖与短/断检查，附可生成的坏板/修复板反例 |
| [scripts/](scripts/) | 网表、制造文件、布局约束、证据时效、交付文件检查与回归入口 |
| [assets/examples/](assets/examples/) | 可运行的网表和布局输入示例、制造要求示例 |
| [assets/templates/](assets/templates/) | 设计记录模板 |
| [tests/](tests/) | 软件回归测试及独立工作流评估场景 |

```mermaid
flowchart LR
  A[需求与电气关系] --> B[原理图与引脚核对]
  B --> C[机械锚点与关键布局]
  C --> D[布线与实际覆铜]
  D --> E[按修改范围验证]
  E --> F[保存、重读与交付]
  D -->|阻塞反馈| C
```

实际编辑默认使用官方 CLI；一个编辑器只保留一个写入者。局部修改检查受影响部分，批量操作前抽查真实封装、坐标、单位和保存行为。接口成功、DRC、实际铜连接和最终导出文件分别验证，避免重复检查与伪成功。

## 安装与使用

在支持 skill 的 Codex 中，可以让内置安装器从本仓库安装：

```text
$skill-installer 从 https://github.com/zsy-smu/easyeda-pcb-design 安装仓库根目录的 skill
```

也可以在目标工程根目录手动安装为项目级 skill：

```bash
git clone https://github.com/zsy-smu/easyeda-pcb-design.git .agents/skills/easyeda-pcb-design
```

本仓库根目录就是完整的 skill 文件夹。安装位置与发现行为见 [OpenAI 官方 skill 文档](https://learn.chatgpt.com/docs/build-skills#where-codex-loads-local-skills)。避免在同一环境重复安装同名副本。

调用示例：

```text
$easyeda-pcb-design 根据现有需求重新设计一块双层电源载板。
先核对模块输入范围、负载电流与接口机械尺寸；通过官方 CLI 核对目标后工作。
保留旧工程，交付可编辑工程、BOM、检查结果和接线说明。
```

```text
$easyeda-pcb-design 只检查这份实际 Gerber ZIP 的板框、铜层和钻孔。
按我提供的制造要求比较，报告未支持或无法验证的对象，不修改原工程。
```

专业版桌面客户端 V4.1.70 起内置官方 CLI。文档操作使用 V4.1.79 起提供的就绪检查。可先运行以下命令，按[官方 CLI 操作手册](references/official-cli.md)选择工程和文档。离线检查器可单独使用。

```powershell
python scripts/lceda_cli.py doctor
python scripts/lceda_cli.py sessions
```

使用非默认安装目录可传 `--exe` 或设置 `LCEDA_PRO_EXE`。只有明确指定旧扩展时才使用 [AI Bridge 兼容入口](references/ai-bridge.md)。

## 运行检查工具

Python 3.10+。网表、布局约束、证据和交付检查使用标准库；制造/实体铜、局部路由与地铜几何工具另需 Shapely 2.x。

```bash
python -m venv .venv
# Linux/macOS:
.venv/bin/python -m pip install -r scripts/requirements-manufacturing.txt
# Windows PowerShell:
.\.venv\Scripts\python.exe -m pip install -r scripts/requirements-manufacturing.txt
```

以下 `python` 指上述环境中的解释器；从仓库根目录运行：

```bash
python scripts/compare_netlists.py assets/examples/netlist-expected.json assets/examples/netlist-actual.json --out ../netlist-report.json
python scripts/check_layout.py assets/examples/layout-requirements.json assets/examples/layout-actual.json --out ../layout-report.json
python scripts/check_critical_routes.py assets/examples/critical-source.json assets/examples/critical-rules.json --out ../critical-report.json
python scripts/run_regression.py --out ../pcb-skill-regression.json
```

| 工具 | 输入和检查边界 |
|---|---|
| `compare_netlists.py` | 预期/实际 JSON 网表，逐引脚与可选实体焊盘网络比较；不求解实际铜连通 |
| `check_manufacturing.py` | 实际 Gerber ZIP + 独立制造要求；检查支持的板框、层与钻孔对象 |
| `check_layout.py` | 机械约束 JSON + 实际布局 JSON；检查支持的矩形、点、朝向和禁布关系 |
| `check_evidence.py` | 检查计划与原报告的输入哈希；不替报告补做计算 |
| `check_delivery.py` | 文件清单及 SHA256；只检查文件是否变化 |
| `check_project_handoff.py` | 受支持旧式EPRO的实例/多单元/库引用，以及完整原生导入CSV差异；不替代重导入DRC |
| `calc_parameters.py` | 稳态线宽初估与显式参数整理；缺脉冲/差分/间隙/爬电依据时保持待审，不使用通用预设代替设计 |
| `check_placement_collision.py` | 已建模的本体/焊盘2D包络粗筛与分离建议；不替代3D与实铜检查 |
| `plan_local_route.py` | 显式两端点/固定线宽/完整障碍的双层A*候选；真实via与钻孔退让，失败不自动降宽 |
| `export_epro_geometry.py` | 从支持的双层原生归档提取焊盘、铜、钻孔和板框 |
| `plan_group_placement.py` · `check_route_channels.py` | 按实际本体、焊盘和禁区检查摆位及距离规则，估算显式截面上的走线容量 |
| `plan_joint_route.py` | 回退离线候选、试其他排网顺序，可尝试移动一个已授权且未接旧铜的贴片组 |
| `check_route_readback.py` | 在同一 PCB 的保存后几何中核对原铜、计划路径、线宽、层、实际镀孔和端点连通 |
| `check_reference_projection.py` | 四层外侧信号路径与相邻参考铜的投影初筛 |
| `audit_power_path.py` · `compare_cam_revisions.py` | 按明确额定和实际几何核对各段压降、损耗与瓶颈；逐成员量化制造包在授权范围外的变化 |
| `inspect_pcb_snapshot.py` · `check_critical_routes.py` | 读取原生源码，检查关键支路线长、换层、相邻线边和指定脚网，提示固定铜区需复核的改动 |
| `plan_board_routes.py` · `anneal_board_placement.py` · `plan_negotiated_routes.py` | 比较普通网的布线和布局候选，检查共享通道竞争与指定参考面 |
| `review_power_geometry.py` | 双层电源和返回路径、显式线宽与敏感网间距初筛 |
| `build_ground_plane.py` | 指定锚定焊盘的实心铜候选；孔洞无损分割、异网与机械避让，不直接写EDA |
| `check_copper_connectivity.py` | 实际两面Gerber+全部PTH/NPTH，焊盘覆盖率、短/断、NC和浮岛；受限语法明确拒绝 |
| `run_copper_benchmarks.py` | 生成10组坏板/修复版制造样例、独立预期与报告；坏例必须失败、修复例必须通过 |
| `lceda_cli.py` 和 `lceda_document.js` | 官方 CLI 会话、工程和文档校验，源码、DRC、受控脚本和 Gerber ZIP |
| `ai_bridge_client.cjs` | 已有Bridge的静态协议清单、轻量探针、带工程/页/类型校验的调用及实际文件字节取回 |
| `run_regression.py` | 运行软件测试并记录输入哈希、失败与跳过；报告须写在 skill 目录外 |

详细格式见 [SKILL.md 的工具索引](SKILL.md#可执行的文件检查)。不支持的几何、依赖缺失或权限限制会被明确报告；`PARTIAL` 不等于完整通过。

## 验证与贡献

[GitHub Actions](https://github.com/zsy-smu/easyeda-pcb-design/actions) 运行 Windows/Linux、Python 3.10/3.12 的软件测试，并覆盖无 Shapely 的降级路径。CI 检验检查器，不代表自动完成了电路功能、EDA 实机或实板验证。

欢迎补充可复现的接口差异、最小测试输入和修复。提交问题时请说明 EDA/扩展版本、预期与实际结果，并去除私人路径、账号、工程资料和凭据。修改检查器后运行回归；流程建议应说明它解决了哪类真实错误或重复工作。

## 来源与边界

经验来自 555、STM32、模块电源载板等设计与排障，以及公开项目的方法研究，详见 [来源索引](references/sources.md) 和 [经验索引](references/experience-index.md)。私人原工程、截图、运行日志和设备数据未随仓库发布；历史案例不是公开可复现测试。

该 skill 不保证“无 BUG”“一键打板”或特定完成时间。DRC 通过不证明电路功能、载流、温升、EMC 或量产可靠性；仍需按具体工程取得相应证据。

采用 [MIT License](LICENSE)。第三方链接内容保留其原许可；本项目与嘉立创 EDA、OpenAI 无官方隶属关系。
