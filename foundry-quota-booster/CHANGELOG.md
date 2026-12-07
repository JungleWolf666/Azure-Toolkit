# Foundry Quota Booster 更新记录 / Changelog

## v1.0.2 - 2026-12-07

已具备升级资格的订阅自动跳过、Tier 状态回写和多订阅运行指引。 / Skip eligible subscriptions, write tier status back to the CSV, and multi-subscription guidance.

- 新增：运行前并发查询所有订阅的 Tier，把 `current_tier`、`next_tier`、`upgrade_status`、`upgrade_date_utc` 四列回写到 `accounts.csv`（旧文件自动补列，文件权限保持不变）。
- 新增：已具备升级资格（`Available`）的订阅默认跳过，不发请求、不产生费用；`--include-eligible` 可继续冲刺。跳过时仍记录 Tier 变化和上一级的升级统计。
- 新增：`tools/check_tiers.py`，只读查询 CSV 中所有订阅的 Tier、升级资格和最早生效时间。
- 改进：在线查价兼容更多计价项命名和 1K/1M 计量单位，失败自动重试，并读取缓存输入单价；多个订阅同时启动时同一模型只查一次。
- 文档：按 Tier 拆分 CSV、多订阅同时运行的并发与带宽估算、本地或 VM 的判断清单、VM 托管标识配置步骤，以及两条常见问题。

## v1.0.1 - 2026-12-01

多订阅运行修复。 / Fixes for running multiple subscriptions.

- 修复：同时运行多个订阅时，按 `Ctrl+C` 只能停止其中一个，其余会跑满整个 `duration`。
- 修复：某个订阅运行出错时，会连带中断其他订阅且不保存结果；现在只报告该订阅的错误。
- 修复：Tier 查询偶尔失败时会清空上次记录的 Tier，导致下次漏掉升级提醒和升级统计。
- 改进：Tier 查询明确指定订阅 ID，不再依赖 `az` 当前默认订阅。同一个 `accounts.csv` 只支持同一租户下的订阅。
- 改进：`accounts.csv` 中同一订阅多行时给出提示；订阅和 `name` 都重复的行会被跳过，避免结果互相覆盖。

## v1.0.0 - 2026-12-01

首个公开版本。 / First public release.

- 按 `accounts.csv` 对多个订阅同时并发请求，把 Token 吞吐维持在当前配额 Tier 上限附近。
- 推荐请求形态（约 8K 输入 + 100 输出）作为默认值：`prompt_repeat=10`、`max_tokens=100`。
- 默认利用 Azure 自动 prompt 缓存，费用按缓存单价估算；`--cache-bust` 可关闭缓存。
- 启动时逐步拉起并发（`--ramp-up`），到时间后限时取消在途请求（`--drain-seconds`）。
- 运行前查询订阅 Tier 和下一级升级资格（状态、最早生效时间），同时显示 UTC 和本地时间。
- Tier 变化保护：检测到升级后跳过当次运行，提示先调高部署 TPM；`--force` 可跳过提示。
- 自动统计每一级 Tier 的天数、运行次数、Token 和费用（`tier_transitions.csv`）。
- 结果文件中的时间统一为 UTC。
- 附带 `setup_vm.sh`，用于在 Azure Ubuntu VM 上一次性准备运行环境（可选）。
