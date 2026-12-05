# 训练进程控制软件 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 构建一个 Windows 本地桌面控制程序，通过版本化协议启动、配置、监控、暂停、停止和续训现有 Python 神经网络训练脚本，并提供 Loss 可视化、定时任务和训练完成时间预测。

**Architecture:** 控制软件使用 PySide6，训练脚本作为其管理的独立子进程运行；双方通过标准输入/输出传输 JSON Lines 协议，原始日志走标准错误。控制层分为协议编解码、进程监管、运行状态机、持久化、时间估算、调度和 UI，训练侧通过轻量 Python SDK 接入协议。V1 同时只管理一个活动训练进程，续训依赖训练脚本保存的完整检查点。

**Tech Stack:** Python 3.11+、PySide6 6.7+、QProcess、pyqtgraph 0.13+、Pydantic 2.7+、SQLite、APScheduler 3.x、pytest、pytest-qt、PyInstaller（最终打包）。

**Spec:** 本文件的“需求与协议设计”章节；内容来自本对话已确认的需求，无独立设计文档。

## Global Constraints

- V1 目标平台为 Windows 10/11，仅管理本机 Python 训练脚本，不承担模型、数据集或训练算法实现。
- 所有训练必须通过协议接入；V1 同时最多存在一个活动训练进程。
- 标准输出只允许协议消息，原始训练日志只能写标准错误；协议文本统一使用 UTF-8 和 `\n` 换行。
- 暂停和正常停止均为协作式操作，只能在训练脚本声明的安全点完成；强制终止不得被描述为正常停止。
- 暂停后的继续在同一进程内完成；停止后的继续必须启动新进程并从完整检查点恢复。
- 定时任务持久化到 SQLite，但 V1 仅保证控制软件处于运行状态时触发，不承诺唤醒休眠中的电脑。
- 强制终止只能由用户明确确认，或由用户在定时任务中预先选择“超时后强制终止”；默认不自动强杀。
- 不使用 shell 字符串拼接启动训练，解释器、脚本、参数、工作目录和环境变量必须作为显式配置处理。
- 实施前先建立 Git 仓库；每个任务完成后只提交该任务相关文件。
- 本阶段只交付计划，不编写产品代码。

## Review Focus

- **损坏或非协议输出：** 截断 JSON、NaN、超大消息和训练库误写 stdout 不得导致控制软件崩溃或污染曲线；Task 1、Task 3 和 Task 10 分别覆盖解码、进程接入和端到端行为。
- **无响应训练进程：** 长 Step、死循环或 SDK 阻塞时，停止超时必须可见，强制终止必须有明确授权；Task 3、Task 4 和 Task 10 覆盖。
- **过期或重复事件：** 上一个 `run_id` 的延迟事件、重复 `seq` 不得修改当前运行状态或图表；Task 2 和 Task 4 覆盖。
- **暂停和定时停止干扰 ETA：** 非训练时间不得计入 Step 耗时，样本不足时不得显示伪精确时间；Task 5 和 Task 10 覆盖。
- **不完整检查点：** 未收到完整 `checkpoint` 事件、文件不存在或恢复校验失败时，不得把新运行标记为续训成功；Task 4、Task 7 和 Task 10 覆盖。

---

## 1. 需求边界与验收标准

### 1.1 核心目标

1. 用户可选择 Python 解释器、训练脚本、工作目录，并填写学习率、损失函数、Batch Size、Epoch、最大 Step 和自定义参数。
2. 用户可启动、暂停、继续和停止训练，并实时查看状态、原始日志、当前 Step/Epoch、学习率及 Loss 曲线。
3. 用户可创建一次性定时开始和定时停止任务，查看下一次触发时间、执行结果和失败原因。
4. 在训练脚本提供 `total_steps` 后，软件根据近期实际 Step 耗时估算剩余活跃训练时间和预计结束时间。
5. 软件与训练脚本之间具有稳定、版本化、可测试的协议，并提供 Python SDK 与接入示例。
6. 停止后若存在有效检查点，用户可从该检查点继续；运行历史、指标和调度配置在软件重启后保留。

### 1.2 V1 非目标

- 不实现远程训练、多机分布式训练、多训练并发或 GPU 资源调度。
- 不自动修改任意现有训练脚本，不兼容未实现协议的脚本。
- 不承诺训练脚本无响应时仍能安全暂停或保存检查点。
- 不在控制软件关闭后执行定时任务；错过的一次性任务只记录为 `missed`，不补跑。
- 不对 Loss 下降效果、训练收敛或 ETA 绝对准确性作保证。

### 1.3 可验收结果

- 使用同一个示例训练脚本，不修改控制软件即可切换学习率和损失函数，并观察到对应参数被脚本接收。
- Loss 曲线随 `metric` 事件更新，原始日志与协议事件互不混杂。
- 暂停后 Step 不再增长；继续后从同一 Step 前进；正常停止后能从最后完整检查点开启新运行。
- 到达定时开始时间时自动启动，到达定时停止时间时发送正常停止命令；冲突和失败均有可见记录。
- 固定速度模拟训练中，收集至少 20 个 Step 后，ETA 应稳定更新；暂停期间显示“已暂停”，恢复后重新估算。
- 对异常退出、无效消息、无检查点续训和过期调度，界面均给出明确状态而非静默失败。

## 2. 总体结构

```text
MainWindow / ConfigPanel / LossChart / ScheduleDialog
                       |
                RunService / ScheduleService
                       |
       +---------------+----------------+
       |               |                |
 ProcessSession    TimeEstimator    SQLite Repositories
       |
 QProcess (stdin/stdout/stderr)
       |
 Python 训练脚本 + Training Debugger SDK
```

- **UI 层：** 只展示状态和发起用户意图，不直接读写子进程或 SQLite。
- **RunService：** 唯一允许改变训练生命周期的服务，负责状态机、命令关联、过期事件过滤和续训。
- **ProcessSession：** 只负责进程与传输，不解释训练业务状态。
- **协议层：** 对每条输入/输出消息进行结构校验、大小限制和版本检查。
- **存储层：** 保存 Job、Run、指标、检查点、调度与设置；原始 stderr 和协议收发记录按 `run_id` 落盘。
- **SDK：** 在后台读取命令并发送心跳，在训练循环安全点应用暂停/停止，避免把协议细节散落到模型代码中。

## 3. Training Process Control Protocol（TPCP）1.0

### 3.1 传输约定

- 启动形式为 `<python解释器> <训练脚本> --control-stdio`，不得经过 shell。
- 控制软件向子进程 stdin 写 Command；训练脚本向 stdout 写 Event；每行恰好一个 JSON 对象。
- stderr 是非结构化日志通道，控制软件原样保存并展示。
- 单条消息序列化后最大 1 MiB；超过限制、空行以外的非 JSON 内容、非有限浮点数均视为协议错误。
- 时间戳为 UTC ISO 8601；ID 使用 UUID 字符串；`seq` 在同一 `run_id` 内从 1 严格递增。
- 接收方忽略未知字段；收到未知 Command 时返回 `error`，收到未知 Event 时记录但不崩溃。
- 大版本不兼容时拒绝握手；1.x 内新增可选字段不得破坏旧端。

### 3.2 消息信封

| 字段 | Command | Event | 说明 |
|---|---|---|---|
| `protocol` | 必填 | 必填 | 固定为 `tpcp/1.0` |
| `type` | 必填 | 必填 | 分别为 `command` 或 `event` |
| `id` | 必填 | 必填 | 消息唯一 ID |
| `run_id` | 握手前可为空 | 握手前可为空 | 每次进程启动均使用新值 |
| `seq` | 必填 | 必填 | 各发送方向独立递增 |
| `timestamp` | 必填 | 必填 | UTC 发送时间 |
| `name` | 必填 | 必填 | Command 或 Event 名称 |
| `payload` | 必填 | 必填 | 对象，无数据时使用 `{}` |
| `reply_to` | 不使用 | 可选 | 对某 Command 响应时填写其 `id` |

### 3.3 握手与配置

1. 子进程启动后 10 秒内发送 `hello`，携带 `protocol_versions`、`script_name`、`script_version`、`capabilities` 和可选 `parameters_schema`。
2. 控制软件选择双方都支持的版本，创建新的 `run_id`，发送 `configure`。
3. `configure.payload` 固定包含 `parameters` 和 `resume_from`；自定义超参数全部放在 `parameters` 内。
4. 训练脚本根据 `parameters_schema` 和自身规则校验配置，成功发送 `ready`，失败发送 `error` 并退出或等待重新配置。
5. 只有收到 `ready` 后才允许发送 `start`。任何一次继续运行都重新握手，不复用旧进程状态。

标准参数键为 `learning_rate`、`loss_function`、`batch_size`、`epochs`、`max_steps`、`seed`；其他参数置于 `parameters.extra`。训练脚本可以声明额外约束，但不得改变标准键含义。

### 3.4 Command 与 Event

| 方向 | 名称 | 关键 Payload | 语义 |
|---|---|---|---|
| Command | `configure` | `parameters`、`resume_from` | 校验并应用配置，不开始训练 |
| Command | `start` | `{}` | 从初始状态或指定检查点开始 |
| Command | `pause` | `{}` | 请求在下一个安全点暂停 |
| Command | `resume` | `{}` | 继续同进程内已暂停训练 |
| Command | `stop` | `reason` | 请求保存检查点并正常结束 |
| Command | `shutdown` | `{}` | 在未训练时退出进程 |
| Event | `hello` | 版本、能力、参数 Schema | 协议握手 |
| Event | `ready` | 规范化后的参数 | 配置成功 |
| Event | `ack` | `accepted` 或 `rejected` | 确认收到 Command，不代表操作完成 |
| Event | `started` / `resumed` | `global_step` | 训练开始或恢复 |
| Event | `metric` | `global_step`、`epoch`、`metrics` | 上报 Loss 等数值 |
| Event | `progress` | `global_step`、`total_steps`、Epoch 信息 | 上报用于进度和 ETA 的数据 |
| Event | `checkpoint` | `path`、`global_step`、`complete` | 声明检查点；仅 `complete=true` 可续训 |
| Event | `paused` | `global_step` | 已在安全点暂停 |
| Event | `stopping` | `reason` | 已开始正常停止流程 |
| Event | `stopped` | `global_step`、`checkpoint_path`、`reason` | 已正常停止 |
| Event | `completed` | `global_step` | 达到训练目标并正常完成 |
| Event | `heartbeat` | `state`、`global_step` | 每 5 秒证明协议通道存活 |
| Event | `error` | `code`、`message`、`retryable`、`details` | 协议、配置或训练错误 |

`metric.metrics` 至少包含有限数值 `loss`，可包含 `val_loss`、`learning_rate` 等。`global_step` 是跨 Epoch 单调不减的整数；`total_steps` 未知时传 `null`，此时不显示数值 ETA。

### 3.5 状态机与控制语义

- 进程状态：`CONNECTING → CONFIGURING → READY → STARTING → RUNNING`。
- 暂停：`RUNNING → PAUSING → PAUSED`；继续：`PAUSED → RESUMING → RUNNING`。
- 停止：活动状态进入 `STOPPING`，成功后到 `STOPPED`；达到目标到 `COMPLETED`；协议、训练或进程异常到 `FAILED`。
- 每次状态迁移只接受表中合法前驱；非法事件产生明确错误，不得静默跳转。
- Command 先由 `ack` 表示接受或拒绝，再由最终 Event 表示完成；以 `reply_to` 关联。
- `pause`、`resume`、`stop` 重复发送时返回当前状态或拒绝重复操作，不得执行两次检查点保存。
- 连续 15 秒没有 heartbeat 或其他有效 Event 时标记“无响应”；这不等于训练已停止。
- 正常停止超时默认 60 秒。超时后请求用户确认强制终止；只有预先授权的定时任务可自动执行。
- 被强制终止或异常退出的 Run 标记为不可直接续训；只有后续人工确认检查点完整性后才能选择它。

### 3.6 续训规则

- `continue_job(job_id)` 选择该 Job 最近一次 `complete=true`、路径存在且通过训练脚本校验的检查点。
- 每次续训创建新 `run_id`，通过 `configure.resume_from` 传入绝对路径，并记录 `parent_run_id`。
- 新脚本必须发送 `started` 或 `resumed`，其中的 `global_step` 不得小于检查点 Step；否则续训失败。
- 无有效检查点时禁止“继续”，只能由用户明确选择“从头开始新训练”。

### 3.7 错误码与日志

固定错误码至少包括：`PROTOCOL_ERROR`、`UNSUPPORTED_VERSION`、`INVALID_CONFIG`、`INVALID_STATE`、`CHECKPOINT_NOT_FOUND`、`CHECKPOINT_INVALID`、`HEARTBEAT_TIMEOUT`、`TRAINING_ERROR`、`INTERNAL_ERROR`。

每条错误包含可读 `message` 和结构化 `details`，界面展示概要，完整协议记录用于排查。日志不得默认记录环境变量值、数据集内容或用户自定义敏感字段。

## 4. ETA 与调度规则

### 4.1 ETA

- 仅使用同一 Run 内相邻且 Step 严格增长的 `progress` 事件计算 `seconds_per_step`。
- 使用指数加权移动平均，平滑系数 `alpha=0.2`；至少 5 个有效样本后才显示估算。
- `remaining_seconds = (total_steps - global_step) * ema_seconds_per_step`，`eta = 当前时间 + remaining_seconds`。
- 暂停、停止、断连和软件休眠造成的时间间隔不计入样本；恢复后清空计时器但保留历史展示。
- `total_steps=null`、样本不足或进度回退时显示“数据不足”，不得显示 0 秒或固定默认值。
- 定时停止时间早于自然 ETA 时，分别显示“预计自然完成时间”和“计划停止时间”，不得把计划停止称为训练完成。

### 4.2 调度

- V1 支持一次性 `start` 和 `stop`，以本地时区创建、以 UTC 持久化，界面明确显示时区。
- 开始任务绑定 Job 配置快照；停止任务绑定 Job，触发时只停止其活动 Run。
- 开始触发时若已有活动 Run，则任务标记 `skipped` 并提示冲突，不排队抢占。
- 停止触发时若目标已停止，则标记 `skipped`；目标不存在或失败则标记 `failed`。
- 软件启动时恢复未来任务；过去任务标记 `missed`，不自动补跑。
- 定时停止采用与手动停止相同的协作流程和超时规则。

## 5. 预计文件结构

| 文件 | 职责 |
|---|---|
| `pyproject.toml` | 依赖、入口、测试与打包配置 |
| `src/training_controller/app.py` | 应用组装与依赖注入 |
| `src/training_controller/domain/models.py` | Job、Run、配置、检查点和调度模型 |
| `src/training_controller/domain/states.py` | Run 状态与合法迁移 |
| `src/training_controller/protocol/messages.py` | TPCP 消息模型和常量 |
| `src/training_controller/protocol/codec.py` | JSONL 流式编解码和限制 |
| `src/training_controller/process/session.py` | QProcess、三通道通信和超时 |
| `src/training_controller/services/run_service.py` | 生命周期、状态机、续训和事件路由 |
| `src/training_controller/services/estimator.py` | Step 耗时样本和 ETA |
| `src/training_controller/services/scheduler.py` | 定时任务持久化、恢复和触发 |
| `src/training_controller/storage/database.py` | SQLite 连接与迁移 |
| `src/training_controller/storage/repositories.py` | Job、Run、Metric、Checkpoint、Schedule 仓储 |
| `src/training_controller/ui/main_window.py` | 主界面与整体状态展示 |
| `src/training_controller/ui/config_panel.py` | 脚本、解释器和训练参数输入 |
| `src/training_controller/ui/dashboard.py` | Loss 曲线、进度、ETA 和控制按钮 |
| `src/training_controller/ui/schedule_dialog.py` | 定时任务创建、列表和取消 |
| `sdk/python/training_debugger/client.py` | 训练侧 SDK 与命令分发 |
| `sdk/python/training_debugger/messages.py` | SDK 消息构造与校验 |
| `examples/linear_regression/train.py` | 可控、可暂停、可续训的示例训练程序 |
| `tests/fakes/training_script.py` | 可注入延迟和故障的协议测试脚本 |
| `docs/protocol/tpcp-1.0.md` | 面向训练程序作者的协议文档 |
| `docs/protocol/python-sdk.md` | SDK 接入指南 |

## 6. 分阶段实施任务

### Task 1: 项目骨架、领域模型与协议编解码

**Files:**
- Create: `pyproject.toml`
- Create: `src/training_controller/domain/models.py`
- Create: `src/training_controller/domain/states.py`
- Create: `src/training_controller/protocol/messages.py`
- Create: `src/training_controller/protocol/codec.py`
- Test: `tests/protocol/test_codec.py`
- Test: `tests/domain/test_states.py`

**Interfaces:**
- Produces: `Command`、`Event`、`RunConfig`、`CheckpointRef`、`RunState`。
- Produces: `encode_command(command: Command) -> bytes`、`EventDecoder.feed(data: bytes) -> list[Event]`。
- Produces: `transition(current: RunState, event_name: str) -> RunState`。

- [ ] **Step 1: 编写失败测试。** 固定合法 Command 的字节输出、跨 chunk 解码、多行解码、1 MiB 限制、NaN/截断/非 JSON 拒绝，以及所有合法和非法状态迁移；包含重复和乱序 `seq` 的判定。
- [ ] **Step 2: 验证测试因接口尚未实现而失败。** 运行 `pytest tests/protocol/test_codec.py tests/domain/test_states.py -v`。
- [ ] **Step 3: 实现最小模型、状态表和流式解码器。** 所有协议常量使用第 3 节的精确字段与错误码，不在编解码层依赖 PySide6。
- [ ] **Step 4: 运行测试并确认全部通过。** 同时验证解码器不会一次返回上一 Run 的 Event。
- [ ] **Step 5: 提交。** 提交骨架、模型、协议和对应测试，提交信息为 `feat: define training control protocol`。

### Task 2: SQLite 持久化与运行记录

**Files:**
- Create: `src/training_controller/storage/database.py`
- Create: `src/training_controller/storage/repositories.py`
- Test: `tests/storage/test_repositories.py`

**Interfaces:**
- Consumes: Task 1 的 `RunConfig`、`CheckpointRef`。
- Produces: `Database.initialize()`、`JobRepository`、`RunRepository`、`MetricRepository`、`CheckpointRepository`、`ScheduleRepository`。
- Produces: Run 的 `parent_run_id`、退出原因和状态历史；Schedule 的执行结果字段。

- [ ] **Step 1: 编写失败测试。** 覆盖建库迁移、Job/Run 父子关系、指标按 Step 查询、完整检查点查询、调度恢复，以及旧 Run 事件不能覆盖新 Run。
- [ ] **Step 2: 运行 `pytest tests/storage/test_repositories.py -v` 并确认失败。**
- [ ] **Step 3: 实现 SQLite Schema 与仓储。** 对 `run_id`、指标 `(run_id, global_step, metric_name)` 和协议 `(run_id, direction, seq)` 建唯一约束；使用事务保存 Run 状态与关联检查点。
- [ ] **Step 4: 重跑测试并确认通过，验证软件重启后数据可读取。**
- [ ] **Step 5: 提交。** 提交信息为 `feat: persist training runs and schedules`。

### Task 3: QProcess 传输与进程监管

**Files:**
- Create: `src/training_controller/process/session.py`
- Create: `tests/fakes/training_script.py`
- Test: `tests/process/test_session.py`

**Interfaces:**
- Consumes: Task 1 的 Command/Event 编解码接口。
- Produces: `ProcessSession.start(interpreter, script, cwd, env) -> None`、`send(command) -> None`、`terminate_confirmed() -> None`。
- Produces: Qt 信号 `event_received(Event)`、`stderr_received(str)`、`process_exited(int)`、`transport_error(str)`。

- [ ] **Step 1: 编写失败测试。** 用 fake 脚本覆盖握手、双向消息、stdout 非协议内容、stderr 日志、10 秒握手超时、15 秒心跳超时、退出码和强制终止。
- [ ] **Step 2: 运行 `pytest tests/process/test_session.py -v` 并确认失败。**
- [ ] **Step 3: 实现 `ProcessSession`。** 使用 QProcess 参数列表启动，不使用 shell；stdout 增量解码，stderr 独立转发，进程退出后刷新残余缓冲并拒绝迟到输出进入其他 Run。
- [ ] **Step 4: 重跑测试并确认通过。** 验证停止等待和强制终止是不同操作，后者不会在无授权路径中自动调用。
- [ ] **Step 5: 提交。** 提交信息为 `feat: supervise training subprocesses`。

### Task 4: RunService 生命周期与检查点续训

**Files:**
- Create: `src/training_controller/services/run_service.py`
- Test: `tests/services/test_run_service.py`

**Interfaces:**
- Consumes: Task 1–3 的模型、状态机、仓储和 `ProcessSession`。
- Produces: `create_job(config) -> str`、`start(job_id) -> str`、`pause(run_id)`、`resume(run_id)`、`stop(run_id, reason)`、`continue_job(job_id) -> str`。
- Produces: 面向 UI 的运行状态、错误和检查点变更信号。

- [ ] **Step 1: 编写失败测试。** 覆盖完整启动流程、重复命令、非法状态、暂停/恢复、正常停止、异常退出、旧 `run_id` 事件隔离、无检查点续训拒绝和有效检查点续训。
- [ ] **Step 2: 运行 `pytest tests/services/test_run_service.py -v` 并确认失败。**
- [ ] **Step 3: 实现 RunService。** 串行化生命周期操作，以 `reply_to` 跟踪 Command；只有收到最终 Event 才提交状态，强制终止不得伪造 `stopped`。
- [ ] **Step 4: 重跑测试并确认通过。** 验证续训生成新 `run_id`、写入 `parent_run_id`，且恢复 Step 小于检查点 Step 时进入 `FAILED`。
- [ ] **Step 5: 提交。** 提交信息为 `feat: control training lifecycle and resume`。

### Task 5: Loss 数据流与 ETA 估算器

**Files:**
- Create: `src/training_controller/services/estimator.py`
- Test: `tests/services/test_estimator.py`
- Test: `tests/services/test_metric_flow.py`

**Interfaces:**
- Consumes: `metric`、`progress` Event 和 Task 2 的指标仓储。
- Produces: `TimeEstimator.observe(progress: ProgressSample) -> Estimate | None`、`reset(run_id)`。
- Produces: `Estimate(remaining_seconds, eta, sample_count)` 和供图表使用的指标序列。

- [ ] **Step 1: 编写失败测试。** 固定 `alpha=0.2`、最少 5 样本、Step 回退/重复、暂停间隔、恢复、`total_steps=null` 和计划停止早于 ETA 的行为。
- [ ] **Step 2: 运行 `pytest tests/services/test_estimator.py tests/services/test_metric_flow.py -v` 并确认失败。**
- [ ] **Step 3: 实现估算与指标路由。** 使用事件接收的单调时钟计算耗时，UTC 时间只用于展示 ETA；指标按 `run_id + global_step + metric_name` 去重，ETA 进度按 `run_id + global_step` 去重。
- [ ] **Step 4: 重跑测试并确认通过。** 固定速度模拟中验证估算逐步收敛，样本不足时返回 `None`。
- [ ] **Step 5: 提交。** 提交信息为 `feat: estimate training completion time`。

### Task 6: 一次性定时开始与停止

**Files:**
- Create: `src/training_controller/services/scheduler.py`
- Test: `tests/services/test_scheduler.py`

**Interfaces:**
- Consumes: Task 4 的 RunService 和 Task 2 的 ScheduleRepository。
- Produces: `ScheduleService.create(schedule) -> str`、`cancel(schedule_id)`、`restore_pending()`、`dispatch(schedule_id)`。
- Produces: `pending / running / succeeded / skipped / failed / missed / cancelled` 调度状态。

- [ ] **Step 1: 编写失败测试。** 使用可控时钟覆盖开始、停止、时区转换、活动 Run 冲突、目标已停止、取消、重启恢复和过期不补跑。
- [ ] **Step 2: 运行 `pytest tests/services/test_scheduler.py -v` 并确认失败。**
- [ ] **Step 3: 实现 ScheduleService。** APScheduler 只负责触发，执行结果写 SQLite；所有训练操作仍通过 RunService，避免第二套生命周期逻辑。
- [ ] **Step 4: 重跑测试并确认通过。** 验证定时停止遵守 60 秒正常停止窗口和强制终止授权。
- [ ] **Step 5: 提交。** 提交信息为 `feat: schedule training start and stop`。

### Task 7: Python Training Debugger SDK 与示例脚本

**Files:**
- Create: `sdk/python/training_debugger/messages.py`
- Create: `sdk/python/training_debugger/client.py`
- Create: `examples/linear_regression/train.py`
- Create: `docs/protocol/tpcp-1.0.md`
- Create: `docs/protocol/python-sdk.md`
- Test: `tests/sdk/test_client.py`

**Interfaces:**
- Consumes: TPCP 1.0 全部约定。
- Produces: `TrainingDebugger.handshake(capabilities, parameters_schema)`、`wait_for_start() -> RunConfig`、`poll(global_step)`、`report_metric(...)`、`report_progress(...)`、`report_checkpoint(...)`、`complete()`、`fail(error)`。
- Produces: 安全点回调 `on_pause`、`on_resume`、`on_checkpoint`；`poll` 在暂停期间等待 resume/stop，正常停止通过专用异常退出训练循环。

- [ ] **Step 1: 编写失败测试。** 覆盖握手、参数校验、后台 stdin 读取、5 秒 heartbeat、安全点暂停、停止检查点回调、完整检查点事件和异常上报。
- [ ] **Step 2: 运行 `pytest tests/sdk/test_client.py -v` 并确认失败。**
- [ ] **Step 3: 实现 SDK 和最小示例。** stdout 由 SDK 独占，第三方日志重定向到 stderr；示例支持学习率、损失函数、暂停、停止、保存与恢复模型/优化器/Step。
- [ ] **Step 4: 运行 SDK 测试与示例自测并确认通过。** 验证停止后续训的首个 Step 与直接连续训练一致。
- [ ] **Step 5: 完成协议与 SDK 文档。** 给出最小接入顺序、安全点要求、检查点要求和 stdout 限制，不绑定具体模型框架。
- [ ] **Step 6: 提交。** 提交信息为 `feat: add training debugger sdk and example`。

### Task 8: 主界面、参数配置与 Loss 仪表盘

**Files:**
- Create: `src/training_controller/ui/main_window.py`
- Create: `src/training_controller/ui/config_panel.py`
- Create: `src/training_controller/ui/dashboard.py`
- Create: `src/training_controller/app.py`
- Test: `tests/ui/test_main_window.py`
- Test: `tests/ui/test_config_panel.py`

**Interfaces:**
- Consumes: RunService、TimeEstimator、仓储查询接口。
- Produces: 主窗口、参数表单、Loss 图、状态/进度/ETA、日志视图和启停控制。

- [ ] **Step 1: 编写失败 UI 测试。** 覆盖必填项和数值范围、标准参数与 `extra` JSON、各状态按钮可用性、Loss 更新、数据不足 ETA、错误展示和无响应提示。
- [ ] **Step 2: 运行 `pytest tests/ui/test_main_window.py tests/ui/test_config_panel.py -v` 并确认失败。**
- [ ] **Step 3: 实现界面与应用组装。** 采用“左侧配置、中央 Loss、顶部状态与控制、底部日志”的单窗口布局；UI 不直接调用 QProcess。
- [ ] **Step 4: 重跑 UI 测试并确认通过。** 检查曲线按 Global Step 排序，切换历史 Run 不影响活动 Run。
- [ ] **Step 5: 手工验证真实界面。** 使用示例脚本完成启动、调参、暂停、继续、停止、续训和异常退出，检查长日志下界面不阻塞。
- [ ] **Step 6: 提交。** 提交信息为 `feat: add training control dashboard`。

### Task 9: 定时任务与历史界面

**Files:**
- Create: `src/training_controller/ui/schedule_dialog.py`
- Modify: `src/training_controller/ui/main_window.py`
- Test: `tests/ui/test_schedule_dialog.py`

**Interfaces:**
- Consumes: ScheduleService、Job/Run/Checkpoint 查询接口。
- Produces: 定时任务创建/取消窗口、下一次触发时间、执行结果和历史 Run 选择。

- [ ] **Step 1: 编写失败测试。** 覆盖过去时间拒绝、时区显示、开始/停止表单、冲突结果、取消、错过任务展示和续训入口禁用条件。
- [ ] **Step 2: 运行 `pytest tests/ui/test_schedule_dialog.py -v` 并确认失败。**
- [ ] **Step 3: 实现调度与历史界面。** 默认时区取系统设置并明确展示；定时停止的“超时后强制终止”默认关闭且需二次确认。
- [ ] **Step 4: 重跑测试并手工验证。** 使用短周期 fake 训练验证到点启动、到点停止、软件重启恢复和过期任务不补跑。
- [ ] **Step 5: 提交。** 提交信息为 `feat: add schedule and run history views`。

### Task 10: 端到端验收、稳定性与 Windows 打包

**Files:**
- Create: `tests/e2e/test_training_workflow.py`
- Create: `packaging/windows.spec`
- Modify: `pyproject.toml`

**Interfaces:**
- Consumes: 前述全部接口。
- Produces: 可重复运行的端到端测试、Windows 可执行程序和最终验收记录。

- [ ] **Step 1: 编写失败端到端测试。** 串联真实 QProcess、SDK 和 SQLite，覆盖配置→训练→Loss→暂停→继续→定时停止→续训→完成，并加入非协议 stdout、无响应、损坏检查点和旧 Run 迟到事件。
- [ ] **Step 2: 运行 `pytest tests/e2e/test_training_workflow.py -v`，确认缺失集成路径导致失败。**
- [ ] **Step 3: 只修复测试暴露的集成问题。** 不通过绕过协议、自动强杀或放宽检查点校验来换取通过。
- [ ] **Step 4: 运行完整验证。** 执行 `pytest -v`，随后进行至少 30 分钟示例训练和连续 20 次启停/暂停/续训；确认无孤儿进程、句柄泄漏、曲线串 Run 或调度重复执行。
- [ ] **Step 5: 执行 UI 验收清单。** 验证 Loss 趋势、全部参数、手动控制、定时控制、ETA、日志、错误提示和历史恢复；记录任何未满足项，不以单元测试替代实际界面验收。
- [ ] **Step 6: 构建并在干净 Windows 环境试运行。** 验证解释器路径、脚本路径、日志目录和 SQLite 可写，软件关闭时不遗留训练进程。
- [ ] **Step 7: 提交。** 提交信息为 `test: verify end-to-end training workflows`。

## 7. 里程碑与交付顺序

| 里程碑 | 对应任务 | 可演示结果 |
|---|---|---|
| M1：协议可用 | Task 1、3 | fake 脚本完成握手和双向通信，异常输出可诊断 |
| M2：生命周期可用 | Task 2、4 | 启动、暂停、继续、停止、检查点续训和状态持久化 |
| M3：监控与自动化可用 | Task 5、6 | Loss 数据流、ETA、定时开始/停止 |
| M4：用户可接入 | Task 7 | SDK、协议文档、示例训练脚本 |
| M5：用户可操作 | Task 8、9 | 完整桌面界面和历史/调度视图 |
| M6：可交付 | Task 10 | 端到端验证、稳定性检查和 Windows 构建 |

## 8. 完成定义

只有同时满足以下条件才视为 V1 完成：

- 五项原始功能均通过真实示例训练程序验证，而非仅通过 mock。
- TPCP 1.0 文档、SDK 行为和控制端解析保持一致，协议测试覆盖版本、异常和兼容规则。
- 暂停/继续与停止/续训语义清晰，任何强制终止都不会被记录为安全停止。
- 调度结果可追踪，重启恢复与过期策略符合计划。
- ETA 明确展示样本不足、暂停和无法估算状态，不输出误导性时间。
- 完整测试、实际 UI 验收、长时间运行和 Windows 试运行均留有结果；已知限制写入发布说明。
