# Azure-Toolkit

Azure 相关脚本与工具集合，每个子目录是一个独立项目，各自附带 README、依赖和配置模板。

A collection of Azure scripts and tools. Each subfolder is a self-contained project with its own README, dependencies and configuration template.

## 项目 / Projects

| 项目 / Project | 说明 / Description |
|---|---|
| [foundry-quota-booster](foundry-quota-booster/) | 持续把 Azure Foundry 模型部署的 Token 吞吐维持在当前配额 Tier 上限附近，推动订阅自动升级 Tier，并记录每一级的天数、Token 和费用。 / Keeps an Azure Foundry deployment near its quota-tier TPM limit to drive automatic tier upgrades, and records days, tokens and cost per tier. |

## 相关仓库 / Related repositories

- [AzureFoundryAIAutomation](https://github.com/JungleWolf666/AzureFoundryAIAutomation)：订阅准备、Foundry 资源创建、模型部署和配额扩容的 PowerShell 脚本。 / PowerShell scripts for subscription provisioning, Foundry resource creation, model deployment and quota scaling.

## 安全 / Security

- 各项目的真实配置（如 `accounts.csv`）、运行结果和密钥均已在 `.gitignore` 中排除，请勿提交。
- Real configuration files (such as `accounts.csv`), run results and keys are excluded by `.gitignore`; never commit them.

## 许可证 / License

[MIT](LICENSE)
