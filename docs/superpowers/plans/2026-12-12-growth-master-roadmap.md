# 100 万下载增长路线图（Master Roadmap）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 Training Process Controller 从"需改造脚本的 Windows 协议控制器"演进为"零改造、跨平台的本地训练控制台"，在 24 个月内累计达到 100 万次下载（PyPI 安装数 + 签名安装包下载）。

**Architecture:** 三个阶段递进。阶段 0 只动仓库外围（许可证、包元数据、构建/安装/签名/发布、CI、更新提示），不改协议、状态机与 SQLite schema；阶段 1 引入"零改造 shim + 框架回调 + 模板库 + 报告分享"，此时才允许新增 `control_mode` 并做 schema 迁移；阶段 2 引入 SSH 传输、队列/并发与外部渠道。TPCP 高可靠路径在全程保持不变，零改造是显式降级模式。

**Tech Stack:** Python 3.11+、PySide6、pyqtgraph、pydantic、APScheduler、PyInstaller、Inno Setup、GitHub Actions、TPCP 1.0、training_debugger SDK（仅标准库）。

**Spec:** 本次对话中确认的方案（无独立 spec 文件）。阶段 0 的约束来源为 [docs/architecture.md](../../architecture.md) §15–17、[docs/protocol/tpcp-1.0.md](../../protocol/tpcp-1.0.md) 与 [README.md](../../../README.md)。

## Global Constraints

- Python `>=3.11`；控制器依赖 `PySide6>=6.7`、`pyqtgraph>=0.13`、`pydantic>=2.7`、`APScheduler>=3.10,<4`；SDK 只使用 Python 标准库。
- 协议 1.x 只能新增可选字段，不得改变既有字段语义或必填性；不得为通过测试而放宽 `run_id`、`seq`、有限浮点或检查点校验。
- 所有状态变化必须经过 `transition()`；UI 只调用公开 Service API，不读写 `_active` 或 QProcess。
- APScheduler 回调只发 Qt 信号，业务逻辑回主线程。
- schema 变更必须使用迁移并递增 `PRAGMA user_version`，不能只改 `CREATE TABLE IF NOT EXISTS`。
- 默认日志不得记录环境变量值、数据集内容、凭据或敏感 `extra` 字段。
- 常规提交只运行短测试；30 分钟长跑、人工 UI、干净环境验收单独留记录。
- 不提交 `.venv/`、`build/`、`dist/`、数据库、日志、检查点、`__pycache__`。
- 不做遥测、不自动推送、不自动下载安装更新、不做云端账号体系（阶段 0–2 全程适用）。

## Review Focus

- 零改造模式与"安全点 + 完整检查点"的核心承诺冲突：降级必须显式且不可伪装成正常停止，否则会摧毁可靠性口碑。
- 外部训练脚本千差万别，解析与挂起的启发式必然有失效场景：必须能降级为"只显示日志"，不得误报指标或卡死控制器。
- 阶段 2 的队列/并发会触碰 V1 最核心的 UI 不变量（"任务列表第一项是唯一控制对象"）：改动前必须先定演进方案，不能在实现中临时放宽。
- 渠道与模板会引入第三方脚本与上游版本漂移：需要版本锁定与回归机制，不能靠单人手工维护。
- "下载量"是虚荣指标：pip 下载含 CI 与依赖拉取，必须同时跟踪真实使用代理指标，并在止损条件触发时承认目标不可达。

---

## 1. 已确认决策

| 决策 | 结论 |
|---|---|
| 主攻方向 | 零改造的跨平台本地训练控制台；SSH 远程作为阶段 2 增量 |
| 许可证 | Apache-2.0（仓库当前无 LICENSE，法律上不可自由再分发） |
| 下载口径 | PyPI 安装数（`training-controller` + `training-debugger`）+ 签名安装包下载合计 |
| 遥测 | 不做。因此"首次启动数"不可得，用 GitHub 下载数、PyPI 统计、Issue/讨论活跃度作代理 |

## 2. 现状硬阻碍（证据）

| 阻碍 | 证据 |
|---|---|
| 仅 Windows；零改造被明确列为非目标 | [packaging/windows.spec](../../../packaging/windows.spec)、[plans/2026-12-05:50](2026-12-05-training-process-controller.md#L50)、[specs:491](../specs/2026-12-06-task-list-control-design.md#L491) |
| 接入门槛：握手 10 秒、stdout 协议独占、自写检查点 | [tpcp-1.0.md:5](../../protocol/tpcp-1.0.md#L5)、[training-integration.md:19](../../protocol/training-integration.md#L19) |
| 单活动 run，无并发/队列/远程/cron | [architecture.md:21](../../architecture.md#L21)、[README.md:345](../../../README.md#L345) |
| 178MB 未签名 one-folder 目录，无安装器、无自动更新 | [windows.spec:67](../../../packaging/windows.spec#L67)（`codesign_identity=None`）、`dist/` 实测 178M |
| 无 LICENSE、未发 PyPI、SDK 不在包内 | [pyproject.toml](../../../pyproject.toml) |
| 唯一示例是纯 Python 线性回归 | `examples/linear_regression/` |
| V1 发布验收未闭环 | [architecture.md:492](../../architecture.md#L492) |

## 3. 阶段总览

| 阶段 | 时间 | 核心交付 | 完成门槛 | 累计下载目标 |
|---|---|---|---|---|
| 阶段 0 | 0–3 月 | 可分发发布 | 三平台 CI 绿灯 + 干净 Windows 人工验收 + 签名（或明确的未签名指引） | 1 万 |
| 阶段 1 | 3–9 月 | 零改造 + 生态 | shim + 5 个框架回调 + 15 条模板 + 报告分享上线 | 10 万 |
| 阶段 2 | 9–24 月 | 远程 + 渠道 + 教育 | SSH 模式 + 队列/并发 + VS Code 扩展 + 渠道包 + 课程合作 | 100 万 |

阶段 0 的可执行任务级计划见 [2026-12-12-phase0-distributable-release.md](2026-12-12-phase0-distributable-release.md)。

## 4. 阶段 1 子计划（开工前需先定 spec，再各自写计划）

阶段 1 的每个子系统都是独立可交付物，必须各自有 spec 与计划；本文件不写任务级步骤，因为其设计尚未定稿。

### 1A 零改造 shim（阶段 1 的核心）
- **目标**：`python -m training_controller.shim 你的脚本.py` 让任意脚本获得启动/暂停/继续/停止/曲线/日志，不改一行用户代码。
- **必须先定的决策**：
  - 挂起/恢复实现：Windows `NtSuspendProcess`/`NtResumeProcess`（ctypes），POSIX `SIGSTOP`/`SIGCONT`；明确"暂停不是安全点"的语义与 UI 措辞。
  - 指标合成规则：tqdm、Keras `Epoch x/y`、Lightning、HF Trainer、通用 `loss:` 正则集；解析失败时降级为"只显示日志"，不得误报。
  - 数据表示：`runs` 新增 `control_mode`（`tpcp` | `shim`），`user_version` 2→3 迁移；shim run 不得进入 `STOPPED`，只能进入显式降级终态，且禁止"从检查点继续"。
  - stop 语义：终止进程树（不得经 shell 拼接命令），并明确未保存进度必然丢失。
- **门槛**：10 个真实第三方训练脚本（PyTorch/Keras/Lightning/HF 各至少 2 个）无需改代码即可监控，暂停/继续不丢进程，解析失败时界面如实降级。

### 1B 框架回调包
- **目标**：为 Lightning、HF Trainer、Keras、kohya-sd-scripts、LLaMA-Factory 提供保留安全点与完整检查点语义的回调/插件。
- **必须先定的决策**：每个回调的最小接入点与 `capabilities` 声明；作为 `training-debugger` 的 extras 还是独立包；与 shim 模式在 UI 上的区分。
- **门槛**：5 个回调各有端到端用例（暂停后 Step 不增长、停止后检查点可续训）。

### 1C 训练报告导出与分享
- **目标**：一键导出含曲线、配置、环境的静态报告，底部带来源链接，形成自然传播。
- **必须先定的决策**：单文件 HTML 还是图片；`extra`/环境变量/路径的脱敏规则（默认不写入报告）；链接与品牌文案。
- **门槛**：报告在无网络环境下可打开，且不含敏感字段。

### 1D 模板库
- **目标**：15 条主流训练脚本的一键启动配方，每条含"如何暂停/如何续训"说明。
- **必须先定的决策**：模板清单与版本锁定方式；上游脚本变更的回归机制；模板与 shim/回调的映射关系。
- **门槛**：每条模板在锁定版本上跑通一次完整流程。

### 1E 双语教程与社区投放（无代码）
- **目标**：中英文教程矩阵 + 社区投放，重点是中文市场（本地、免账号、可暂停可续训的 GUI 几乎无竞品）。
- **门槛**：30 篇教程上线，来自教程的安装可归因。

## 5. 阶段 2 子计划（同样先定 spec）

### 2A SSH 传输模式
- **目标**：把进程传输从"本地 python"换成"ssh 远程 python"，协议不变，覆盖"实验室服务器 + 本地 GUI"。
- **必须先定的决策**：ssh 命令数组与密钥/agent 策略；远端解释器与工作目录校验；断线与重连；远端检查点绝对路径语义；握手超时在慢速远端上的取值。
- **门槛**：真实远端服务器上完成启动/暂停/继续/停止/续训全链路。

### 2B 队列、多 run 并发与周期调度
- **目标**：突破"同一时刻一个活动 run"与一次性调度限制。
- **必须先定的决策**：V1 不变量"任务列表第一项是唯一控制对象"如何演进（这是最高风险改动）；状态机与 schema 迁移；`order_locked` 的新语义；周期调度与"过期不补跑"原则的取舍。
- **门槛**：并发 run 的状态、指标、检查点互不污染；现有 267 项测试无回归。

### 2C VS Code 扩展
- **目标**：在编辑器内提供训练控制台，触达百万级 ML 用户。
- **必须先定的决策**：独立仓库与语言；复用控制器进程（IPC）还是直接实现 TPCP 客户端；与桌面端功能边界。

### 2D 渠道包
- **目标**：winget、Scoop、Homebrew、AUR 分发与版本更新自动化。
- **门槛**：每个渠道可一条命令安装并升级到新版本。

### 2E 教育合作与模板市场
- **目标**：高校课程/实训平台采用（现有线性回归示例可直接作教学演示）；社区贡献模板。
- **必须先定的决策**：模板审核与安全责任边界（模板会启动第三方脚本）。

## 6. 漏斗与渠道预估

| 环节 | 目标 |
|---|---|
| 可触达人群 | 1000 万（本地 GPU 训练爱好者 + ML 学生 + SSH 服务器用户） |
| 触达 20% | 200 万 |
| 安装转化 20% | 40 万真实用户 |
| 人均 2.5 次下载 | 100 万次 |

渠道贡献预估：PyPI 30–40 万（含 CI 与依赖拉取，需去重）、GitHub Releases 20–25 万、winget/Scoop/Homebrew/AUR 10–15 万、VS Code 扩展导流 15–20 万、课程机构分发 10 万、中文内容与报告分享长尾 10–15 万。

## 7. 止损条件

- 阶段 0 结束 30 天累计下载 < 2000：重新评估渠道与定位，不进入阶段 1 的重投入。
- 阶段 1 结束累计 < 3 万：放弃 100 万目标，转为 5–10 万规模的可持续小众产品。
- shim 相关 Issue 占比 > 40%：收缩模板范围，只保留验证过的主流脚本。
- 任何阶段出现"降级模式被误报为正常停止"的数据正确性问题：立即下线该模式，优先修复。

## 8. 明确不做

- 不做云端账号、团队协作与付费订阅（阶段 0–2）。
- 不做遥测与用户行为上报。
- 不做静默自动更新（只提示，用户确认后自行下载）。
- 不做分布式训练编排与 GPU 调度。
- 不做未接入协议的"假装可控"：任何控制能力都必须如实标注其保证级别。
