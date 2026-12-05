# Training Process Control Protocol（TPCP）1.0

TPCP 是控制软件与 Python 训练脚本之间的单机、进程内、行分隔 JSON 协议。控制软件负责启动进程、下发命令、维护状态机、持久化运行记录；训练脚本只负责执行训练，并在安全点响应控制命令。

## 1. 传输约定

- 启动形式固定为 `<python解释器> <训练脚本> --control-stdio`，不经过 shell。
- 控制软件向子进程 **stdin** 写入 Command，每行一个 JSON 对象。
- 训练脚本向 **stdout** 写入 Event，每行一个 JSON 对象；stdout 被协议独占。
- **stderr** 是非结构化日志通道，控制软件原样保存并展示，不参与协议解析。
- 单条消息序列化后最大 **1 MiB**。超出限制、空行以外的非 JSON 内容、NaN/Infinity 等非有限浮点数均视为协议错误。
- 时间戳为 UTC ISO 8601（例如 `2026-12-05T10:00:00Z`），ID 使用 UUID 字符串。
- 每个发送方向的 `seq` 从 1 开始严格递增；接收方按 `run_id` 过滤过期或重复消息。
- 接收方忽略未知字段；收到未知 Command 时返回 `error`，收到未知 Event 时记录但不崩溃。
- 大版本不兼容时拒绝握手；1.x 内新增的可选字段不得破坏旧实现。

## 2. 消息信封

| 字段 | Command | Event | 说明 |
|---|---|---|---|
| `protocol` | 必填 | 必填 | 固定为 `tpcp/1.0` |
| `type` | 必填 | 必填 | 分别为 `command` 或 `event` |
| `id` | 必填 | 必填 | 消息唯一 ID（UUID 字符串） |
| `run_id` | 握手前可省略 | 握手前可省略 | 每次进程启动使用新值，握手后必须携带 |
| `seq` | 必填 | 必填 | 各发送方向独立递增 |
| `timestamp` | 必填 | 必填 | UTC 发送时间 |
| `name` | 必填 | 必填 | Command 或 Event 名称 |
| `payload` | 必填 | 必填 | JSON 对象，无数据时使用 `{}` |
| `reply_to` | 不使用 | 可选 | 响应某条 Command 时填写其 `id` |

示例：

```json
{"protocol":"tpcp/1.0","type":"event","id":"6f0c...","run_id":"d1a2...","seq":4,"timestamp":"2026-12-05T10:00:00Z","name":"metric","payload":{"global_step":12,"epoch":1,"metrics":{"loss":0.032}}}
```

## 3. 握手与配置

1. 脚本启动后 **10 秒**内发送 `hello`，携带 `protocol_versions`、`script_name`、`script_version`、`capabilities` 和可选的 `parameters_schema`。
2. 控制软件选择双方都支持的版本，创建新的 `run_id`，发送 `configure`。
3. `configure.payload` 固定包含 `parameters` 和 `resume_from`。自定义超参数全部放在 `parameters.extra` 内。
4. 脚本校验配置：成功发送 `ready`（可携带规范化后的参数），失败发送 `error`（`code=INVALID_CONFIG`）并退出或等待重新配置。
5. 收到 `ready` 后控制软件才发送 `start`。每次继续运行都重新握手，不复用旧进程状态。

标准参数键：

| 键 | 类型 | 说明 |
|---|---|---|
| `learning_rate` | number > 0 | 学习率 |
| `loss_function` | string | 损失函数，例如 `mse`、`mae` |
| `batch_size` | integer >= 1 | 批大小 |
| `epochs` | integer >= 1 | 训练轮数 |
| `max_steps` | integer >= 1，可选 | 最大优化步数 |
| `seed` | integer | 随机种子 |
| `extra` | object | 脚本自定义参数，不得覆盖标准键 |

`resume_from` 为绝对路径或 `null`。

## 4. Command

| 名称 | Payload | 语义 |
|---|---|---|
| `configure` | `parameters`、`resume_from` | 校验并应用配置，不开始训练 |
| `start` | `{}` | 从初始状态或指定检查点开始训练 |
| `pause` | `{}` | 请求在下一个安全点暂停 |
| `resume` | `{}` | 继续同进程内已暂停的训练 |
| `stop` | `reason` | 请求保存检查点并正常结束 |
| `shutdown` | `{}` | 在未训练时退出进程 |

命令先由 `ack` 表示接受（`accepted=true`）或拒绝（`accepted=false`，附 `reason`），最终结果由对应 Event 表示，用 `reply_to` 关联 Command 的 `id`。`ack` 不代表操作已完成。

## 5. Event

| 名称 | 关键 Payload | 语义 |
|---|---|---|
| `hello` | `protocol_versions`、`script_name`、`script_version`、`capabilities`、`parameters_schema` | 协议握手 |
| `ready` | `parameters`（可选） | 配置成功 |
| `ack` | `accepted`、`command`，拒绝时含 `reason` | 确认收到 Command |
| `started` / `resumed` | `global_step` | 训练开始 / 从检查点恢复，携带实际起始 Step |
| `metric` | `global_step`、`epoch`、`metrics` | 上报数值指标；`metrics.loss` 为必填有限数值 |
| `progress` | `global_step`、`total_steps`、`epoch`、`total_epochs` | 上报进度与 ETA 数据；`total_steps` 未知时传 `null` |
| `checkpoint` | `path`、`global_step`、`complete` | 声明检查点；仅 `complete=true` 可用于续训 |
| `paused` | `global_step` | 已在安全点暂停 |
| `stopping` | `reason` | 已开始正常停止流程 |
| `stopped` | `global_step`、`checkpoint_path`、`reason` | 已正常停止 |
| `completed` | `global_step` | 达到训练目标并正常完成 |
| `heartbeat` | `state`、`global_step` | 证明协议通道存活 |
| `error` | `code`、`message`、`retryable`、`details` | 协议、配置或训练错误 |

`global_step` 是跨 Epoch 单调不减的整数（完成的优化步数）。`metric.metrics` 至少包含 `loss`，可包含 `val_loss`、`learning_rate` 等有限数值。

## 6. 状态机与控制语义

- 进程状态：`CONNECTING → CONFIGURING → READY → STARTING → RUNNING`。
- 暂停：`RUNNING → PAUSING → PAUSED`；继续：`PAUSED → RESUMING → RUNNING`。
- 停止：活动状态进入 `STOPPING`，成功后到 `STOPPED`；达到目标到 `COMPLETED`；协议、训练或进程异常到 `FAILED`。
- 非法前驱事件产生明确错误，不得静默跳转。
- 重复的 `pause`、`resume`、`stop` 返回当前状态或拒绝，不得执行两次检查点保存。
- 连续 15 秒没有 `heartbeat` 或其他有效 Event 时标记“无响应”；这不等于训练已停止。
- 正常停止默认等待 60 秒。超时后请求用户确认强制终止；只有预先授权的定时任务可自动执行。
- 被强制终止或异常退出的 Run 不可直接续训。

### 安全点

`pause`、`stop` 只能在一个优化步完成之后生效，保证模型、优化器与 Step 一致。训练脚本必须在每个安全点读取控制命令；在数据加载或单步更新中途不得保存检查点。

## 7. 检查点与续训

- 只有收到完整 `checkpoint` 事件、文件存在且脚本校验通过的检查点才可用于续训。
- 检查点至少应包含模型参数、优化器状态和 `global_step`；需要确定性续训时还应固定数据顺序或保存随机数状态。
- 续训通过 `configure.resume_from` 传入绝对路径，并创建新的 `run_id`，记录 `parent_run_id`。
- 脚本在首次安全点上报 `started` 或 `resumed`，其 `global_step` 不得小于检查点 Step，否则续训失败（`CHECKPOINT_INVALID`）。
- 没有有效检查点时只能从头开始新训练。

## 8. 错误码

| 错误码 | 含义 |
|---|---|
| `PROTOCOL_ERROR` | 非 JSON、超大消息、缺失字段、非法 `seq` 等 |
| `UNSUPPORTED_VERSION` | 无共同支持的协议版本 |
| `INVALID_CONFIG` | 参数缺失、越界或不符合脚本约束 |
| `INVALID_STATE` | 当前状态下不允许该命令 |
| `CHECKPOINT_NOT_FOUND` | 没有可用检查点或路径不存在 |
| `CHECKPOINT_INVALID` | 检查点损坏、格式不符或恢复 Step 回退 |
| `HEARTBEAT_TIMEOUT` | 超过 15 秒无有效消息 |
| `TRAINING_ERROR` | 训练逻辑异常 |
| `INTERNAL_ERROR` | 脚本或 SDK 内部错误 |

每条错误包含可读 `message` 与结构化 `details`。日志不得默认记录环境变量值、数据集内容或用户自定义敏感字段。

## 9. 版本兼容

- `hello.payload.protocol_versions` 必须包含 `tpcp/1.0`。
- 控制软件选择双方都支持的最高版本。
- 1.x 内只允许新增可选字段；删除字段、改变既有语义或改变必填性属于大版本变更。
