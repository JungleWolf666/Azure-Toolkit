# Foundry Quota Booster 更新记录 / Changelog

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
