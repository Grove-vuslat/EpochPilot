# Phase 0：可分发发布 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 Training Process Controller 能被合规、低摩擦地下载安装：补许可证与包元数据、SDK 可独立安装、版本单一来源、三平台 CI 构建、per-user 安装器与可选签名、只提示的更新检查、体积受控，并留下发布级人工验收记录。

**Architecture:** 不改动 TPCP 协议、状态机与 SQLite schema（保持 `user_version=2`）。新增内容集中在仓库外围：包元数据、构建/安装/签名/发布脚本、CI 工作流，以及一个纯标准库的 `UpdateService`（HTTP 检查 + 24 小时本地缓存，结果只用于 UI 提示）。控制器内部唯一的行为变化是版本号改为单一来源，以及主窗口多一个可选的更新提示条。

**Tech Stack:** Python 3.11+、PySide6、PyInstaller 6.10+、Inno Setup 6（Windows）、hdiutil（macOS）、appimagetool（Linux）、GitHub Actions、`urllib`（更新检查，不新增依赖）。

**Spec:** [docs/architecture.md](../../architecture.md) §15–17（验证基线、二次开发约束、构建与发布）+ [docs/protocol/tpcp-1.0.md](../../protocol/tpcp-1.0.md) + [2026-12-12-growth-master-roadmap.md](2026-12-12-growth-master-roadmap.md) §1–§3。

## Global Constraints

- Python `>=3.11`；控制器依赖 `PySide6>=6.7`、`pyqtgraph>=0.13`、`pydantic>=2.7`、`APScheduler>=3.10,<4`；SDK 只使用 Python 标准库。
- 协议 1.x 只能新增可选字段；不得放宽 `run_id`、`seq`、有限浮点或检查点校验。
- 所有状态变化必须经过 `transition()`；UI 只调用公开 Service API，不读写 `_active` 或 QProcess。
- APScheduler 回调只发 Qt 信号，业务逻辑回主线程。
- 阶段 0 不改 schema；若任何任务需要改表，必须改为迁移并递增 `PRAGMA user_version`，并在计划中显式声明。
- 默认日志不得记录环境变量值、数据集内容、凭据或敏感 `extra` 字段；更新检查不得上报任何用户数据。
- 常规提交只运行短测试；30 分钟长跑、人工 UI、干净环境验收单独留记录。
- 不提交 `.venv/`、`build/`、`dist/`、数据库、日志、检查点、`__pycache__`。
- 不做遥测、不自动 `git push`、不自动创建 Release、不自动下载安装更新。
- 本阶段发布版本号定为 `1.1.0`（向后兼容的新增能力）。

## Review Focus

- 既有用户覆盖安装（已存在 `user_version=2` 的库与已安装目录）→ 数据、任务列表与历史运行不得丢失，卸载也不得删除用户数据。由 Task 8 与 Task 5 负责。
- 离线、企业代理、GitHub API 未认证限流（60 次/小时）下的更新检查 → 不得阻塞启动、不得弹错误、不得重复请求。由 Task 7 负责。
- 未签名安装包遇到 SmartScreen 拦截 → 构建不得因缺证书失败，且必须有明确用户指引。由 Task 6 负责。
- 安装路径含空格、中文或非 ASCII 字符 → 安装器与产物路径不得硬编码。由 Task 5 负责。
- 首次在 macOS / Linux 上运行（`QStandardPaths`、SQLite WAL、`QProcess` 参数、PyInstaller 产物形态差异）→ 由 Task 4 的 CI 冒烟负责。

---

### Task 1: 许可证与分发元数据

**Files:**
- Create: `LICENSE`
- Modify: `pyproject.toml:1-30`
- Test: `tests/test_project_metadata.py`

**Interfaces:**
- Consumes: 现有 `[project]` 与 `[tool.setuptools]` 配置。
- Produces: `[project] license = {text = "Apache-2.0"}`、`[tool.setuptools] license-files = ["LICENSE"]`、`[project] readme = "README.md"`、`[project] classifiers`（含 `License :: OSI Approved :: Apache Software License`、`Operating System :: Microsoft :: Windows`、`Programming Language :: Python :: 3.11`）、`[project.urls]`（`Homepage`/`Source`/`Bug Tracker` = `https://github.com/Grove-vuslat/TCP_GroveApp`）。

- [ ] **Step 1: 写失败测试**

`tests/test_project_metadata.py` 用 `tomllib` 读 `pyproject.toml`，断言：license 文本为 `Apache-2.0`；`license-files` 含 `LICENSE`；三个 url 键存在且指向仓库；`readme` 指向存在的文件；classifiers 含上述三条；仓库根 `LICENSE` 存在且包含 `Apache License` 与 `Version 2.0, January 2004`。

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_project_metadata.py -v`
Expected: FAIL（缺少 LICENSE 与元数据字段）

- [ ] **Step 3: 创建 LICENSE 并补 pyproject 字段**

`LICENSE` 写 Apache-2.0 全文，版权行 `Copyright 2026 Grove-vuslat`。pyproject 用 `license = {text = "Apache-2.0"}` 配合 `[tool.setuptools] license-files`，不要用 PEP 639 的 SPDX 字符串形式，避免旧版 setuptools 构建失败。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest tests/test_project_metadata.py -v`
Expected: PASS

- [ ] **Step 5: 验证构建产物元数据**

Run: `python -m pip wheel . --no-deps --no-build-isolation -w /tmp/tpc-wheels`
Expected: 成功生成 wheel；解包后 `*.dist-info/METADATA` 含 `License: Apache-2.0` 与 `License-File: LICENSE`。

- [ ] **Step 6: 提交**

```bash
git add LICENSE pyproject.toml tests/test_project_metadata.py
git commit -m "build: add Apache-2.0 license and distribution metadata"
```

### Task 2: 版本单一来源并升到 1.1.0

**Files:**
- Create: `src/training_controller/version.py`
- Modify: `pyproject.toml`、`src/training_controller/app.py:27`
- Test: `tests/test_version.py`

**Interfaces:**
- Consumes: `pyproject.toml` 的 `[project]`。
- Produces: `training_controller.version.__version__ == "1.1.0"`；pyproject 改为 `dynamic = ["version"]` 且 `[tool.setuptools.dynamic] version = {attr = "training_controller.version.__version__"}`；`app.py` 使用 `app.setApplicationVersion(__version__)`。

- [ ] **Step 1: 写失败测试**

`tests/test_version.py` 断言：`__version__` 匹配 `^\d+\.\d+\.\d+$` 且等于 `"1.1.0"`；pyproject 声明 `dynamic` 含 `version` 且 attr 指向 `training_controller.version.__version__`；`app.py` 源码不再包含字面量 `"1.0.0"`，且包含 `setApplicationVersion(__version__)`。

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_version.py -v`
Expected: FAIL（`training_controller.version` 不存在）

- [ ] **Step 3: 实现单一版本来源**

创建 `src/training_controller/version.py`，定义 `__version__ = "1.1.0"`；pyproject 去掉静态 `version` 并加 `dynamic`；`app.py` 导入 `__version__` 并替换硬编码字符串。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest tests/test_version.py -v`
Expected: PASS

- [ ] **Step 5: 验证打包元数据版本**

Run: `python -m pip wheel . --no-deps --no-build-isolation -w /tmp/tpc-wheels`
Expected: wheel 的 `METADATA` 中 `Version: 1.1.0`。

- [ ] **Step 6: 提交**

```bash
git add pyproject.toml src/training_controller/version.py src/training_controller/app.py tests/test_version.py
git commit -m "build: single source of version and bump to 1.1.0"
```

### Task 3: SDK 独立可安装包

**Files:**
- Create: `sdk/python/pyproject.toml`
- Test: `tests/sdk/test_packaging.py`

**Interfaces:**
- Consumes: `sdk/python/training_debugger/`（`__init__.py`、`client.py`、`messages.py`）。
- Produces: PyPI 包名 `training-debugger`，导入名 `training_debugger`，版本 `1.0.0`，`requires-python = ">=3.11"`，无运行时依赖，许可证 Apache-2.0。

- [ ] **Step 1: 写失败测试**

`tests/sdk/test_packaging.py` 断言：
- `tomllib` 读 `sdk/python/pyproject.toml`：`name == "training-debugger"`、`dependencies == []`、`requires-python == ">=3.11"`、`[tool.setuptools.packages.find] include` 含 `training_debugger*`。
- 子进程在空临时目录、移除 `PYTHONPATH` 的环境下执行 `python -c "from training_debugger import TrainingDebugger"` 成功（必须用 subprocess，因为仓库 pytest 的 `pythonpath` 会让进程内导入无条件成功）。
- 扫描 `sdk/python/training_debugger/*.py` 的 import 语句：顶层模块必须全部属于 `sys.stdlib_module_names` 或本包相对导入（守住"SDK 只用标准库"）。

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/sdk/test_packaging.py -v`
Expected: FAIL（`sdk/python/pyproject.toml` 不存在）

- [ ] **Step 3: 创建 SDK 包元数据**

`sdk/python/pyproject.toml` 使用 setuptools 后端、`[tool.setuptools.packages.find] where = ["."]`、`include = ["training_debugger*"]`、与根包一致的 license/classifiers/urls。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest tests/sdk/test_packaging.py -v`
Expected: PASS

- [ ] **Step 5: 验证可独立构建**

Run: `python -m pip wheel sdk/python --no-deps --no-build-isolation -w /tmp/tpc-wheels`
Expected: 生成 `training_debugger-1.0.0-*.whl`。

- [ ] **Step 6: 提交**

```bash
git add sdk/python/pyproject.toml tests/sdk/test_packaging.py
git commit -m "build: make training-debugger an independently installable package"
```

### Task 4: 三平台构建配置与 CI

**Files:**
- Create: `packaging/macos.spec`、`packaging/linux.spec`、`.github/workflows/build.yml`
- Test: `tests/test_build_config.py`

**Interfaces:**
- Consumes: `packaging/windows.spec`（入口 `src/training_controller/app.py`，one-folder，`console=False`）。
- Produces: 三个 spec 入口一致；`.github/workflows/build.yml` 在 `push: tags: ['v*']` 与 `workflow_dispatch` 时运行，matrix 为 `windows-latest`、`macos-latest`、`ubuntu-latest`，产物命名 `TrainingController-<version>-<platform>`。

- [ ] **Step 1: 写失败测试**

`tests/test_build_config.py` 断言：三个 spec 文件存在且都引用 `training_controller/app.py`；`macos.spec` 含 `BUNDLE(`；`linux.spec` 含 `COLLECT(`；workflow 文本含三个 runner、`'v*'` tag 触发、`workflow_dispatch`、`pytest -q`，以及一个冒烟步骤调用 `QT_QPA_PLATFORM=offscreen`。

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_build_config.py -v`
Expected: FAIL（spec 与 workflow 不存在）

- [ ] **Step 3: 实现 spec 与 workflow**

- `packaging/macos.spec`：在 windows.spec 基础上加 `BUNDLE(...)`，`console=False`，`target_arch=None`。
- `packaging/linux.spec`：one-folder，`console=False`。
- workflow 步骤：checkout → setup-python 3.11 → `pip install -e ".[dev]"` → `python -m pytest -q` → PyInstaller 对应 spec → 平台打包（Windows 用 Inno Setup 见 Task 5；macOS 用 `hdiutil`；Linux 用 `appimagetool`）→ 冒烟（`QT_QPA_PLATFORM=offscreen` 启动应用 5 秒后退出，退出码 0，且数据目录出现 `controller.db`）→ upload-artifact → tag 时创建 Release。
- Linux runner 需安装 `libegl1 libgl1`（offscreen 平台插件依赖）。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest tests/test_build_config.py -v`
Expected: PASS

- [ ] **Step 5: 人工验证（不可在 Windows 上交叉验证）**

把分支推到远端触发 `workflow_dispatch`，确认三平台全部绿灯、产物可下载、冒烟步骤通过。
（推送分支属于共享状态操作，执行前需用户确认。）

- [ ] **Step 6: 提交**

```bash
git add packaging/macos.spec packaging/linux.spec .github/workflows/build.yml tests/test_build_config.py
git commit -m "build: add macOS and Linux packaging plus CI matrix"
```

### Task 5: Windows per-user 安装器

**Files:**
- Create: `packaging/installer/training_controller.iss`、`packaging/build_installer.py`
- Test: `tests/test_installer_config.py`

**Interfaces:**
- Consumes: `dist/TrainingController/`（PyInstaller one-folder 产物）。
- Produces: `packaging/build_installer.py` 中的 `build(dist_dir: Path, version: str, out_dir: Path, iscc: str = "ISCC.exe") -> Path`，返回生成的安装包路径；`iscc` 不存在时抛 `FileNotFoundError` 并提示安装 Inno Setup 6。

- [ ] **Step 1: 写失败测试**

`tests/test_installer_config.py` 断言：
- `.iss` 含 `PrivilegesRequired=lowest`、`DefaultDirName={userpf}\TrainingController`、`ArchitecturesAllowed=x64compatible`。
- `.iss` 不含 `%APPDATA%`、不含 `[InstallDelete]`（卸载不得删除用户数据）。
- `.iss` 不含任何硬编码盘符路径（正则检查 `D:\\`、`C:\\`）。
- `build()` 在 monkeypatch 的 `subprocess.run` 下，传入参数包含 `/DMyAppVersion=1.1.0` 与 `.iss` 路径。
- `iscc` 指向不存在的可执行文件时抛 `FileNotFoundError`。

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_installer_config.py -v`
Expected: FAIL（模块与 .iss 不存在）

- [ ] **Step 3: 实现 .iss 与 build()**

`.iss` 要点：`AppId` 用固定 GUID；`PrivilegesRequired=lowest`（per-user，免管理员）；安装目录 `{userpf}\TrainingController`；`[Files]` 用 `{src}\TrainingController\*` 递归；`[Icons]` 建开始菜单与桌面快捷方式；`[UninstallDelete]` 只清 `{app}`。`build()` 组装 `ISCC.exe /DMyAppVersion=<version> /O<out_dir> <iss>` 并返回产物路径。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest tests/test_installer_config.py -v`
Expected: PASS

- [ ] **Step 5: 人工验证（含空格与中文路径）**

在 Windows 上构建安装包，安装到 `C:\用户 测试\Training Controller`，确认：可启动、数据目录可写、卸载后 `%APPDATA%\TrainingController` 数据仍在、重装后历史可见。

- [ ] **Step 6: 提交**

```bash
git add packaging/installer/training_controller.iss packaging/build_installer.py tests/test_installer_config.py
git commit -m "build: add per-user Windows installer that preserves user data"
```

### Task 6: 可选代码签名与未签名指引

**Files:**
- Create: `packaging/sign_windows.py`
- Modify: `README.md`（新增"安装与签名"小节）
- Test: `tests/test_sign_windows.py`

**Interfaces:**
- Consumes: 待签名的 `.exe`/安装包路径。
- Produces: `packaging/sign_windows.py` 中的 `sign(exe: Path, *, pfx: str | None, password: str | None, timestamp_url: str = "http://timestamp.digicert.com") -> bool`，返回是否已签名；证书缺失或 signtool 不可用时返回 `False`，不抛异常。证书通过环境变量 `TPC_SIGN_PFX` / `TPC_SIGN_PFX_PASSWORD` 提供，不写入仓库。

- [ ] **Step 1: 写失败测试**

`tests/test_sign_windows.py` 断言：
- 未配置 PFX 时返回 `False`，且不调用 `subprocess.run`。
- 配置 PFX 时，`subprocess.run` 参数含 `/fd`、`SHA256`、`/tr`、timestamp_url、`/f` 与 pfx 路径。
- `subprocess.run` 抛 `FileNotFoundError`（signtool 缺失）时返回 `False`。
- README 含"未知发布者"与"仍要运行"指引文本。

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_sign_windows.py -v`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现 sign() 并补 README**

`sign()` 读取环境变量；未配置则记录"未签名"并返回 `False`；配置则调用 `signtool sign /fd SHA256 /tr <timestamp_url> /f <pfx> /p <password> <exe>`。README 新增小节：未签名安装包遇到 SmartScreen 时的处理步骤（属性 → 解除锁定；或"更多信息"→"仍要运行"）、风险提示，以及如何确认来源。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest tests/test_sign_windows.py -v`
Expected: PASS

- [ ] **Step 5: 验证两种路径**

有证书：`signtool verify /pa <exe>` 通过。无证书：构建流程照常成功，产物可用。

- [ ] **Step 6: 提交**

```bash
git add packaging/sign_windows.py README.md tests/test_sign_windows.py
git commit -m "build: add optional code signing and unsigned-install guidance"
```

### Task 7: 只提示的更新检查

**Files:**
- Create: `src/training_controller/services/update_service.py`、`src/training_controller/ui/update_banner.py`
- Modify: `src/training_controller/app.py`、`src/training_controller/ui/main_window.py`
- Test: `tests/services/test_update_service.py`、`tests/ui/test_main_window.py`

**Interfaces:**
- Consumes: `training_controller.version.__version__`；`MainWindow.__init__(run_service, schedule_service=None, parent=None)` 现有签名。
- Produces:

```python
@dataclass(frozen=True)
class UpdateInfo:
    current: str
    latest: str
    url: str

class UpdateService:
    def __init__(self, current_version: str, repo: str, cache_path: Path,
                 *, timeout_s: float = 5.0, now: Callable[[], datetime]) -> None: ...
    def check(self) -> UpdateInfo | None: ...
```

`MainWindow.__init__` 新增关键字参数 `update_service: UpdateService | None = None`（默认 `None`，现有 UI 测试不受影响）；`MainWindow` 新增 `Signal(object)` 用于把后台结果送回主线程。`UpdateBanner` 提供 `show_update(info: UpdateInfo) -> None`、`clear() -> None` 与 `open_requested = Signal(str)`。

行为约束（必须按此实现）：
- 请求 `https://api.github.com/repos/{repo}/releases/latest`，`Accept: application/vnd.github+json`，`User-Agent: training-controller/<version>`；只用 `urllib.request` + `json`。
- 缓存文件为 JSON：`{"checked_at": <UTC ISO8601>, "latest": <tag>, "url": <html_url>}`；距上次检查不足 24 小时直接用缓存，不发 HTTP。
- 任何失败（`URLError`、超时、非 200、403 限流、JSON 解析失败、tag 不是 `vX.Y.Z`）→ 返回 `None`，不抛异常、不重试。
- 版本比较按 `(major, minor, patch)` 整数；`latest <= current` → `None`。
- 不下载、不安装、不上报任何用户数据。

- [ ] **Step 1: 写失败测试（服务层）**

`tests/services/test_update_service.py` 用 monkeypatch 替换 `urllib.request.urlopen`，覆盖：
- 远端 `v1.2.0` > 当前 `1.1.0` → 返回 `UpdateInfo(current="1.1.0", latest="1.2.0", url=<html_url>)`。
- 远端 `v1.1.0` 或 `v1.0.9` → `None`。
- `URLError` → `None`；`HTTPError(403)` → `None`。
- tag 为 `nightly` → `None`。
- 缓存未过期 → `urlopen` 未被调用；缓存已过期 → 重新请求并写回缓存文件。

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/services/test_update_service.py -v`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现 UpdateService**

按上述行为约束实现；`check()` 内部捕获所有异常并返回 `None`，写缓存失败也不得影响返回值。

- [ ] **Step 4: 运行服务层测试确认通过**

Run: `python -m pytest tests/services/test_update_service.py -v`
Expected: PASS

- [ ] **Step 5: 写失败测试（UI 层）**

在 `tests/ui/test_main_window.py` 新增用例：构造带 fake `update_service`（`check()` 返回固定 `UpdateInfo`）的 `MainWindow`，触发结果信号后断言横幅文本包含新版本号；并断言 `start_button`、`continue_button`、`pause_button`、`stop_button` 的 `isEnabled()` 与未注入 `update_service` 的窗口完全一致（更新提示不得影响控制面板）。

- [ ] **Step 6: 运行 UI 测试确认失败**

Run: `python -m pytest tests/ui/test_main_window.py -v`
Expected: 新增用例 FAIL

- [ ] **Step 7: 实现 UpdateBanner 与 MainWindow/app 接线**

`MainWindow` 在 `update_service` 非 `None` 时，于窗口显示后用 daemon 线程调用 `check()`，结果经 `Signal(object)` 回到主线程并调用 `self.update_banner.show_update(info)`；`app.py` 创建 `UpdateService`（repo 为 `Grove-vuslat/TCP_GroveApp`，缓存路径在数据目录下 `update-cache.json`）并传入 `MainWindow`。

- [ ] **Step 8: 运行测试确认通过**

Run: `python -m pytest tests/services/test_update_service.py tests/ui/test_main_window.py -v`
Expected: PASS

- [ ] **Step 9: 人工验证离线行为**

断网启动应用：正常启动、无错误弹窗、日志无 traceback；恢复网络后再次启动，横幅出现。

- [ ] **Step 10: 提交**

```bash
git add src/training_controller/services/update_service.py src/training_controller/ui/update_banner.py src/training_controller/app.py src/training_controller/ui/main_window.py tests/services/test_update_service.py tests/ui/test_main_window.py
git commit -m "feat: add opt-in update check that only prompts the user"
```

### Task 8: 升级不丢数据

**Files:**
- Test: `tests/storage/test_upgrade_preserves_data.py`（不改 `src/`）

**Interfaces:**
- Consumes: `training_controller.storage.database.Database`、`SCHEMA_VERSION`、`training_controller.services.run_service.RunService.list_tasks()`。

- [ ] **Step 1: 写测试**

用原生 `sqlite3` 手工建库：执行当前 `SCHEMA_SQL`，`PRAGMA user_version = 2`，插入 `jobs`、`runs`、`metrics`、`checkpoints`、`task_list` 各至少一行（`task_list` 含 `position=0` 的控制任务）。断言：
- `Database(path).initialize()` 后 `schema_version == SCHEMA_VERSION`。
- 五张表的行数与关键字段与插入值逐一相等。
- `RunService(db).list_tasks()` 的第一项仍是原 `job_id`。
- 另建 `user_version = SCHEMA_VERSION + 1` 的库，`initialize()` 仍抛 `RuntimeError`（现有保护不被回归）。

- [ ] **Step 2: 运行测试**

Run: `python -m pytest tests/storage/test_upgrade_preserves_data.py -v`
Expected: 首次运行为 FAIL（文件不存在）；实现测试文件后 PASS。阶段 0 不改 schema，本任务把"覆盖安装不丢数据"钉成回归测试。

- [ ] **Step 3: 提交**

```bash
git add tests/storage/test_upgrade_preserves_data.py
git commit -m "test: pin that upgrading preserves existing database content"
```

### Task 9: 体积受控

**Files:**
- Create: `packaging/check_bundle_size.py`
- Modify: `.github/workflows/build.yml`（增加体积检查步骤）
- Test: `tests/test_bundle_size.py`

**Interfaces:**
- Produces: `packaging/check_bundle_size.py` 中的 `dir_size_mb(path: Path) -> float` 与 `assert_under(path: Path, limit_mb: float) -> None`（超限抛 `AssertionError`，消息中列出最大的 10 个子项）。

- [ ] **Step 1: 写失败测试**

`tests/test_bundle_size.py` 在 `tmp_path` 造已知大小的文件，断言 `dir_size_mb` 返回值误差在 0.1MB 内；断言 `assert_under` 在超限时抛 `AssertionError` 且消息包含最大子项名。

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_bundle_size.py -v`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现检查脚本并在 workflow 中调用**

上限取 **80 MB**（不是最初设想的 40–60MB：PySide6/Qt 自身占大头，需先量化再谈进一步裁剪）。workflow 在 PyInstaller 之后执行 `python packaging/check_bundle_size.py dist/TrainingController --limit 80`。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest tests/test_bundle_size.py -v`
Expected: PASS

- [ ] **Step 5: 量化并裁剪**

Run: `du -sh dist/TrainingController/_internal/* | sort -h | tail -20`
Expected: 找出最大子项。仅当某模块确定未被控制器使用时，才加入 `packaging/windows.spec` 的 `excludes`；每次裁剪后必须重跑 `python -m pytest -q` 与 offscreen 启动冒烟。

- [ ] **Step 6: 重新构建并复测**

Run: `python -m PyInstaller --noconfirm packaging/windows.spec && python packaging/check_bundle_size.py dist/TrainingController --limit 80`
Expected: 体积 ≤ 80 MB，退出码 0。

- [ ] **Step 7: 提交**

```bash
git add packaging/check_bundle_size.py packaging/windows.spec .github/workflows/build.yml tests/test_bundle_size.py
git commit -m "build: cap bundle size and guard it in CI"
```

### Task 10: 发布脚本、变更日志与计数口径

**Files:**
- Create: `packaging/release.py`、`CHANGELOG.md`、`docs/release/distribution-metrics.md`
- Modify: `pyproject.toml`（`[project.optional-dependencies] dev` 增加 `twine>=5`）
- Test: `tests/test_release_script.py`

**Interfaces:**
- Produces: `packaging/release.py` 中的 `validate(version: str, tag: str, changelog: Path) -> list[str]`（返回问题列表，空表示通过）与 `main()`（只校验并打印待执行命令，**绝不调用 `git push`、`gh release create` 或 `twine upload`**）。

- [ ] **Step 1: 写失败测试**

`tests/test_release_script.py` 断言：
- `validate("1.1.0", "v1.0.0", changelog)` 返回非空。
- CHANGELOG 缺少该版本小节时返回非空。
- 版本、tag、CHANGELOG 一致时返回空列表。
- `main()` 在 monkeypatch 的 `subprocess.run` 下，所有调用参数中都不含 `push`、`release` 或 `upload`（钉住"不自动发布"）。

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_release_script.py -v`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现脚本与文档**

- `CHANGELOG.md`：新增 `## 1.1.0` 小节，列出本阶段能力（许可证与包元数据、SDK 独立包、三平台构建、安装器、可选签名、更新提示）。
- `docs/release/distribution-metrics.md`：定义口径——PyPI 下载（`training-controller` + `training-debugger`）+ GitHub Releases 资产下载 + 后续渠道包；说明 pip 下载含 CI 与依赖拉取、需按周去重观察；说明因不做遥测，真实使用以 Issue/讨论活跃度与渠道反馈为代理指标。
- `main()` 校验通过后打印**待人工执行**的完整命令清单：构建两个 wheel、`twine upload` 到 PyPI（需用户自己的 API Token）、`git tag`、推送 tag 触发 CI 产出安装包、创建 GitHub Release。脚本本身不执行其中任何一条。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest tests/test_release_script.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add packaging/release.py pyproject.toml CHANGELOG.md docs/release/distribution-metrics.md tests/test_release_script.py
git commit -m "build: add release validation script, changelog and download metrics definition"
```

### Task 11: 发布级人工验收

**Files:**
- Create: `docs/release/acceptance-checklist.md`（清单与执行记录写在此文件）

**Interfaces:**
- Consumes: Task 4–10 的产物（安装包、CI 产物、签名产物或未签名说明）。

- [ ] **Step 1: 写验收清单**

清单每项含"执行人 / 日期 / 结果 / 证据"，条目：
1. 干净 Windows 11 VM 安装安装器（含空格与中文路径）并成功启动。
2. 用**打包后**的程序控制一个**外部**训练脚本（非仓库示例）：启动、暂停、继续、停止、从检查点继续各 1 次，状态与曲线正确。
3. 人工 UI 操作 20 次循环，记录是否存在活动会话残留。
4. 关闭程序后无残留训练进程；卸载后用户数据仍在，重装后历史可见。
5. 未签名场景按 README 指引可走通。
6. macOS / Linux 产物在对应机器（或 CI 冒烟）可启动并写入 SQLite。
7. 30 分钟长跑（可选，不进 CI），单独留记录。

- [ ] **Step 2: 执行并记录**

逐项执行并把结果写入清单文件。1–6 全部通过才允许打 tag 发布；任一项失败则回到对应 Task 修复后重测。

- [ ] **Step 3: 提交**

```bash
git add docs/release/acceptance-checklist.md
git commit -m "docs: record release-level acceptance checklist and results"
```

---

## 阶段 0 完成门槛

- `python -m pytest -q` 全量通过。
- 三平台 CI 绿灯，产物可下载，冒烟通过。
- 体积 ≤ 80 MB。
- 验收清单 1–6 全部通过。
- **发布动作（打 tag、推送、创建 Release、上传 PyPI）需用户显式授权后手动执行。**

## 阶段 0 之后

进入阶段 1 前，必须先为 1A（零改造 shim）写出独立 spec 并确定 [2026-12-12-growth-master-roadmap.md](2026-12-12-growth-master-roadmap.md) §4 列出的设计决策，再写阶段 1 的任务级计划。
