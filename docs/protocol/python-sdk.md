# Python Training Debugger SDK

`training_debugger` 是 TPCP 1.0 的训练侧 SDK，只依赖 Python 标准库。它负责：

- 发送 `hello` 并等待 `configure` / `start`；
- 在后台线程读取控制命令、每 5 秒发送 `heartbeat`；
- 在训练循环的安全点应用暂停与停止；
- 上报 `metric`、`progress`、`checkpoint`、`started`、`resumed`、`completed` 和 `error`。

SDK 不绑定任何模型框架，也不替训练脚本管理数据、模型或优化器状态。

## 1. 获取与导入

SDK 位于仓库的 `sdk/python/`。可以直接把该目录加入 `sys.path`，或把 `sdk/python/training_debugger` 复制/安装到训练环境中：

```python
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk" / "python"))

from training_debugger import TrainingDebugger, TrainingStopped
```

公开导出：`TrainingDebugger`、`TrainingStopped`、`InvalidConfiguration`、`ProtocolError`、`RunConfig`。

## 2. 最小接入顺序

```python
from training_debugger import TrainingDebugger, TrainingStopped

trainer = Trainer()
debugger = TrainingDebugger(
    script_name="my-training",
    script_version="1.0",
    on_checkpoint=lambda step: trainer.save_checkpoint(step),
)

try:
    debugger.handshake(parameters_schema=MY_SCHEMA)
    config = debugger.wait_for_start()      # 返回 RunConfig
    trainer.configure(config)               # 应用学习率、损失函数、resume_from 等
    debugger.poll(trainer.global_step)      # 首个安全点：发送 started 或 resumed

    while trainer.global_step < trainer.total_steps:
        loss = trainer.train_step()
        debugger.report_metric(trainer.global_step, {"loss": loss}, epoch=trainer.epoch)
        debugger.report_progress(
            trainer.global_step,
            total_steps=trainer.total_steps,
            epoch=trainer.epoch,
            total_epochs=config.epochs,
        )
        debugger.poll(trainer.global_step)  # 每个安全点读取 pause/stop

    debugger.complete(trainer.global_step)
except TrainingStopped as exc:
    print(f"stopped: {exc.reason} at step {exc.global_step}")
finally:
    debugger.close()
```

必须使用 `--control-stdio` 启动脚本。SDK 会独占 stdout；构造 `TrainingDebugger` 且不注入 `stdout` 时，`sys.stdout` 会被重定向到 stderr，因此第三方库的 `print` 不会污染协议流。`close()` 会恢复原始 stdout。

## 3. 关键接口

### `TrainingDebugger(...)`

| 参数 | 说明 |
|---|---|
| `script_name` / `script_version` | 在 `hello` 中上报 |
| `capabilities` | 默认 `["pause", "resume", "stop", "checkpoint"]` |
| `on_pause(step)` | 安全点暂停后、发送 `paused` 前调用 |
| `on_resume(step)` | 恢复训练前调用，之后发送 `resumed` |
| `on_checkpoint(step)` | 收到停止命令后调用；应写入检查点并返回路径 |
| `heartbeat_interval` | 默认 5 秒 |
| `stdin` / `stdout` / `stderr` | 仅测试或嵌入场景需要覆盖 |

### `handshake(capabilities=None, parameters_schema=None)`

发送 `hello` 并启动后台读取/心跳线程。每个训练进程只调用一次。

### `wait_for_start(timeout=None) -> RunConfig`

等待 `configure`。SDK 会校验 `parameters` 与 `resume_from`：

- 标准参数必须存在且满足类型/范围要求；
- `extra` 不得覆盖标准键，值必须是有限 JSON 数值/结构；
- `resume_from` 必须是绝对路径或 `null`。

校验成功时发送 `ready`，失败时发送 `ack accepted=false` 与 `error(INVALID_CONFIG)`，并在调用线程抛出 `InvalidConfiguration`。随后等待 `start`，超时抛出 `TimeoutError`，通道关闭抛出 `TrainingStopped`。

`RunConfig` 字段：`learning_rate`、`loss_function`、`batch_size`、`epochs`、`seed`、`max_steps`、`extra`、`resume_from`。

### `poll(global_step) -> int`

**唯一的控制命令处理点。** 必须在每个优化步结束后调用。

- 首次调用发送 `started`（`resume_from=null`）或 `resumed`（存在检查点），并携带传入的实际 Step。这样续训 Step 以脚本真正加载的位置为准。
- 存在 `pause` 请求时：调用 `on_pause`，发送 `paused`，阻塞直到 `resume` 或 `stop`（此时不执行新的优化步）。
- 存在 `stop` 请求时：发送 `stopping`，调用 `on_checkpoint`，发送完整 `checkpoint` 事件与 `stopped`，然后抛出 `TrainingStopped`。
- 返回当前 Step。

### 上报接口

| 方法 | 说明 |
|---|---|
| `report_metric(global_step, metrics, epoch=0)` | `metrics` 必须包含有限数值 `loss` |
| `report_progress(global_step, total_steps=None, epoch=None, total_epochs=None)` | `total_steps=null` 时控制端不显示数值 ETA |
| `report_checkpoint(path, global_step, complete=True)` | `path` 应为绝对路径；仅 `complete=true` 可续训 |
| `complete(global_step=None)` | 正常完成并停止心跳 |
| `fail(code, message, retryable=False, details=None)` | 上报训练错误并停止心跳 |

## 4. 安全点与检查点要求

- 在数据加载、单步更新或保存文件的一半时不得调用 `poll`；应在一步完全结束后调用。
- `on_checkpoint` 返回前必须把检查点完整写入磁盘，并返回绝对路径。返回 `None` 表示没有可续训检查点，控制端不会记录。
- 检查点至少包含模型参数、优化器状态和 `global_step`。若训练依赖随机数据顺序，还应恢复随机数状态，或使用与 Step 绑定的确定性采样。
- 续训时 `global_step` 不得小于检查点 Step；否则控制端标记 `CHECKPOINT_INVALID`。
- 暂停与停止不会中断单步更新；长时间单步的训练应自行把单步拆分成更短的安全点，否则响应会变慢。

## 5. 异常与退出

| 异常 | 场景 |
|---|---|
| `TrainingStopped` | 正常停止、暂停中被停止、控制通道关闭 |
| `InvalidConfiguration` | `configure` 参数不合法 |
| `TimeoutError` | `wait_for_start` 等待 `configure` / `start` 超时 |
| `ProtocolError` | 收到的 Command 不符合 TPCP（非命令、坏 JSON、非法 `seq` 等） |

`TrainingStopped.checkpoint_path` 为停止时保存的检查点路径（可能为 `None`），`global_step` 为停止 Step。捕获后应正常退出进程（通常返回码 0）。

未捕获异常时，应调用 `fail("TRAINING_ERROR", str(exc))` 再退出；SDK 的 `close()` 负责恢复 stdout。

## 6. 示例

完整示例见 `examples/linear_regression/train.py`：

```bash
python examples/linear_regression/train.py --control-stdio --checkpoint-dir checkpoints
```

示例实现纯 Python 线性回归（动量 SGD），支持 MSE/MAE、暂停/继续、周期检查点、停止检查点和从检查点续训。数据集与批顺序由 `seed` 确定性生成，因此续训后的下一个 Step 与不中断训练一致。
