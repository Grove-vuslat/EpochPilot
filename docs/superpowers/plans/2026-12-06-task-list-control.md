# 任务列表与固定控制对象实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在左侧配置栏下增加持久化任务列表，并让训练控制按钮、检查点续训和定时任务都只围绕当前任务列表及第一项任务工作。

**Architecture:** 在现有 Job 之上增加独立的 `task_list` 成员与顺序表，由 `TaskRepository` 管理；`RunService` 暴露任务管理和安全不变量；调度器在启动前校验并置顶目标任务；新 `TaskListWidget` 只发出用户意图，`MainWindow` 统一把右侧按钮解析为第一项任务。历史 Run 和 Job 数据不删除、不自动导入任务列表。

**Tech Stack:** Python 3.11、PySide6、SQLite、pytest、pytest-qt、PyInstaller

**Spec:** `docs/superpowers/specs/2026-12-06-task-list-control-design.md`

## Global Constraints

- 同一时间最多一个活动 Run；活动会话（QProcess 完全退出前）期间禁止排序。
- 右侧开始/续训/暂停/继续/停止/强制终止只解析任务列表第一项。
- 任务列表新增、排序、选中都不得自动启动训练。
- 历史 Run、指标、检查点、状态历史和协议日志不得因删除列表成员而删除。
- 不自动把旧 Job 导入任务列表；旧 pending 调度引用非列表任务时不得启动或停止。
- 定时开始非第一项任务时，只有无活动 Run 才能置顶；置顶保存失败则不启动；置顶成功后即使启动失败也不回滚顺序。
- 保留原有检查点 complete、绝对路径、文件存在和 Step 不回退校验。
- 强制终止仍只能来自用户二次确认或调度预授权。
- 不用 shell 字符串启动进程；不修改 TPCP 和训练 SDK。
- 本计划不创建 Git 提交，用户未授权提交。

## Review Focus

- **表单未保存但开始训练**：必须启动第一项任务的已保存配置，不能使用表单草稿。
- **历史下拉框选择**：查看历史曲线不能改变续训或任何控制按钮的目标。
- **活动 Run 终态但进程未退出**：仍处于活动会话，必须禁止开始、续训和排序。
- **定时开始非第一项**：必须置顶后再启动；已有活动 Run 时不得移动列表。
- **删除保护**：活动任务和存在 pending 调度的任务不能从列表删除，历史数据仍需保留。

---

### Task 1: 任务列表持久化与仓储

**Files:**
- Modify: `src/training_controller/storage/database.py`
- Modify: `src/training_controller/storage/repositories.py`
- Test: `tests/storage/test_repositories.py`

**Interfaces:**
- Consumes: `Job`、`JobConfig`、`Database.transaction()`
- Produces:
  - `SCHEMA_VERSION = 2`
  - `TaskRepository(db)`
  - `TaskRepository.create(job: Job) -> Job`
  - `TaskRepository.list_all() -> list[Job]`
  - `TaskRepository.get(task_id: str) -> Job | None`
  - `TaskRepository.contains(task_id: str) -> bool`
  - `TaskRepository.update(task_id: str, *, name: str, config: JobConfig) -> Job`
  - `TaskRepository.remove(task_id: str) -> None`
  - `TaskRepository.move(task_id: str, offset: int) -> list[Job]`
  - `TaskRepository.promote(task_id: str) -> list[Job]`
  - `TaskRepository.has_pending_schedule(task_id: str) -> bool`

- [ ] **Step 1: 写入存储层失败测试**

在 `tests/storage/test_repositories.py` 导入 `TaskRepository`，给 `repos` fixture 增加 `tasks=TaskRepository(db)`，新增测试：

```python
def test_task_list_preserves_order_and_updates_job(repos):
    first = repos.tasks.create(make_job("first", 0.01))
    second = repos.tasks.create(make_job("second", 0.02))
    assert [job.id for job in repos.tasks.list_all()] == [first.id, second.id]

    updated = repos.tasks.update(
        second.id,
        name="second-updated",
        config=make_job("ignored", 0.03).config,
    )
    assert updated.name == "second-updated"
    assert updated.config.run.learning_rate == 0.03
    assert [job.id for job in repos.tasks.list_all()] == [first.id, second.id]


def test_task_list_move_and_promote(repos):
    first = repos.tasks.create(make_job("first"))
    second = repos.tasks.create(make_job("second"))
    third = repos.tasks.create(make_job("third"))

    assert [job.id for job in repos.tasks.move(second.id, -1)] == [second.id, first.id, third.id]
    assert [job.id for job in repos.tasks.move(second.id, 1)] == [first.id, second.id, third.id]
    assert [job.id for job in repos.tasks.promote(third.id)] == [third.id, first.id, second.id]


def test_task_list_remove_keeps_job_and_history(repos):
    job = repos.tasks.create(make_job("kept"))
    run = repos.runs.create(make_run(job))
    repos.metrics.add_many(run.id, 1, {"loss": 1.0})

    repos.tasks.remove(job.id)

    assert repos.tasks.list_all() == []
    assert repos.jobs.get(job.id) is not None
    assert repos.runs.get(run.id) is not None
    assert repos.metrics.count(run.id) == 1


def test_task_list_detects_pending_schedule(repos):
    job = repos.tasks.create(make_job("scheduled"))
    assert repos.tasks.has_pending_schedule(job.id) is False
    repos.schedules.create(
        Schedule(job_id=job.id, kind="start", run_at=NOW + timedelta(hours=1))
    )
    assert repos.tasks.has_pending_schedule(job.id) is True
```

再新增 v1 数据库升级测试：

```python
def test_initialize_migrates_v1_database_without_importing_jobs(tmp_path):
    path = tmp_path / "v1.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE jobs (id TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '',"
        " config_json TEXT NOT NULL, created_at TEXT NOT NULL);"
        "PRAGMA user_version = 1;"
    )
    conn.close()

    upgraded = Database(path)
    upgraded.initialize()
    job = JobRepository(upgraded).create(make_job("legacy"))
    assert upgraded.schema_version == 2
    assert TaskRepository(upgraded).list_all() == []
    assert TaskRepository(upgraded).get(job.id) is None
    upgraded.close()
```

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv\Scripts\python.exe -m pytest tests/storage/test_repositories.py -q`

Expected: FAIL，提示 `TaskRepository` 尚不存在，schema version 仍为 1。

- [ ] **Step 3: 实现 schema v2 和 TaskRepository**

在 `database.py` 将 `SCHEMA_VERSION` 改为 `2`，并在 `SCHEMA_SQL` 的 `schedules` 表之后加入：

```sql
CREATE TABLE IF NOT EXISTS task_list (
    job_id TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
    position INTEGER NOT NULL CHECK (position >= 0),
    added_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_task_list_position ON task_list(position);
```

在 `repositories.py` 实现 `TaskRepository`。关键行为：

- `create` 在一个事务中插入 `jobs` 和 `task_list`，位置为当前最大位置加 1；
- `list_all` 通过 JOIN 按 `position ASC` 返回 `Job`；
- `update` 只更新 `jobs.name/config_json`，不改变位置和 Run；
- `move` 只接受 `offset in (-1, 1)`；列表边界抛出 `IndexError`；事务中先整体平移位置再重新编号，避免 UNIQUE 冲突；
- `promote` 将目标任务移到 0，其余保持相对顺序；
- `remove` 只删除 `task_list` 行，不删除 `jobs`；
- `has_pending_schedule` 查询 `schedules.status = 'pending' AND job_id = ?`。

- [ ] **Step 4: 运行存储层测试**

Run: `.venv\Scripts\python.exe -m pytest tests/storage/test_repositories.py -q`

Expected: 全部 PASS，包括 v1 升级和原 schema 幂等测试。

---

### Task 2: RunService 任务管理 API 与安全不变量

**Files:**
- Modify: `src/training_controller/services/run_service.py`
- Test: `tests/services/test_run_service.py`

**Interfaces:**
- Consumes: Task 1 的 `TaskRepository`
- Produces:
  - `RunService.tasks: TaskRepository`
  - `RunService.add_task(config: JobConfig, name: str | None = None) -> str`
  - `RunService.list_tasks() -> list[Job]`
  - `RunService.first_task() -> Job | None`
  - `RunService.task_exists(task_id: str) -> bool`
  - `RunService.update_task(task_id: str, config: JobConfig, name: str | None = None) -> Job`
  - `RunService.remove_task(task_id: str) -> None`
  - `RunService.move_task(task_id: str, offset: int) -> list[Job]`
  - `RunService.promote_task(task_id: str) -> list[Job]`
  - `RunService.task_continue_eligible(task_id: str) -> bool`

- [ ] **Step 1: 写入 RunService 失败测试**

新增测试：

```python
def test_add_task_persists_without_starting(env):
    task_id = env.service.add_task(make_config(env.tmp_path), name="saved")
    assert env.service.first_task().id == task_id
    assert env.service.active_run() is None
    assert len(env.factory.sessions) == 0


def test_task_update_does_not_rewrite_started_run(env):
    task_id = env.service.add_task(make_config(env.tmp_path), name="v1")
    run_id = env.service.start(task_id)
    session = env.factory.sessions[-1]
    emit(session, "hello", 1, None)
    emit(session, "ready", 2, run_id)
    emit(session, "started", 3, run_id, {"global_step": 0})

    changed = make_config(env.tmp_path)
    changed.run.learning_rate = 0.5
    with pytest.raises(RunServiceError):
        env.service.update_task(task_id, changed, name="v2")

    env.service.stop(run_id)
    emit(session, "stopped", 4, run_id, {"global_step": 0, "checkpoint_path": None, "reason": "user"})
    session.process_exited.emit(0)
    updated = env.service.update_task(task_id, changed, name="v2")
    assert updated.name == "v2"
    assert env.service.runs.get(run_id).config.run.learning_rate == 0.05


def test_active_and_scheduled_tasks_cannot_be_removed(env):
    task_id = env.service.add_task(make_config(env.tmp_path), name="protected")
    env.service.schedules.create(
        Schedule(job_id=task_id, kind="start", run_at=NOW + timedelta(hours=1))
    )
    with pytest.raises(RunServiceError):
        env.service.remove_task(task_id)

    env.service.schedules.update_status(
        env.service.schedules.list_pending()[0].id, "cancelled"
    )
    run_id = env.service.start(task_id)
    with pytest.raises(RunServiceError):
        env.service.remove_task(task_id)
    session = env.factory.sessions[-1]
    emit(session, "hello", 1, None)
    emit(session, "ready", 2, run_id)
    emit(session, "started", 3, run_id, {"global_step": 0})
    with pytest.raises(RunServiceError):
        env.service.move_task(task_id, 1)
```

新增续训资格测试：第一项最新 Run 为 STOPPED 且有存在文件时返回 True；最新 Run 为 FAILED 时返回 False。

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_run_service.py -q -k "task or active_and_scheduled"`

Expected: FAIL，提示 `add_task` 等属性不存在。

- [ ] **Step 3: 实现 RunService 任务 API**

在构造器中创建 `self.tasks = TaskRepository(db)` 和 `self.schedules = ScheduleRepository(db)`。

实现规则：

- `add_task` 构造 `Job` 后调用 `tasks.create`，不启动；
- `update_task` 对未列入任务列表的 ID 抛 `ERROR_INVALID_CONFIG`；活动 Run 所属任务抛 `ERROR_INVALID_STATE`；
- `remove_task` 对活动任务抛 `ERROR_INVALID_STATE`，对 pending 调度引用抛 `ERROR_INVALID_STATE`；
- `move_task` 与 `promote_task` 在 `self._active is not None` 时抛 `ERROR_INVALID_STATE`；边界移动同样报错；
- `task_continue_eligible` 要求无活动会话、任务存在、最新 Run 为 STOPPED/COMPLETED、最新完整检查点路径绝对且文件存在；
- 不修改现有 `create_job`、`start`、`continue_job` 的公开行为，避免破坏旧调用。

- [ ] **Step 4: 运行 RunService 测试**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_run_service.py -q`

Expected: 全部 PASS。

---

### Task 3: 调度器只接受任务列表成员并维护第一项

**Files:**
- Modify: `src/training_controller/services/scheduler.py`
- Test: `tests/services/test_scheduler.py`

**Interfaces:**
- Consumes: `RunService.task_exists`、`RunService.promote_task`
- Produces:
  - 新调度创建仅接受当前任务列表中的 `job_id`
  - 定时开始非第一项时先置顶
  - 置顶成功后启动失败不回滚
  - 非列表旧调度在 dispatch 时被 skipped

- [ ] **Step 1: 更新测试 fixture 并写失败测试**

将 scheduler fixture 中的 `run_service.create_job(...)` 改为：

```python
job_id = run_service.add_task(make_config(tmp_path), name="demo")
```

新增测试：

```python
def test_create_rejects_known_job_outside_task_list(env):
    historical_id = env.run_service.create_job(make_config(env.tmp_path), name="history")
    with pytest.raises(ScheduleServiceError) as excinfo:
        env.service.create(make_schedule(env, job_id=historical_id))
    assert excinfo.value.code == "INVALID_CONFIG"


def test_start_schedule_promotes_non_first_task(env):
    second_id = env.run_service.add_task(make_config(env.tmp_path), name="second")
    assert env.run_service.first_task().id == env.job_id

    schedule_id = env.service.create(make_schedule(env, job_id=second_id))
    result = env.service.dispatch(schedule_id)

    assert result.status == "succeeded"
    assert env.run_service.first_task().id == second_id
    assert env.run_service.active_run().job_id == second_id


def test_promotion_survives_start_failure(env, monkeypatch):
    second_id = env.run_service.add_task(make_config(env.tmp_path), name="second")
    schedule_id = env.service.create(make_schedule(env, job_id=second_id))
    monkeypatch.setattr(
        env.run_service,
        "start",
        lambda job_id: (_ for _ in ()).throw(RunServiceError("INTERNAL_ERROR", "boom")),
    )

    result = env.service.dispatch(schedule_id)

    assert result.status == "failed"
    assert env.run_service.first_task().id == second_id


def test_legacy_schedule_for_non_listed_job_is_skipped(env):
    historical_id = env.run_service.create_job(make_config(env.tmp_path), name="history")
    schedule = Schedule(
        job_id=historical_id,
        kind="start",
        run_at=NOW + timedelta(hours=1),
    )
    env.schedules.create(schedule)

    result = env.service.dispatch(schedule.id)

    assert result.status == "skipped"
    assert "task list" in result.result_message
    assert env.run_service.active_run() is None
```

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_scheduler.py -q`

Expected: 新测试失败；现有调度测试可能因 fixture 改用 `add_task` 而显示任务 API 缺失。

- [ ] **Step 3: 修改 ScheduleService**

实现规则：

- `create` 使用 `run_service.task_exists`，失败消息包含 `not in the current task list`，错误码 `INVALID_CONFIG`；
- `_dispatch_start` 顺序：活动 Run → skipped；任务不在列表 → skipped 并包含 `task list`；置顶失败 → failed；启动失败 → failed，不恢复顺序；
- `_dispatch_stop` 在查找活动 Run 前先检查任务列表成员；非成员 → skipped；
- 不改变 stop timeout、force authorization 和现有状态记录。

- [ ] **Step 4: 运行调度测试**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_scheduler.py -q`

Expected: 全部 PASS。

---

### Task 4: 独立任务列表控件

**Files:**
- Create: `src/training_controller/ui/task_list.py`
- Create: `tests/ui/test_task_list.py`

**Interfaces:**
- Consumes: `Job`、`STATE_TEXT`
- Produces:
  - `TaskListWidget.add_requested = Signal()`
  - `TaskListWidget.load_requested = Signal(str)`
  - `TaskListWidget.update_requested = Signal(str)`
  - `TaskListWidget.delete_requested = Signal(str)`
  - `TaskListWidget.move_requested = Signal(str, int)`
  - `TaskListWidget.set_tasks(jobs, *, statuses: dict[str, str], active_task_id: str | None, order_locked: bool) -> None`
  - `TaskListWidget.selected_task_id() -> str | None`
  - `TaskListWidget.select_task(task_id: str) -> None`

- [ ] **Step 1: 写控件测试**

```python
def test_task_list_marks_first_and_tracks_selection(qtbot):
    jobs = [make_job("first"), make_job("second")]
    widget = TaskListWidget()
    qtbot.addWidget(widget)
    widget.set_tasks(
        jobs,
        statuses={jobs[0].id: "已停止"},
        active_task_id=None,
        order_locked=False,
    )

    assert widget.table.rowCount() == 2
    assert widget.table.item(0, 0).text().startswith("#1")
    assert widget.selected_task_id() == jobs[0].id
    widget.select_task(jobs[1].id)
    assert widget.selected_task_id() == jobs[1].id


def test_task_list_locks_active_order_and_mutations(qtbot):
    jobs = [make_job("first"), make_job("second")]
    widget = TaskListWidget()
    qtbot.addWidget(widget)
    widget.set_tasks(
        jobs,
        statuses={},
        active_task_id=jobs[0].id,
        order_locked=True,
    )
    widget.select_task(jobs[0].id)

    assert not widget.up_button.isEnabled()
    assert not widget.down_button.isEnabled()
    assert not widget.update_button.isEnabled()
    assert not widget.delete_button.isEnabled()
```

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv\Scripts\python.exe -m pytest tests/ui/test_task_list.py -q`

Expected: FAIL，模块不存在。

- [ ] **Step 3: 实现 TaskListWidget**

使用 `QTableWidget`，列为 `#`、`任务名称`、`训练脚本`、`最近状态`。第一行加粗或底色并显示 `#1 · 当前控制`；其余显示 `#2` 等。按钮为“添加任务”“载入选中”“更新选中任务”“删除”“上移”“下移”。

行为：

- 默认选中第一行；刷新时保留仍存在的选中任务；
- 选中行的操作按钮可用，但活动任务禁止更新/删除；
- `order_locked` 禁用上下移动；
- `load_requested` 可通过按钮和双击触发行；
- 控件不直接调用 RunService。

- [ ] **Step 4: 运行控件测试**

Run: `.venv\Scripts\python.exe -m pytest tests/ui/test_task_list.py -q`

Expected: PASS。

---

### Task 5: 主窗口固定第一项控制与任务操作

**Files:**
- Modify: `src/training_controller/ui/dashboard.py`
- Modify: `src/training_controller/ui/main_window.py`
- Modify: `tests/ui/test_main_window.py`
- Test: `tests/ui/test_task_list.py`

**Interfaces:**
- Consumes: Task 2 API、Task 4 控件
- Produces:
  - 左侧垂直布局：ConfigPanel + TaskListWidget
  - `MainWindow.refresh_tasks()`
  - 目标提示 `Dashboard.set_target(name: str | None)`
  - 控制按钮只解析 `service.first_task()`

- [ ] **Step 1: 写主窗口失败测试**

把 `fill_panel` 改为配置表单，新增 `add_task(window)` 辅助函数。更新所有依赖开始的用例为先点击 `window.task_list.add_button`。

新增测试：

```python
def test_start_targets_first_task_not_selected_task(qtbot, ui_env, monkeypatch):
    window = make_window(qtbot, ui_env)
    fill_panel(window, ui_env)
    window.task_list.add_button.click()
    first_id = ui_env.service.first_task().id

    window.config_panel.name_edit.setText("second")
    window.config_panel.learning_rate_spin.setValue(0.02)
    window.task_list.add_button.click()
    second_id = ui_env.service.list_tasks()[1].id
    window.task_list.select_task(second_id)

    window.start_button.click()

    assert ui_env.service.active_run().job_id == first_id
    assert ui_env.service.active_run().job_id != second_id
    assert "#1" in window.dashboard.target_label.text()


def test_history_selection_does_not_change_continue_target(qtbot, ui_env):
    first_id = ui_env.service.add_task(ui_env.make_config(ui_env.tmp_path), name="first")
    second_id = ui_env.service.add_task(ui_env.make_config(ui_env.tmp_path), name="second")
    checkpoint = ui_env.tmp_path / "first.pt"
    checkpoint.write_bytes(b"state")
    stopped = ui_env.service.runs.create(
        Run(job_id=first_id, config=ui_env.service.jobs.get(first_id).config,
            state=RunState.STOPPED, started_at=NOW)
    )
    ui_env.service.checkpoints.add(
        stopped.id,
        CheckpointRef(path=str(checkpoint), global_step=3, complete=True, created_at=NOW),
    )
    other = ui_env.service.runs.create(
        Run(job_id=second_id, config=ui_env.service.jobs.get(second_id).config,
            state=RunState.FAILED, started_at=NOW)
    )
    window = make_window(qtbot, ui_env)
    window.history_combo.setCurrentIndex(window.history_combo.findData(other.id))

    assert window.continue_button.isEnabled()
    window.continue_button.click()
    assert ui_env.service.active_run().job_id == first_id
```

另测空列表时所有控制按钮禁用，添加任务后可开始，删除被 pending 调度引用的任务会显示错误且列表不变。

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv\Scripts\python.exe -m pytest tests/ui/test_main_window.py -q`

Expected: FAIL，`task_list`、`target_label` 或新目标行为不存在。

- [ ] **Step 3: 实现 Dashboard 目标提示与会话锁定**

- 在 Dashboard 顶部加入 `target_label` 和 `view_notice`；
- `set_target(name)` 显示 `控制对象: #1 <name>` 或 `控制对象: 无任务`；
- `set_state` 增加 `session_active: bool = False`；`active or terminal` 时只有 `not session_active` 才按 idle 启用开始；
- `set_view_notice(text)` 在查看非控制对象历史时显示提示，传 None 隐藏。

- [ ] **Step 4: 实现 MainWindow 任务列表与控制解析**

- 左侧改为 `ConfigPanel` + `TaskListWidget` 的垂直布局；
- `refresh_tasks()` 读取 `list_tasks()`，用最新 Run 生成状态文本，传 `active_task_id=active.job_id`、`order_locked=active is not None`；
- 添加任务：校验表单 → `add_task` → 刷新并选中新任务；
- 载入选中：有未保存修改时确认放弃；调用 `load_config`；
- 更新选中：校验后调用 `update_task`；
- 删除：确认后调用 `remove_task`，服务拒绝时显示具体原因；
- 排序：调用 `move_task`，刷新后保持选中；
- `_on_start` 不再 `create_job`，只启动 `first_task()`；
- `_on_continue` 只使用 `first_task()`；
- `_on_pause/_on_resume/_on_stop/_on_force` 先校验活动 Run 属于第一项；
- `_refresh_dashboard` 的状态和开始/续训可用性由活动 Run 或目标任务派生，不由历史选中 Run 派生；
- 历史切换只改变图表，并显示查看提示；
- 在状态变化、Run 完成、会话关闭、任务增删改移和调度变化后刷新任务列表。

- [ ] **Step 5: 运行 UI 测试**

Run: `.venv\Scripts\python.exe -m pytest tests/ui/test_main_window.py tests/ui/test_task_list.py -q`

Expected: PASS。

---

### Task 6: 定时对话框只显示当前任务

**Files:**
- Modify: `src/training_controller/ui/main_window.py`
- Modify: `src/training_controller/ui/schedule_dialog.py`
- Modify: `tests/ui/test_schedule_dialog.py`

**Interfaces:**
- Consumes: `RunService.list_tasks()`
- Produces:
  - 下拉框只接收当前任务列表
  - 显示 `#序号 名称 (脚本)`，data 仍为稳定 job_id

- [ ] **Step 1: 更新测试并写失败测试**

将 `make_job` 改为 `ui_env.service.add_task(...)`。新增：

```python
def test_schedule_dialog_shows_task_order(qtbot, ui_env):
    first = make_job(ui_env, "first")
    second = make_job(ui_env, "second")
    dialog = ScheduleDialog(ui_env.service.list_tasks(), now=NOW)
    qtbot.addWidget(dialog)

    assert dialog.job_combo.count() == 2
    assert dialog.job_combo.itemText(0).startswith("#1")
    assert dialog.job_combo.itemText(1).startswith("#2")
    assert dialog.job_combo.itemData(0) == first.id
    assert dialog.job_combo.itemData(1) == second.id
```

新增主窗口测试：创建一个任务列表成员和一个未列入列表的历史 Job，打开新建流程使用的 jobs 来源只能是任务列表。可通过 monkeypatch `training_controller.ui.main_window.ScheduleDialog` 捕获传入的 jobs。

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv\Scripts\python.exe -m pytest tests/ui/test_schedule_dialog.py -q`

Expected: 新顺序断言和任务来源测试失败。

- [ ] **Step 3: 实现任务来源和标签**

- `_on_new_schedule` 使用 `self.run_service.list_tasks()`；
- 空列表提示“请先在左侧任务列表中添加任务”；
- `ScheduleDialog` 用 `enumerate(jobs, start=1)` 生成标签，data 保持 `job.id`；
- 不修改调度时间、UTC 转换和强杀确认。

- [ ] **Step 4: 运行调度 UI 测试**

Run: `.venv\Scripts\python.exe -m pytest tests/ui/test_schedule_dialog.py -q`

Expected: PASS。

---

### Task 7: 端到端适配、文档更新与全量验证

**Files:**
- Modify: `tests/e2e/test_training_workflow.py`
- Modify: `README.md`
- Modify: `docs/architecture.md`
- Modify: `docs/superpowers/specs/2026-12-06-task-list-control-design.md`（仅将状态改为已实施）
- Test: 全量 `tests/`

**Interfaces:**
- Consumes: Tasks 1–6 的最终行为
- Produces: 可用的用户流程、更新的文档和完整测试证据

- [ ] **Step 1: 适配真实 UI 端到端测试**

在 `test_main_window_accepts_real_training_run` 中：

```python
window.config_panel.load_config(...)
window.config_panel.name_edit.setText("UI acceptance")
window.task_list.add_button.click()
assert len(env.service.list_tasks()) == 1
window.start_button.click()
```

不改变真实训练、暂停、停止、续训和截图断言。续训按钮应依据第一项任务启用。

- [ ] **Step 2: 运行端到端测试**

Run: `.venv\Scripts\python.exe -m pytest tests/e2e/test_training_workflow.py -q`

Expected: 7 个端到端测试 PASS；真实 QProcess、SDK、SQLite 链路正常。

- [ ] **Step 3: 更新用户 README**

更新使用说明：

- 先填写配置，点击“添加任务”；
- 任务列表第一项是右侧所有按钮的控制对象；
- 选中其他任务不会切换控制对象；
- 运行期间不能排序；
- 删除任务不删除历史；
- 定时任务只从当前任务列表选择；
- 定时开始非第一项时会自动置顶。

- [ ] **Step 4: 更新架构文档**

补充：

- schema v2 `task_list` 表；
- TaskRepository 与 TaskListWidget；
- 第一项不变量、活动会话顺序锁；
- 调度 start 的置顶规则和旧 pending 兼容行为；
- 测试基线更新为最终实际通过数量。

- [ ] **Step 5: 全量测试**

Run: `.venv\Scripts\python.exe -m pytest -q`

Expected: 全部 PASS，无 fail/error；记录最终测试数量。

- [ ] **Step 6: 构建并烟火验证 Windows 包**

Run: `.venv\Scripts\python.exe -m PyInstaller --noconfirm packaging/windows.spec`

Expected: `dist/TrainingController/TrainingController.exe` 更新成功。随后按已有 smoke 方式启动 offscreen/短时进程，确认无启动崩溃并正常退出。若构建环境不满足，明确报告未完成，不伪造通过。

---

## 自检结果

- 规格第 6–14 节由 Task 2、4、5、6 覆盖；
- 定时置顶、失败不回滚与旧调度兼容由 Task 3 覆盖；
- 持久化、删除保留历史和 v1 升级由 Task 1 覆盖；
- 按钮可用性、历史隔离和活动会话锁定由 Task 4、5 覆盖；
- 真实链路、文档与发布包由 Task 7 覆盖；
- 所有任务均避免修改 TPCP、SDK、强制终止授权和检查点校验。
