# Azure-Toolkit

Azure 相关脚本与工具集合，每个子目录是一个独立项目，各自附带 README、依赖和配置模板。

A collection of Azure scripts and tools. Each subfolder is a self-contained project with its own README, dependencies and configuration template.

## 项目 / Projects

| 项目 / Project | 说明 | Description | 版本 / Releases |
|---|---|---|---|
| [Foundry Quota Booster](foundry-quota-booster/) | 把 Azure Foundry 模型部署的用量维持在当前配额 Tier 上限附近，推动订阅自动升级 Tier，并记录每一级的天数、Token 和费用。 | Keeps an Azure Foundry deployment near its quota-tier limit to drive automatic tier upgrades, and records days, tokens and cost per tier. | [下载 / Download](https://github.com/JungleWolf666/Azure-Toolkit/releases?q=foundry-quota-booster&expanded=true) |

每个项目的版本单独发布，Tag 格式为 `<项目文件夹>-vX.Y.Z`；点击“下载”只显示该项目的版本。 / Each project is released separately with tags named `<project-folder>-vX.Y.Z`; the Download link shows only that project's releases.

## 相关仓库 / Related repositories

- [AzureFoundryAIAutomation](https://github.com/JungleWolf666/AzureFoundryAIAutomation)：订阅准备、Foundry 资源创建、模型部署和配额扩容的 PowerShell 脚本。 / PowerShell scripts for subscription provisioning, Foundry resource creation, model deployment and quota scaling.

## 安全 / Security

- 各项目的真实配置（如 `accounts.csv`）、运行结果和密钥均已在 `.gitignore` 中排除，请勿提交。
- Real configuration files (such as `accounts.csv`), run results and keys are excluded by `.gitignore`; never commit them.

## 许可证 / License

[MIT](LICENSE)
