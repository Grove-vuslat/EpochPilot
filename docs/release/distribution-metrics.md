# 下载量口径与观测方法

「100 万下载」是本项目的北极星指标，但它不是单一数字。Phase 0 之后按下述口径合并计算，并按周观察趋势。

## 计入的渠道

| 渠道 | 数据来源 | 说明 |
| --- | --- | --- |
| PyPI `training-controller` | pypistats.org 的 `without_mirrors` 数据 | pip 安装主程序 |
| PyPI `training-debugger` | pypistats.org 的 `without_mirrors` 数据 | pip 安装 SDK（覆盖 CI、容器与依赖解析） |
| GitHub Releases 资产 | GitHub API `releases` 各资产的 `download_count` | 三平台压缩包 + Windows 安装器 |
| 后续分发渠道 | 各渠道后台（如国内镜像、教学平台） | Phase 1/2 接入后再登记 |

## 已知偏差

- **pip 下载包含机器流量**：CI、镜像同步、依赖工具（如 Dependabot、Docker 构建）都会产生下载。因此 PyPI 数字只作趋势参考，不作宣传口径。
- **去重不可行**：PyPI 不提供去重后的独立用户数。我们每小时抓取一次增量，按周汇总，并与 Issue/讨论活跃度交叉验证。
- **Release 资产可被重复下载**：同一用户重复下载压缩包与安装器会重复计数。这是行业惯例，可接受。

## 代理指标（不做遥测）

本项目明确不做任何使用遥测，因此真实使用情况用以下代理指标观察：

- GitHub Issue / Discussion 的新增与响应时长；
- 更新检查的 User-Agent 命中（GitHub API 日志不可得，仅作为设计依据，不采集）；
- 社区渠道（教程、课程、视频）中提到的安装量反馈。

## 记录方式

每周在 `docs/release/metrics-log.md` 追加一行（日期、两个 PyPI 周下载、Release 资产累计、备注）。数字只用于判断阶段门是否达标，不对外发布未经去重的数字。
