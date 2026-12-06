# Training Process Controller：项目架构、核心算法与实施细则

> 文档版本：2026-12-06  
> 对应代码版本：v1.0.0 / TPCP 1.0  
> 读者：维护者、二次开发者、测试与发布人员

本文描述当前代码的实际实现，而不是未来规划。协议字段的规范性定义见 [TPCP 1.0](protocol/tpcp-1.0.md)，训练程序接入步骤见 [训练程序接入指南](protocol/training-integration.md)，日常使用与开发环境见根目录 [README](../README.md)。

## 1. 项目目标与边界

Training Process Controller 是一个 Windows 桌面训练控制器，用 QProcess 启动 Python 训练脚本，通过 stdin/stdout 上的 TPCP 1.0 JSON Lines 协议完成：

- 创建训练 Job，并启动一个训练 Run；
- 暂停、继续、协作式停止；
- 展示 Loss 曲线、Step/Epoch、进度与 ETA；
- 保存完整检查点，并以新 Run 从检查点续训；
- 创建一次性定时开始/停止任务；
- 将配置、状态历史、指标、检查点、调度和协议报文持久化到 SQLite；
- 保留 stderr 原始日志，并对协议错误、无响应、训练异常进行诊断。

V1 的明确边界：

- 同一时刻最多一个活动 Run；
- 单机、本地子进程，不提供远程执行或分布式调度；
- 调度为一次性 `date` 触发，不是 cron 周期任务；
- 训练侧只提供 Python SDK，不绑定 PyTorch、TensorFlow 等框架；
- 不自动恢复应用崩溃时仍在运行的训练进程；
- 强制终止只能来自用户二次确认，或预先授权的定时停止任务。

## 2. 总体分层

```text
┌─────────────────────────────────────────────────────────────┐
│ UI：MainWindow / ConfigPanel / TaskListWidget / Dashboard    │
│     / ScheduleDialog                                        │
│ 只处理用户意图、展示与 Run 选择，不直接操作 QProcess         │
└───────────────────────────┬─────────────────────────────────┘
                            │ Qt signals / public service API
┌───────────────────────────▼─────────────────────────────────┐
│ Services                                                    │
│ RunService：Run 生命周期唯一所有者                           │
│ ScheduleService：一次性调度、恢复、执行结果                   │
│ TimeEstimator：ETA 计算                                      │
└───────────────┬───────────────────────────┬─────────────────┘
                │                           │
┌───────────────▼──────────────┐  ┌─────────▼─────────────────┐
│ Process / Protocol            │  │ Storage                   │
│ ProcessSession：QProcess 传输 │  │ Database：连接/事务/WAL    │
│ EventDecoder：流式 JSONL 解码 │  │ Repositories：领域持久化   │
│ Messages：Pydantic 信封校验   │  │ SQLite schema version=2   │
└───────────────┬──────────────┘  └───────────────────────────┘
                │ stdin / stdout / stderr
┌───────────────▼─────────────────────────────────────────────┐
│ 独立训练子进程                                               │
│ 用户训练代码 + training_debugger SDK 或自实现 TPCP           │
│ 主训练线程 + stdin reader 线程 + heartbeat 线程              │
└─────────────────────────────────────────────────────────────┘
```

关键依赖方向：

1. `domain` 和 `protocol/messages.py` 不依赖 Qt UI；
2. `process` 只负责传输与协议解码，不决定 Run 生命周期；
3. `services` 组合传输、状态机和仓储，UI 不得绕过它修改运行状态；
4. `storage` 不理解 Qt 信号，也不启动训练；
5. `sdk/python/training_debugger` 是训练进程的独立副本，只使用 Python 标准库，不能反向依赖控制器包。

## 3. 模块职责

| 模块 | 文件 | 职责 |
|---|---|---|
| 应用入口 | `src/training_controller/app.py` | 创建 QApplication、数据库、RunService、ScheduleService、MainWindow；恢复 pending 调度；退出时释放资源 |
| 领域模型 | `domain/models.py` | JobConfig、RunConfig、Job、Run、MetricPoint、CheckpointRef、Schedule；UTC 与数值约束 |
| 状态机 | `domain/states.py` | RunState、合法迁移、自转移事件、终态判断、非法迁移异常 |
| 协议模型 | `protocol/messages.py` | 信封、Command/Event payload、错误码、有限浮点校验、1 MiB 常量 |
| 协议编解码 | `protocol/codec.py` | UTF-8 JSONL 增量解码、版本检查、Run 隔离、seq 检查、消息长度限制 |
| 进程传输 | `process/session.py` | 无 shell 启动、stdin 写入、stdout/stderr 读取、握手/心跳计时器、退出与强制终止 |
| 生命周期 | `services/run_service.py` | 创建/启动/暂停/继续/停止/续训；持久化状态；指标、ETA、检查点和协议日志路由 |
| ETA | `services/estimator.py` | 每 Run 的秒/步 EWMA、暂停排除、样本不足处理 |
| 调度 | `services/scheduler.py` | APScheduler 一次性任务、Qt 队列分发、missed/skipped/failed 结果、停止超时授权 |
| 数据库 | `storage/database.py` | 单连接、RLock、事务、外键、WAL、`PRAGMA user_version` |
| 仓储 | `storage/repositories.py` | Job/Run/Metric/Checkpoint/Schedule/ProtocolLog/TaskList 的查询与写入 |
| 配置面板 | `ui/config_panel.py` | 解释器、脚本、工作目录、标准参数和 extra JSON 校验 |
| 任务列表 | `ui/task_list.py` | 任务展示与选中、添加/加载/更新/删除/排序意图信号、第一项标记与顺序锁 |
| 仪表盘 | `ui/dashboard.py` | Loss 曲线、Step/Epoch、进度、ETA、控制对象、控制按钮、错误与无响应提示 |
| 主窗口 | `ui/main_window.py` | 固定第一项控制、任务列表操作与脏表单保护、历史 Run 只读切换、日志、定时任务列表 |
| 调度对话框 | `ui/schedule_dialog.py` | 当前任务列表选择、顺序标签、本地时间输入、UTC 转换、强制终止二次确认 |
| 训练 SDK | `sdk/python/training_debugger/` | 训练侧握手、命令读取、心跳、安全点、指标/检查点/完成上报 |
| 示例 | `examples/linear_regression/train.py` | 纯 Python 动量 SGD 示例，支持暂停、停止、周期检查点与确定性续训 |
| Windows 打包 | `packaging/windows.spec` | PyInstaller one-folder GUI 构建 |

## 4. 核心对象与数据关系

### 4.1 Job 与 Run

- **Job**：可复用的训练配置，包括名称、解释器、脚本、工作目录、环境变量和训练参数。
- **Run**：一次真实进程执行，保存配置快照、状态、开始/结束时间和退出原因。
- 一个 Job 可有多个 Run；续训 Run 通过 `parent_run_id` 指向来源 Run，通过 `resume_from` 记录检查点路径。
- Run 创建时复制 JobConfig，因此后续界面配置变化不会改写历史 Run 的解释。

### 4.2 RunConfig

标准字段：

| 字段 | 约束 |
|---|---|
| `learning_rate` | 有限浮点数，> 0 |
| `loss_function` | 非空字符串 |
| `batch_size` | 整数，>= 1 |
| `epochs` | 整数，>= 1 |
| `max_steps` | 可空；非空时整数 >= 1 |
| `seed` | 控制端模型可空；当前 Python SDK 要求整数 |
| `extra` | JSON 对象，自定义参数，不得覆盖标准键 |

`interpreter`、`script`、`working_dir` 以参数数组交给 QProcess，绝不拼接 shell 命令。环境变量通过 `QProcessEnvironment` 注入；默认日志不记录环境变量值。

### 4.3 CheckpointRef

检查点记录包含 `run_id`、`path`、`global_step`、`complete`、`created_at`。只有同时满足以下条件才允许续训：

1. 数据库中存在 `complete=true` 记录；
2. 路径为绝对路径；
3. 文件仍存在；
4. 新进程握手后报告的实际起始 Step 不小于检查点 Step。

条件 4 不满足时标记 `CHECKPOINT_INVALID`，Run 进入 FAILED，不得静默回退训练进度。

### 4.4 任务列表与第一项不变量

`task_list(job_id, position, added_at)` 是 Job 的显式工作集，`position=0` 即第一项。它不自动包含所有历史 Job；用户通过“添加任务”把当前表单配置保存为一条任务，保存动作不启动训练。

- 右侧开始、从检查点继续、暂停、恢复、停止、强制终止只解析任务列表第一项，与选中行、表单草稿和历史选择无关；
- `RunService.start()` 和 `continue_job()` 在服务层校验目标必须是第一项，防止绕过 UI 或调度直接创建非第一项的活动 Run；
- 活动 Run 的任务必须在第一项；若活动 Run 的任务被移出列表则拒绝该操作；
- 任务列表第一项可被删除的前提是该任务没有活动 Run 且没有 pending 调度；
- 删除任务只删除 `task_list` 条目及 Job 配置，Run、指标、检查点和协议日志保留，因此历史仍可查看；
- 存在活动 Run 或未完全退出的会话时，禁止移动、置顶和删除当前任务，`order_locked` 由 `RunService._active is not None` 派生；
- 更新任务配置只写 Job，不回写已开始的 Run 快照；活动任务不可更新；
- 定时任务只能引用当前任务列表成员，历史 Job 不能被新建调度选中。

## 5. 状态机

### 5.1 状态集合

```text
CONNECTING → CONFIGURING → READY → STARTING → RUNNING → COMPLETED
                         │             │          │
                         │             │          ├→ PAUSING → PAUSED
                         │             │          │                 │
                         │             │          │                 ├→ RESUMING → RUNNING
                         │             │          │                 └→ STOPPING
                         │             │          └→ STOPPING → STOPPED
                         │             └→ STOPPING
                         └→ FAILED（配置/协议/训练/进程异常）
```

`STOPPED`、`COMPLETED`、`FAILED` 为终态。

### 5.2 迁移规则

- `hello` 只允许从 CONNECTING 进入 CONFIGURING；
- `ready` 后控制端自动执行 READY → STARTING，并发送 `start`；
- `started` 或 `resumed` 使 STARTING 进入 RUNNING；
- 用户请求 `pause` 先进入 PAUSING，收到训练侧 `paused` 才进入 PAUSED；
- 用户请求 `resume` 先进入 RESUMING，收到 `resumed` 才回到 RUNNING；
- 用户请求 `stop` 先进入 STOPPING，收到 `stopped` 才进入 STOPPED；
- `metric`、`progress`、`checkpoint`、`heartbeat`、`ack` 是允许的自转移事件，只在活动训练状态中接受；
- 非法前驱不执行隐式纠正，记录 `INVALID_STATE` 并保持严格状态语义。

### 5.3 终态与进程退出分离

Run 进入终态与 QProcess 完全退出是两个事件：

1. 收到 `stopped` 或 `completed` 后，RunService 持久化终态并发出 `run_finished`；
2. 随后进程退出，ProcessSession 清理传输资源；
3. RunService 清除 `_active`，发出 `run_session_closed`；
4. UI 收到该信号后刷新续训按钮。

因此“看到 STOPPED”不等于“可以立即启动下一个进程”。V1 必须等活动会话真正关闭，避免一个 Job 同时存在两个训练进程。

## 6. 进程与协议传输算法

### 6.1 启动

实际启动参数为：

```text
[interpreter, script, --control-stdio]
```

并设置 `working_dir` 与显式环境覆盖。QProcess 使用分离的 stdout/stderr 通道。

### 6.2 握手与超时

- 子进程启动后 10 秒内必须收到 `hello`；
- 无共同 `tpcp/1.0` 版本时以 `UNSUPPORTED_VERSION` 失败；
- 控制端发送 `configure`，训练侧返回 `ready` 后才发送 `start`；
- 启动失败、异常退出、无效握手均不会被记录为安全停止。

### 6.3 流式 JSONL 解码

EventDecoder 使用增量字节缓冲区：

1. 追加 QProcess 读到的 bytes；
2. 按 `\n` 切分完整行；
3. 跳过空行；
4. 对每行执行 UTF-8 解码、JSON object 校验、协议版本校验、Pydantic 信封校验；
5. 检查 run_id 是否属于当前 Run；
6. 检查 seq 是否严格大于该 Run 的上一条 seq；
7. 递归拒绝 NaN/Infinity，并校验具名 payload；
8. 返回本批次完整 Event 列表。

约束：

- 单行序列化后最大 1 MiB，包括没有换行但持续增长的缓冲区；
- EOF 时仍有非空半行，报告截断消息；
- 一行解码失败时，之前已解码的 Event 通过 `ProtocolError.pending_events` 保留；
- 其他 run_id 的迟到事件被拒绝，并记录收到/期望的 Run ID；
- stdout 被协议独占，训练日志必须写 stderr。

### 6.4 心跳与无响应

- SDK 默认每 5 秒发送 heartbeat；
- 控制端连续 15 秒未收到 heartbeat 或其他有效 Event 时报告 `HEARTBEAT_TIMEOUT`；
- 无响应只产生提示，不自动把 Run 改成 STOPPED，也不自动 kill；
- 后续任意有效 Event 会重置心跳计时器。

## 7. RunService 生命周期算法

### 7.1 开始训练

1. 校验 Job 存在且没有活动 Run；
2. 创建 CONNECTING Run 并写状态历史；
3. 创建 ProcessSession、停止超时 QTimer、命令 seq 与 pending ack 表；
4. 连接传输信号；
5. 启动 QProcess；
6. 按 hello → configure → ready → start → started/resumed 推进状态；
7. 将每个输入/输出报文写入 `protocol_log`。

### 7.2 暂停与继续

- 暂停只允许 RUNNING；
- 继续只允许 PAUSED；
- 控制命令先 ack，ack 仅表示接收，不表示暂停/停止完成；
- 训练侧在优化步安全点执行 pause，暂停期间不执行新优化步；
- 停止请求优先于暂停，暂停中也可停止。

### 7.3 协作式停止

1. 从 STARTING/RUNNING/PAUSING/PAUSED/RESUMING 进入 STOPPING；
2. 发送 `stop(reason)`，启动默认 60 秒停止计时器；
3. 训练侧在安全点保存检查点，发送完整 `checkpoint`，再发送 `stopped`；
4. 控制端将 STOPPED、结束时间、退出原因和检查点写入同一事务；
5. 等待 QProcess 退出并关闭活动会话。

停止超时不等于停止成功：

- 手动停止：UI 显示“强制终止”按钮，必须用户二次确认；
- 定时停止且 `force_terminate_on_timeout=false`：保留超时结果，不自动 kill；
- 定时停止且预先授权：由 ScheduleService 调用 `force_terminate`。

强制终止或异常退出属于 FAILED/异常原因，不得伪装成 STOPPED，也不得作为安全续训来源。

### 7.4 检查点续训

1. 根据 Job 查询最新可用完整检查点；
2. 检查绝对路径与文件存在性；
3. 新建 Run，而不是复用旧 Run 或旧进程；
4. 设置 `parent_run_id`、`resume_from`、`expected_min_step`；
5. 重新执行完整握手，通过 `configure.resume_from` 传路径；
6. 训练侧加载模型、优化器、Step 和必要的数据顺序状态；
7. 首个安全点发送 `resumed(global_step)`；
8. 控制端校验 Step 不回退后进入 RUNNING。

## 8. ETA 核心算法

ETA 使用每个 Run 独立的“秒/步”指数加权移动平均（EWMA）。

设相邻有效进度点为 `(s₁,t₁)`、`(s₂,t₂)`，其中时间来自 `time.monotonic()`：

```text
instant = (t₂ - t₁) / (s₂ - s₁)
ema ← instant                                  首个样本
ema ← α · instant + (1 - α) · ema              后续样本
remaining = max(0, total_steps - s₂) · ema
eta = utc_now() + remaining
```

当前参数：

- `α = 0.2`；
- 最少 5 个有效间隔样本；
- `total_steps=null` 时不输出数值 ETA；
- 暂停/停止/终态时清除时间点基线但保留已有统计，恢复后的第一段不计入暂停时长；
- 相同 Step 不重复采样；
- Step 回退时清除该 Run 的估算统计，防止旧进度污染；
- 计划停止早于自然 ETA 时，只提供比较结果，不把 ETA 强行截断到计划停止时间。

UI 状态：

| 条件 | 展示 |
|---|---|
| 样本不足或 total_steps 未知 | 数据不足 |
| PAUSED/STOPPING | 已暂停 |
| 有有效估算 | 剩余时长与本地预计结束时间 |

## 9. 指标与 Loss 曲线

### 9.1 持久化

`metric` 可包含多个有限数值字段，但必须有 `loss`。每个字段拆成一行，约束为：

```text
UNIQUE(run_id, global_step, metric_name)
```

写入使用 `INSERT OR IGNORE`，避免重复 Event 覆盖历史值。只有实际插入新行时才发 UI 更新信号。

### 9.2 曲线排序与去重

LossChart 使用二分查找维护按 global_step 排序的数组：

- 新 Step 插入正确位置；
- 相同 Step 更新内存中的显示值；
- 历史 Run 切换时从 SQLite 重建整条曲线；
- 实时信号只有在 `run_id == 当前查看 Run` 时才更新图表。

这同时解决乱序到达、重复刷新和查看历史时被活动 Run 污染的问题。

## 10. 调度算法

ScheduleService 使用 APScheduler BackgroundScheduler，但**不在调度线程直接操作 QProcess**：

```text
APScheduler 工作线程
  → dispatch_requested.emit(schedule_id)
  → Qt QueuedConnection
  → 主线程 _deliver()
  → dispatch()
  → RunService
```

### 10.1 状态与结果

调度状态：`pending`、`running`、`succeeded`、`skipped`、`failed`、`missed`、`cancelled`。

新建调度时，`ScheduleService.create()` 要求 Job 仍是任务列表成员；历史 Job 即使存在也返回 INVALID_CONFIG。

定时开始：

- 有活动 Run：skipped，不改变任务顺序；
- Job 已不在任务列表：skipped，不启动；
- Job 不是第一项且当前无活动 Run：先 `promote_task()` 置顶，成功后再启动；
- 置顶失败：failed，不启动；
- 置顶成功但启动失败：failed，已完成的置顶不回滚；
- 成功创建 Run：succeeded，结果记录 run_id。

定时停止：

- Job 不在当前任务列表：skipped，先于活动 Run 查询返回；
- 只停止同一 Job 的活动 Run；
- 其他 Job 正在运行时不允许误停；
- Job 无 Run：failed；
- 最新 Run 为 FAILED：failed；
- 无匹配活动 Run 且不是上述错误：skipped；
- 成功发出停止请求：succeeded，后续超时结果追加到 result_message。

### 10.2 过期与恢复

- 创建时 run_at 已过：直接 missed，不注册 APScheduler job；
- 应用重启时：未来 pending 重新注册；已经过期的 pending 标为 missed；
- 过期任务不补跑，避免重启后突然启动或停止训练；
- 非 pending 调度再次 dispatch 直接返回，防止重复执行；
- 仅 pending 可取消；
- 升级前创建的 pending 调度若其 Job 已不在任务列表，触发时按 skipped 处理，不自动补入列表。

## 11. SQLite 持久化设计

### 11.1 连接与事务

- 一个 `sqlite3.Connection`，`check_same_thread=False`，由 RLock 串行化访问；
- 文件数据库启用 WAL 与外键；
- 写事务使用 `BEGIN IMMEDIATE`，异常回滚；
- 时间统一以带微秒的 UTC ISO 8601 文本保存；
- schema 版本存于 `PRAGMA user_version`，当前为 2；更高版本数据库拒绝由旧程序打开；
- v1 → v2 升级只创建 `task_list` 表，不自动把已有 Job 导入任务列表。

默认 Windows 路径：

```text
%APPDATA%\TrainingController\Training Process Controller\controller.db
```

QStandardPaths 不可用时回退到 `~/.training-controller/controller.db`。

### 11.2 表结构

| 表 | 内容与关键约束 |
|---|---|
| `jobs` | 配置 JSON、名称、创建时间 |
| `runs` | Job 外键、父 Run、配置快照、状态、resume_from、起止时间、退出原因 |
| `run_state_history` | 每次状态写入的追加历史 |
| `metrics` | Run/Step/指标名唯一，支持 loss 及其他有限数值 |
| `checkpoints` | Run+path 唯一，complete、Step、创建时间 |
| `schedules` | 一次性 start/stop、UTC 时间、状态、结果、强制授权 |
| `task_list` | Job 主键、唯一 position、added_at；position=0 是固定控制对象 |
| `protocol_log` | 每 Run 每方向 seq 唯一的原始 JSON 报文 |

所有查询使用参数绑定，不拼接用户输入 SQL。

## 12. UI 结构与展示规则

主窗口由左右 Splitter 组成：

- 左侧：ConfigPanel + TaskListWidget；
- 右侧：历史 Run 选择、Dashboard、一次性调度表、stderr 原始日志。

TaskListWidget 显示 `#`、任务名称、训练脚本和最近状态；第一行加粗并标记“#1 · 当前控制”。选中行只决定加载、更新、删除和移动的目标，不决定控制对象。运行期间移动/置顶/删除当前任务被禁用（`order_locked`）。

按钮可用性由第一项任务与活动 Run 共同派生：

- 开始：无活动 Run（终态 Run 必须已完全退出），且任务列表非空；
- 暂停：活动 Run 为 RUNNING；
- 继续（同进程）：活动 Run 为 PAUSED；
- 停止：活动 Run 为 STARTING/RUNNING/PAUSING/PAUSED/RESUMING；
- 从检查点继续：无活动会话，任务列表第一项的最新 Run 为 STOPPED/COMPLETED，且该任务有存在的完整绝对路径检查点；
- 强制终止：默认隐藏，仅停止超时后出现，并需二次确认。

Dashboard 显示“控制对象: #1 <名称>”。历史切换只读 SQLite，不调用 RunService 修改操作，也不改变续训目标；与第一项任务不一致时显示只读提示。定时开始成功后，窗口自动切换到新创建的活动 Run，避免曲线停留在旧历史。日志视图限制为 5000 个文本块，避免长期运行时无限增长。

定时任务对话框由 `RunService.list_tasks()` 提供选项，标签为 `#序号 名称 (脚本)`，data 为稳定 `job_id`；任务列表为空时主窗口提示“请先在左侧任务列表中添加任务”，不打开空对话框。

## 13. 训练侧 SDK 架构

SDK 只依赖标准库，包含三条执行路径：

1. **训练主线程**：模型训练、checkpoint 写入、调用 `poll()`；
2. **stdin reader daemon 线程**：逐行解析 Command，更新线程安全请求标记；
3. **heartbeat daemon 线程**：每 5 秒上报状态与 Step。

关键设计：

- 构造时把 `sys.stdout` 重定向到 stderr，防止第三方 `print` 污染协议；SDK 自己仍向原始 stdout 写 TPCP；
- 所有 Event 由写锁串行化，seq 单调递增并立即 flush；
- `poll(global_step)` 是唯一控制安全点；
- pause 在 poll 内阻塞，直到 resume/stop；
- stop 在 poll 内执行 checkpoint 回调，发送 checkpoint/stopped，然后抛 `TrainingStopped`；
- started/resumed 延迟到首次 poll，携带脚本真实加载后的 Step；
- close 恢复 stdout 并唤醒等待线程。

## 14. 错误处理原则

| 场景 | 行为 |
|---|---|
| 非 JSON stdout、超大消息、坏 UTF-8 | PROTOCOL_ERROR；保留已解码前缀事件 |
| 不支持协议版本 | UNSUPPORTED_VERSION，Run FAILED |
| 配置不合法 | 训练侧 INVALID_CONFIG，不发送 ready |
| 非法状态命令或事件 | INVALID_STATE，不执行隐式状态跳跃 |
| 无心跳 | HEARTBEAT_TIMEOUT 提示，不自动 kill |
| 无检查点或文件丢失 | CHECKPOINT_NOT_FOUND，禁止续训 |
| 检查点损坏/Step 回退 | TRAINING_ERROR 或 CHECKPOINT_INVALID，Run FAILED |
| 训练代码异常 | 训练侧发送 TRAINING_ERROR，再非零退出 |
| 进程异常退出 | FAILED，退出原因包含 exit code |
| 协作停止超时 | 提示；手动强制需确认，自动强制需预授权 |

日志默认不得记录环境变量值、数据集内容、凭据或敏感 extra 字段。

## 15. 测试架构与当前验证基线

测试分层：

| 层级 | 目录 | 重点 |
|---|---|---|
| 状态机 | `tests/domain` | 合法/非法迁移、自转移、终态 |
| 协议 | `tests/protocol` | 分片、粘包、1 MiB、NaN/Infinity、seq、版本、Run 隔离 |
| 传输 | `tests/process` | 真实 QProcess 与 fake 脚本、握手、stderr、异常退出 |
| 存储 | `tests/storage` | 事务、唯一约束、任务顺序、v1→v2 迁移、UTC |
| 服务 | `tests/services` | 生命周期、指标、ETA、调度、超时与授权 |
| SDK | `tests/sdk` | 握手、配置、poll、暂停、停止、检查点、异常 |
| UI | `tests/ui` | offscreen 控件状态、任务列表、固定第一项控制、历史隔离、调度对话框 |
| 端到端 | `tests/e2e` | 真实 QProcess + SDK + SQLite 完整链路 |

2026-12-06 验证基线：

- 全量自动化测试：267 passed；
- 7 个端到端测试通过，其中真实 UI 验收先添加任务列表第一项再启动；
- 连续 20 次启动/暂停/继续/停止/续训无活动会话残留；
- 30 分钟真实示例训练：1828.8 秒，1753 步检查点停止，续训至 3600 步完成；
- 长跑控制器 RSS 约 51.26–53.54 MB，句柄中位数 258→256，无子进程残留；
- Windows one-folder 包已构建并做当前主机启动/SQLite 写入检查。

尚未完全关闭的发布验收项：第二台干净 Windows 环境试运行、人工 UI 验收。示例在高学习率下可发散，这是训练超参数问题，不应被误判为控制器状态或续训错误。

## 16. 二次开发实施细则

### 16.1 修改协议

1. 先更新 TPCP 文档和 payload 模型；
2. 1.x 只能新增可选字段，不得改变已有字段语义或必填性；
3. 同步修改控制端与 SDK 两份消息实现；
4. 增加编解码、SDK、RunService 与真实端到端测试；
5. 不允许为了让测试通过而放宽 run_id、seq、有限浮点或检查点校验。

### 16.2 修改生命周期

1. 所有状态变化必须经过 `transition()`；
2. UI 只调用公开 Service API，不读改写 `_active` 或 QProcess；
3. 新增控制命令时明确：请求状态、ack、完成 Event、超时、重复命令和退出行为；
4. 进程终态与进程关闭都要测试；
5. 不把 force kill 当作停止成功的捷径。

### 16.3 修改调度

1. APScheduler 回调只发 Qt 信号，业务逻辑回主线程；
2. 所有执行结果必须落库；
3. 保持过期不补跑与非 pending 不重复执行；
4. 定时停止必须校验 Job 归属；
5. 自动强制终止必须保留显式预授权字段。

### 16.4 修改存储

1. 新 schema 使用迁移并递增 `user_version`，不能只改 `CREATE TABLE IF NOT EXISTS`；
2. 保持 UTC、外键、唯一约束和事务边界；
3. 状态与对应检查点需要一致性时必须同事务；
4. 为迁移、回滚和历史数据读取补测试；
5. 不在默认日志中输出完整配置里的敏感值。

### 16.5 修改 UI

1. 展示状态由 Run/Service 派生，不维护第二套业务状态机；
2. 所有实时更新先检查 run_id；
3. 历史查看不得触发训练控制；
4. ETA 必须区分数据不足、暂停和可估算；
5. 用 pytest-qt offscreen 自动化验证控件，同时在发布前补人工界面验收。

### 16.6 测试与提交

```bash
python -m pytest -q
python -m pytest tests/e2e/test_training_workflow.py -v
```

- 常规提交只运行短测试，不把 30 分钟长跑作为默认 CI；
- 长跑、人工 UI、干净 Windows 验收应单独留记录；
- 不提交 `.venv/`、`build/`、`dist/`、数据库、日志、检查点或 `__pycache__`；
- 修改协议、状态机或强制终止语义时，必须附测试证据。

## 17. Windows 构建与发布

构建命令：

```bash
python -m PyInstaller --noconfirm packaging/windows.spec
```

输出：

```text
dist/TrainingController/TrainingController.exe
```

打包策略：

- one-folder，而不是单文件，降低 Qt 插件解压与启动复杂度；
- `console=False`，作为 GUI 程序发布；
- 显式加入 APScheduler 动态模块 hidden imports；
- 排除测试框架、tkinter 和训练机器上可能存在的重型科学计算包，避免将全局 torch/pandas 等误打进控制器；
- 控制器包不包含用户训练解释器、训练脚本和深度学习框架，这些由 JobConfig 指定。

发布检查：

1. 全量 pytest 通过；
2. 真实 SDK 示例的启动/暂停/继续/停止/续训/完成通过；
3. 打包程序可启动，SQLite 目录可写；
4. 在干净 Windows 环境验证解释器与脚本路径；
5. 确认关闭软件不遗留训练进程；
6. 完成人工 UI 清单与长跑；
7. 将已知限制写入发布说明。
