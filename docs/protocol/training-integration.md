# 训练程序接入指南：TPCP 1.0 协议框架

> 面向对象：需要把现有 Python 训练脚本接入 Training Process Controller 的开发者。  
> 推荐方式：使用仓库自带的 `training_debugger` SDK。  
> 规范参考：[TPCP 1.0](tpcp-1.0.md)、[Python SDK 参考](python-sdk.md)。

## 1. 接入后的进程关系

控制器不 import 你的训练代码，而是启动一个独立进程：

```text
控制器 Python 进程
  └─ QProcess：你的 Python 解释器 + 你的训练脚本 + --control-stdio
       stdin  ← Command JSONL
       stdout → Event JSONL（协议独占）
       stderr → 普通训练日志
```

训练脚本必须做到：

1. 接受 `--control-stdio` 参数；
2. 启动后 10 秒内完成协议握手；
3. 每个优化步结束后提供控制安全点；
4. 用 stdout 发送协议 Event，且立即 flush；
5. 用 stderr 输出人类可读日志；
6. 支持完整检查点保存与恢复；
7. 正常停止/完成后退出进程。

任何框架都可以接入，包括纯 NumPy、PyTorch、TensorFlow、JAX 或自定义训练循环。控制器不依赖这些框架。

## 2. 两种接入方式

| 方式 | 适用场景 | 责任 |
|---|---|---|
| Python SDK（推荐） | Python 3.11+ 训练脚本，希望少写协议代码 | SDK 处理握手、线程、心跳、seq、pause/stop；你处理模型与检查点 |
| 原生 TPCP | 不能引入 SDK，或需要完全自定义传输 | 你实现信封、JSONL、线程/心跳、命令校验、安全点和全部 Event |

即使使用 SDK，模型、数据加载、优化器、混合精度状态、随机数状态和检查点格式仍由训练项目负责。

## 3. 使用 Python SDK 接入

### 3.1 获取 SDK

SDK 位于：

```text
sdk/python/training_debugger/
```

它只使用 Python 标准库。可以将 `sdk/python` 加入训练环境的 `PYTHONPATH`，或把 `training_debugger` 包复制到你的训练项目。

```python
from training_debugger import (
    InvalidConfiguration,
    RunConfig,
    TrainingDebugger,
    TrainingStopped,
)
```

### 3.2 最小结构

以下代码假设 `my_training.Trainer` 是你的训练实现，提供 `train_step()`、`save_checkpoint()` 和 `load_checkpoint()`：

```python
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from training_debugger import TrainingDebugger, TrainingStopped
from my_training import Trainer


def run(checkpoint_dir: Path) -> int:
    checkpoint_dir = checkpoint_dir.resolve()
    checkpoint_dir.mkdir(parents=True, exist_ok=True)
    holder: dict[str, Trainer] = {}

    def save_checkpoint(step: int) -> str:
        return holder["trainer"].save_checkpoint(step, checkpoint_dir)

    debugger = TrainingDebugger(
        script_name="my-training",
        script_version="1.0",
        capabilities=["pause", "resume", "stop", "checkpoint"],
        on_checkpoint=save_checkpoint,
        heartbeat_interval=5.0,
    )

    try:
        debugger.handshake(parameters_schema={
            "type": "object",
            "properties": {
                "learning_rate": {"type": "number", "exclusiveMinimum": 0},
                "batch_size": {"type": "integer", "minimum": 1},
                "epochs": {"type": "integer", "minimum": 1},
                "max_steps": {"type": "integer", "minimum": 1},
                "seed": {"type": "integer"},
                "extra": {"type": "object"},
            },
        })
        config = debugger.wait_for_start()

        trainer = Trainer(config)
        if config.resume_from:
            trainer.load_checkpoint(config.resume_from)
        holder["trainer"] = trainer

        # 第一个安全点：发送 started 或 resumed，Step 来自真实模型状态。
        debugger.poll(trainer.global_step)

        while trainer.global_step < trainer.total_steps:
            loss = trainer.train_step()
            debugger.report_metric(
                trainer.global_step,
                {"loss": float(loss)},
                epoch=trainer.epoch,
            )
            debugger.report_progress(
                trainer.global_step,
                total_steps=trainer.total_steps,
                epoch=trainer.epoch,
                total_epochs=config.epochs,
            )
            debugger.poll(trainer.global_step)

        debugger.complete(trainer.global_step)
        return 0
    except TrainingStopped as exc:
        print(
            f"stopped at step {exc.global_step}: {exc.reason}; "
            f"checkpoint={exc.checkpoint_path}",
            file=sys.stderr,
        )
        return 0
    except Exception as exc:
        debugger.fail("TRAINING_ERROR", str(exc))
        print(f"training failed: {exc}", file=sys.stderr)
        return 1
    finally:
        debugger.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--control-stdio", action="store_true", required=True)
    parser.add_argument("--checkpoint-dir", default="checkpoints")
    args = parser.parse_args()
    return run(Path(args.checkpoint_dir))


if __name__ == "__main__":
    raise SystemExit(main())
```

完整可运行实现可参考 `examples/linear_regression/train.py`。

### 3.3 调用顺序不能改变

```text
TrainingDebugger(...)
  → handshake(...)
  → wait_for_start()
  → 创建/恢复 Trainer
  → poll(actual_step)
  → train_step()
  → report_metric()
  → report_progress()
  → poll(actual_step)
  → ...循环...
  → complete()
  → close()
```

注意：

- `handshake()` 每进程只能调用一次；
- `wait_for_start()` 在收到合法 configure 后发送 ready，再等待 start；
- 首次 `poll()` 才发送 started/resumed，不能在加载检查点前虚报 Step；
- `poll()` 应放在优化器更新和指标计算完成之后；
- `close()` 应放在 finally 中。

## 4. 标准配置协议

控制器发送的 configure 结构：

```json
{
  "parameters": {
    "learning_rate": 0.001,
    "loss_function": "mse",
    "batch_size": 32,
    "epochs": 10,
    "max_steps": 10000,
    "seed": 7,
    "extra": {
      "model_name": "resnet18",
      "weight_decay": 0.0001
    }
  },
  "resume_from": null
}
```

规则：

- `learning_rate`：有限数值，> 0；
- `loss_function`：非空字符串；
- `batch_size`、`epochs`：整数 >= 1；
- `max_steps`：整数 >= 1 或 null；
- 当前 Python SDK 要求 `seed` 为整数；
- 自定义参数只能放 `extra`，不能添加新的顶层标准键；
- `extra` 只能包含 JSON 值，浮点数必须有限；
- `resume_from` 必须是绝对路径或 null；
- 配置不合法时返回 `ack(accepted=false)` 和 `error(INVALID_CONFIG)`，不得发送 ready。

建议训练脚本额外校验：模型名称、设备、精度、数据目录、checkpoint 兼容性和自定义 extra 字段。`parameters_schema` 用于声明能力，但不能替代训练侧真实校验。

## 5. TPCP 消息信封

每个 JSON 对象一行，UTF-8 编码，序列化后不超过 1 MiB。

```json
{
  "protocol": "tpcp/1.0",
  "type": "event",
  "id": "8f6a7f58-5a0f-4a0c-a8ec-0cf33b29575f",
  "run_id": "d1a2f6f4-36a9-4dd1-9063-4e15af33b256",
  "seq": 6,
  "timestamp": "2026-12-06T10:00:00Z",
  "name": "metric",
  "payload": {
    "global_step": 12,
    "epoch": 1,
    "metrics": {"loss": 0.032}
  }
}
```

| 字段 | 规则 |
|---|---|
| `protocol` | 固定 `tpcp/1.0` |
| `type` | 控制端→训练端为 `command`；训练端→控制端为 `event` |
| `id` | 每条消息唯一，推荐 UUID |
| `run_id` | hello 前可省略；configure 之后必须绑定当前 Run |
| `seq` | 每个发送方向从 1 开始严格递增，不得重复或回退 |
| `timestamp` | UTC ISO 8601，推荐 `Z` 后缀 |
| `name` | Command/Event 名称 |
| `payload` | JSON object，无字段时用 `{}` |
| `reply_to` | Event 可选；响应 Command 时填该 Command 的 id |

未知信封字段应忽略。大版本不兼容必须拒绝握手，不能按“尽量解析”继续运行。

## 6. Command 与 Event 框架

### 6.1 控制端命令

| Command | Payload | 训练端动作 |
|---|---|---|
| `configure` | `parameters`、`resume_from` | 校验配置，不开始训练 |
| `start` | `{}` | 允许训练循环启动 |
| `pause` | `{}` | 在下一安全点暂停 |
| `resume` | `{}` | 离开同进程暂停状态 |
| `stop` | `reason` | 在下一安全点保存检查点并正常退出 |
| `shutdown` | `{}` | 未训练时关闭进程 |

### 6.2 训练端事件

| Event | 必填关键字段 | 发送时机 |
|---|---|---|
| `hello` | 协议版本、脚本名/版本、capabilities | 进程启动后 10 秒内 |
| `ack` | accepted、command；拒绝时 reason | 收到 Command 后 |
| `ready` | parameters，可为空对象 | 配置校验成功后 |
| `started` | global_step | 新训练的首个安全点 |
| `resumed` | global_step | 检查点恢复后的首个安全点，或同进程 pause→resume 完成时 |
| `metric` | global_step、epoch、metrics.loss | 每个需要展示的指标点 |
| `progress` | global_step、total_steps，可含 epoch 信息 | 每个需要更新进度/ETA 的点 |
| `checkpoint` | path、global_step、complete | 文件完整写入并关闭后 |
| `paused` | global_step | 已停止执行新优化步 |
| `stopping` | reason | 开始协作停止流程 |
| `stopped` | global_step、checkpoint_path、reason | 停止清理完成 |
| `completed` | global_step | 达到训练目标 |
| `heartbeat` | state、global_step | 周期性证明协议通道存活 |
| `error` | code、message、retryable、details | 配置、协议或训练错误 |

`ack` 不是完成通知。例如收到 pause 后先 ack，真正暂停时再发 paused。

## 7. 推荐时序

### 7.1 新训练

```text
训练端                         控制端
  | -- hello ------------------> |
  | <---------------- configure |
  | -- ack(configure) ---------> |
  | -- ready ------------------> |
  | <---------------------- start |
  | -- ack(start) -------------> |
  | -- started(step=0) --------> |
  | -- metric/progress --------> |
  | -- checkpoint(complete) ---> |
  | -- completed(step=N) ------> |
  | -- 进程退出码 0 ------------> |
```

### 7.2 暂停与同进程继续

```text
控制端 pause → 训练端 ack
训练端在安全点暂停 → paused(step)
训练端不执行新优化步，但保持 stdin/heartbeat 工作
控制端 resume → 训练端 ack
训练端恢复前发送 resumed(step) → 继续训练
```

### 7.3 停止与检查点续训

```text
控制端 stop(reason) → 训练端 ack
训练端在安全点发送 stopping
训练端完整保存检查点
训练端发送 checkpoint(path, step, complete=true)
训练端发送 stopped(step, checkpoint_path, reason)
训练端以退出码 0 结束

用户点击“从检查点继续”
控制器创建新 Run 和新进程
新 configure.resume_from = 原检查点绝对路径
训练端加载模型/优化器/Step
首个安全点发送 resumed(actual_step)
```

 stopped 中引用的检查点，必须已经通过 `checkpoint(complete=true)` 声明。只在 stopped 中给路径而没有前置完整 checkpoint 事件，不足以形成可续训记录。

## 8. 安全点实现规则

安全点必须位于：

- 当前 batch 的前向、反向、优化器更新已经全部完成；
- global_step 已更新；
- 模型、优化器、scheduler、AMP scaler 状态彼此一致；
- 当前指标已计算；
- 不处于 checkpoint 文件写一半的状态。

不应把安全点放在：

- DataLoader 正在 yield 一个不完整 batch 时；
- 多 GPU 各 rank 状态未同步时；
- optimizer.step() 与 scheduler.step() 之间；
- 参数更新到一半时；
- checkpoint 临时文件尚未替换正式文件时。

如果单个优化步可能耗时很长，heartbeat 仍须由独立线程/任务发送。pause/stop 不会强制中断当前优化步，因此响应延迟最长取决于安全点间隔。

## 9. 检查点与确定性续训

### 9.1 最低内容

```text
格式版本
global_step
模型参数
优化器状态
训练超参数或配置兼容性标识
```

### 9.2 框架相关建议

| 场景 | 建议保存 |
|---|---|
| PyTorch | model、optimizer、scheduler、GradScaler、global_step、epoch |
| 混合精度 | scaler 与精度配置 |
| 学习率调度 | scheduler 状态或可由 Step 确定性重建 |
| 随机采样 | sampler 状态，或由 seed+Step 推导的数据顺序 |
| 高确定性需求 | Python/NumPy/框架 RNG 状态、DataLoader worker 状态 |
| 分布式扩展 | 所有 rank 一致性协议；V1 控制器本身不负责分布式协调 |

### 9.3 文件完整性

推荐原子保存：

1. 在同目录写临时文件；
2. flush，并按项目需要 fsync；
3. 关闭文件；
4. 用原子 replace 改为正式文件名；
5. 确认正式绝对路径存在；
6. 发送 `checkpoint(complete=true)`。

未写完时可以发送 `complete=false`，但该记录不能用于续训。损坏、格式不兼容或 Step 回退必须报告错误，不能从头悄悄重训。

## 10. 指标、进度与 ETA 对接

- `global_step` 表示已完成的优化步数，跨 Epoch 单调不减；
- `metric.metrics` 必须含 `loss`，可含 `val_loss`、`learning_rate`、准确率等；
- 所有指标必须是有限 JSON 数值；
- 若 Loss 变成 NaN/Infinity，不要把它塞进 metric，应发送 `error(TRAINING_ERROR)`；
- `total_steps` 已知时传整数，未知时传 null；
- total_steps=null 时控制器显示“数据不足”，不会伪造 ETA；
- 进度事件越频繁，ETA 更新越及时，但无需每个 micro-batch 都发送；
- 恢复训练后 total_steps 应表示整个训练目标，而不是只表示剩余步数。

示例：

```json
{"global_step":120,"total_steps":1000,"epoch":2,"total_epochs":10}
```

## 11. 心跳、日志与阻塞

- SDK 默认每 5 秒 heartbeat，控制端 15 秒无有效 Event 会提示无响应；
- 原生实现建议 heartbeat 间隔 <= 5 秒，并独立于训练主循环；
- heartbeat 不表示 Loss 在下降，也不表示进程响应了 stop；
- stdout 只能写协议，第三方库日志应重定向 stderr 或文件；
- 所有协议写入必须 flush；
- stderr 可以输出 tqdm/普通日志，但控制端按文本显示，不解析其结构；
- 不要把环境变量值、数据集样本、token、密码或敏感自定义参数写入默认日志。

## 12. 错误与退出约定

| 错误码 | 训练端使用场景 |
|---|---|
| `PROTOCOL_ERROR` | 无法解析命令、坏信封、非法 seq 等 |
| `UNSUPPORTED_VERSION` | 没有共同协议版本 |
| `INVALID_CONFIG` | 参数缺失、越界、extra 不合法、路径非绝对 |
| `INVALID_STATE` | 当前状态不允许该命令 |
| `CHECKPOINT_NOT_FOUND` | 指定恢复文件不存在 |
| `CHECKPOINT_INVALID` | 文件损坏、格式不兼容、Step 回退 |
| `TRAINING_ERROR` | 模型、数据、优化器或运行时异常 |
| `INTERNAL_ERROR` | SDK/训练控制代码内部异常 |

建议退出码：

- stopped：0；
- completed：0；
- 配置/训练/协议失败：非零；
- 未捕获异常前先尽量发送 error，再退出；
- 不要因为 stop 是用户触发就抛未处理异常或打印堆栈。

## 13. 原生 TPCP 实现清单

不使用 SDK 时，至少实现以下组件：

1. JSONL reader：stdin 按行读取、长度限制、坏 JSON 处理；
2. JSONL writer：stdout 写锁、seq 分配、flush；
3. Command dispatcher：configure/start/pause/resume/stop/shutdown；
4. RunContext：保存当前 run_id、状态和 Step；
5. 条件变量或事件：让训练主线程安全等待 start/resume；
6. heartbeat 线程：训练阻塞时仍能发送；
7. 安全点：pause/stop 只在线程一致状态执行；
8. checkpoint writer：完整、原子、可恢复；
9. Event API：ready/started/resumed/metric/progress/paused/stopped/completed/error；
10. 关闭逻辑：恢复 stdout、唤醒等待线程、结束心跳并退出。

两个常见错误：

- 在 reader 线程直接操作模型，造成训练线程与协议线程竞争；
- 把 pause 实现为 `time.sleep()` 循环，却不继续处理 stop/resume。

reader 线程应只更新请求标记并通知条件变量，模型状态只能由训练主线程在安全点修改。

## 14. 接入验收用例

| 用例 | 通过标准 |
|---|---|
| 新训练 | hello→configure→ready→start→started，状态进入 RUNNING |
| Loss 与进度 | 曲线按 Step 增长，ETA 在足够样本后出现 |
| 暂停 | PAUSED 后指标不增长，训练主循环不执行新优化步 |
| 同进程继续 | resumed 后继续从同一 Step 前进 |
| 用户停止 | 保存完整检查点，发送 stopped，退出码 0 |
| 检查点续训 | 新 Run 关联 parent_run_id，Step 不回退，最终达到目标 |
| 损坏检查点 | 明确失败，不从头静默重训 |
| 无 total_steps | UI 显示数据不足，不显示错误 ETA |
| 配置错误 | ack rejected + INVALID_CONFIG，不进入 ready |
| 日志兼容 | stdout 无非协议文本，stderr 可见普通日志 |
| 长单步 | 仍有 heartbeat；停止在安全点生效 |
| 重复停止 | 不重复保存/发送多套停止结果 |
| 异常训练 | 发送 TRAINING_ERROR，非零退出，Run FAILED |

最后还应运行一次真实长任务，观察句柄、内存、子进程退出和数据库增长，而不只依赖 mock。

## 15. 版本兼容与扩展

- hello 的 `protocol_versions` 必须包含 `tpcp/1.0`；
- 1.x 内新增字段必须可选，旧接收端应忽略未知字段；
- 新 Event 不应破坏旧控制器：旧端可以记录但没有专门处理器；
- 新 Command 必须考虑旧训练端会返回 unsupported/INVALID_STATE；
- 删除字段、改变 Step 语义、改变 checkpoint 完整性含义、改变命令前驱状态都属于大版本变更；
- 自定义训练参数放 extra，不扩展标准顶层键；
- 需要新错误码时同时更新协议文档、SDK 和控制器错误展示。

## 16. 在控制器中配置训练程序

界面中填写：

- Python 解释器：训练环境的 `python.exe`，不一定是控制器自己的解释器；
- 训练脚本：支持 `--control-stdio` 的入口脚本；
- 工作目录：数据、配置和相对输出路径的基准目录；
- 标准参数：学习率、损失函数、batch size、epoch、最大步数、整数 seed；
- 自定义参数：JSON object，例如 `{"model_name":"resnet18"}`。

示例入口：

```text
examples/linear_regression/train.py
```

控制器启动时会自动附加 `--control-stdio`，用户不需要把它写进脚本路径字段。
