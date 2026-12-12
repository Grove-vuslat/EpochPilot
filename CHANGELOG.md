# Changelog

## 1.1.0

第一个可分发版本。仍是面向单机训练调试的桌面控制器，新增了让它可以被公开下载、安装和追踪的基础设施：

- **许可证与包元数据**：Apache-2.0 开源许可，PyPI 元数据（README、classifiers、项目链接）补齐，版本号改为单一来源。
- **SDK 独立包**：`epochpilot-sdk` 可单独 `pip install`，零第三方依赖，训练脚本接入 TPCP 1.0 不再需要克隆仓库。
- **三平台构建**：Windows / macOS / Linux 的 PyInstaller 一键构建，CI 在打 tag 时自动产出三平台压缩包。
- **Windows 安装器**：Inno Setup 按用户安装（无需管理员权限），支持自定义安装目录；安装界面为英文。
- **可选代码签名**：提供 `packaging/sign_windows.py`，配置证书后自动签名；未签名时的 SmartScreen「未知发布者」处理步骤写入 README。
- **更新提示**：启动后后台检查 GitHub Releases，24 小时缓存、失败静默、只在界面顶部提示新版本，不自动下载或安装。
- **体积护栏**：CI 构建后检查安装目录体积，超出预算即失败；本次通过剔除未使用的 Qt 模块把 Windows 包从 175 MB 降到 122 MB。
- **升级不丢数据**：新增回归测试，确保覆盖安装后旧数据库内容与任务顺序保持不变。
- **统一更名**：项目更名为 EpochPilot——仓库 `Grove-vuslat/EpochPilot`，PyPI 包 `epochpilot`（主程序）与 `epochpilot-sdk`（训练侧 SDK，import 名 `epochpilot_sdk`），安装目录与可执行文件为 `EpochPilot`。原 `training_controller` / `training_debugger` / `training-debugger` 名称不再使用。

## 1.0.0

初始版本：TPCP 1.0 协议、训练控制台、调度、历史与检查点续训。
