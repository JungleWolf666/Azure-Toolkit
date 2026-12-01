# Foundry Quota Booster

**Azure Foundry 配额 Tier 自动提升工具**

中文 | [English](README_EN.md) · [版本与下载](https://github.com/JungleWolf666/Azure-Toolkit/releases?q=foundry-quota-booster&expanded=true) · [更新记录](CHANGELOG.md)

对指定模型部署持续发起并发请求，把 Token 吞吐维持在当前配额 Tier 的上限附近，为 Azure 基于消费趋势的自动 Tier 升级积累用量。每次运行会记录 Token 用量、状态码分布、预估费用和当前 Tier，并自动统计每一级 Tier 花了多少天和费用。

> Tier 升级由 Azure 依据较长时间的消费趋势、协议类型和付款历史综合判定，**单次运行不保证立即升级**，通常需要连续多天保持高用量。

## 1. 文件

| 文件 | 说明 |
|---|---|
| `quota_booster.py` | 主脚本 |
| `accounts.example.csv` | 配置模板，复制为 `accounts.csv` 后填写 |
| `prompt.txt` | 请求使用的提示词 |
| `requirements.txt` | Python 依赖 |
| `CHANGELOG.md` | 版本更新记录 |
| `setup_vm.sh` | 可选，仅在 Azure Ubuntu VM 上运行时使用（见第 6 节），本地运行不需要 |

## 2. 准备

1. **Python 3.9+**。
2. **专用的 Foundry 资源**：不要使用生产资源。达到目标 Tier 后删除该资源即可。
3. **模型部署**：推荐 `gpt-5-nano`（GlobalStandard），把部署 TPM 设为当前 Tier 的上限（见第 5 节）。
4. **Azure CLI（可选，用于查询 Tier）**：运行前执行 `az login`，账号需要对订阅有读取权限。未登录不影响运行，只是 Tier 显示为"未知"。

安装依赖：

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
cp accounts.example.csv accounts.csv
```

## 3. 配置 accounts.csv

每行一个订阅/Foundry 资源，所有行同时运行，互不影响。

- **同一个 `accounts.csv` 只放同一租户下的订阅**：运行前用 `az login --tenant <租户ID>` 登录该租户。不同租户的订阅请分别准备 CSV，分开运行。
- **每个订阅只写一行**：同一订阅、同一区域的部署共用 TPM 配额，Tier 记录也按订阅统计。重复时脚本会提示；订阅和 `name` 都相同的行会被跳过。
- **资源按总量计算**：所有行在同一个进程里运行，上传带宽和 CPU 按各行之和估算（见第 5 节）。例如 3 个 Tier 3 订阅同时运行，需要的带宽接近一个 Tier 5。订阅较多时建议在 Azure VM 上运行，或拆成多个 CSV 分机器运行。
- **同时运行多个脚本进程时**，每个进程必须用不同的 `--results-dir`，例如 `python3 quota_booster.py --accounts-file accounts_01.csv --results-dir results/group01`。多个进程同时写同一个 `results/` 会互相覆盖汇总文件。

| 列 | 说明 |
|---|---|
| `subscription` | Azure 订阅 ID（用于查询 Tier） |
| `name` | 可选别名，用于结果文件夹命名 |
| `base_url` | `https://<资源名>.openai.azure.com/openai/v1` |
| `api_key` | 该资源的 API Key |
| `model` | 模型**部署名** |
| `concurrency` | 并发数，按第 5 节表格设置；留空默认 35 |
| `duration` | 运行秒数；留空默认 3600 |
| `max_tokens` | 每次请求的输出上限；留空默认 100（推荐） |
| `prompt_repeat` | 把 `prompt.txt` 重复 N 次作为输入；留空默认 10（推荐，约 8K 输入） |

```csv
subscription,name,base_url,api_key,model,concurrency,duration,max_tokens,prompt_repeat
00000000-0000-0000-0000-000000000000,team-a,https://my-res.openai.azure.com/openai/v1,<api-key>,gpt-5-nano,35,3600,100,10
```

> `accounts.csv` 含明文 Key，请勿分发，建议 `chmod 600 accounts.csv`。完成后删除测试资源或轮换 Key。

## 4. 运行

```bash
python3 quota_booster.py
```

运行中每 10 秒打印一次进度（RPM、TPM、Token、缓存命中、费用、状态码），结束后输出汇总并写入 `results/`。运行前会显示订阅当前 Tier，以及下一级的升级资格和最早生效时间（同时给出 UTC 和本地时间），并记录到 `tier_log.csv`。按 `Ctrl+C` 可提前结束，已有统计会照常保存。

**长时间运行**：进程需要持续约 1 小时，请避免电脑睡眠或关闭终端。

- macOS：`nohup caffeinate -is python3 quota_booster.py > run.log 2>&1 &`，用 `tail -f run.log` 查看进度。
- Linux：在 `tmux` 会话中运行。
- Windows：把电源设置中的睡眠改为"从不"。

常用参数：

| 参数 | 说明 |
|---|---|
| `--accounts-file` | 指定配置文件，默认 `./accounts.csv` |
| `--cache-bust` | 关闭 prompt 缓存（默认开启缓存，费用约为关闭时的 1/5） |
| `--force` | Tier 刚升级时仍按当前配置运行（默认会跳过并提示先调整 TPM） |
| `--no-tier-check` | 不查询 Tier |
| `--no-price-lookup` | 不联网查价，只用内置单价 |

## 5. 各 Tier 推荐配置（gpt-5-nano，GlobalStandard）

所有 Tier 统一使用 `prompt_repeat=10`、`max_tokens=100`、`duration=3600`，只需调整部署 TPM 和 `concurrency`。

| 当前 Tier | 部署 TPM | `concurrency` 起始值 | 建议运行位置 | 约每小时费用 |
|---|---:|---:|---|---:|
| Tier 1 | 5M | 35 | 本地电脑 | $3 |
| Tier 2 | 16M | 110 | 本地电脑 | $10 |
| Tier 3 | 46M | 300 | 本地电脑或 Azure VM | $29 |
| Tier 4 | 90M | 600 | Azure VM | $55 |
| Tier 5 | 150M | 1000 | Azure VM | $92 |
| Tier 6 | 225M | 1500 | Azure VM | $138 |

- TPM 上限来自[官方配额文档](https://learn.microsoft.com/azure/ai-foundry/openai/quotas-limits)，以最新页面为准。
- 出现少量 429（5–10%）说明已用满配额，属正常现象；被拒绝的请求不计费。没有 429 时适当提高并发。
- 费用为估算值（开启缓存），以 Azure 账单为准。
- 本地运行的主要限制是**上传带宽**：约需 Tier 3 27 Mbps、Tier 4 55 Mbps、Tier 5 90 Mbps、Tier 6 135 Mbps，并建议预留 20–30% 余量。不要经过代理。

**每次升级后**：

1. 显示“升级资格: 下一级 Tier X，状态 已具备升级资格”时，说明订阅已获得升级资格，将在显示的最早生效时间之后自动升级（实际生效时间以 Azure 为准，可能晚于该时间）。Azure 的资格邮件里的链接只用于选择留在当前 Tier，需要升级时不要点击。
2. 脚本检测到 Tier 变化时会跳过当次运行，并记录上一级 Tier 的天数和费用。
3. 在 Foundry 门户把部署 TPM 调到新 Tier 上限。
4. 按上表修改 `concurrency`。
5. 把 `duration` 临时改为 120 短测，确认出现少量 429；然后改回 3600，每天固定时间运行。

## 6. 在 Azure VM 上运行（Tier 4 及以上）

在 **Foundry 资源所在区域**创建 Ubuntu 24.04 VM，规格 **`Standard_D4s_v5`**（4 vCPU / 16 GB）即可覆盖 Tier 1–6：脚本是单进程，主要依赖单核性能和网络，更多 vCPU 帮助不大。身份验证选 SSH 公钥，网络安全组只允许自己的 IP 访问 22 端口。

VM 需要在 Azure 门户或 Azure CLI 中自行创建；`setup_vm.sh` 只负责在已创建的 VM 内安装 Python 环境、依赖、tmux 和 Azure CLI，并调高文件句柄上限。

```bash
# 本机：上传
scp -i <key> -r foundry-quota-booster azureuser@<IP>:~/

# VM：首次准备
ssh -i <key> azureuser@<IP>
cd ~/foundry-quota-booster && bash setup_vm.sh --with-az
nano accounts.csv
exit                                   # 重新登录使配置生效

# VM：每次运行
ssh -i <key> azureuser@<IP>
tmux new -s qb                         # 断线后用 tmux attach -t qb 重新查看
cd ~/foundry-quota-booster && source .venv/bin/activate
python quota_booster.py                # Ctrl+B 再按 D 离开会话，运行不受影响
```

- **查询 Tier**：在 VM 上执行 `az login --use-device-code`；如果被条件访问策略阻止，可为 VM 开启系统分配的托管标识、授予订阅"读者"角色，然后改用 `az login --identity`。
- **取回结果**：`scp -i <key> -r azureuser@<IP>:~/foundry-quota-booster/results ./results_vm`。从本地换到 VM 时，把本地的 `results/` 目录也上传到 VM 的 `foundry-quota-booster` 目录下，统计会接着记录。
- **节省费用**：每次运行结束后在门户中**停止（解除分配）** VM，停止后不收取计算费用。

## 7. 模型选择

推荐使用 **`gpt-5-nano`（GlobalStandard）**：同档位中 TPM 上限最高、单价最低（每百万 token 输入 $0.05、缓存输入 $0.005、输出 $0.40）。

`gpt-5-nano` 退役后，按以下标准选择替代模型：

1. **状态为 GA**，不选 legacy 或已公布退役日期的模型（见[模型退役页面](https://learn.microsoft.com/azure/ai-foundry/openai/concepts/model-retirements)）。
2. **各 Tier 的 TPM 上限尽量高**（见[配额文档](https://learn.microsoft.com/azure/ai-foundry/openai/quotas-limits)），同样时间能产生更多用量。
3. **输入和缓存输入单价尽量低**：请求以输入为主，输出单价影响较小。
4. **支持 GlobalStandard 部署**，并在 Foundry 资源所在区域可用。

通常就是当时最新一代的 `nano` 型号。选定后：

1. 在 Foundry 中部署新模型，把 `accounts.csv` 的 `model` 改为新部署名。
2. 在 `quota_booster.py` 的 `PRICE_TABLE` 中补充单价，否则费用显示为"未知"。
3. 按新模型的 TPM 上限重新估算并发（约为目标 TPM ÷ 150,000），再用 `duration=120` 短测校准。

> 如果没有提前更换，GlobalStandard 部署在模型退役时会被自动升级到微软指定的替代模型，部署名不变，但单价和 TPM 上限可能不同，同样需要执行上面的第 2、3 步。

## 8. 输出结果

每个订阅一个文件夹 `results/<别名_订阅ID前8位>/`：

| 文件 | 内容 |
|---|---|
| `run_<时间戳>.txt` | 单次运行汇总 |
| `history.csv` | 每次运行一行 |
| `cumulative_summary.txt` | 累计请求数、Token 和费用 |
| `tier_log.csv` | 每次运行的 Tier、UTC 开始时间，以及运行前查到的升级资格（下一级、状态、最早生效时间） |

`results/` 根目录下：

- `fleet_index.csv`：每个订阅一行，包含最近一次运行结果和当前 Tier。
- `tier_transitions.csv`：每次升级自动追加一行，记录该 Tier 的起止时间、天数、运行次数、累计 Token 和费用。

**时间约定**：CSV 里的时间一律是 UTC（带 Z），与 Azure 后台一致，便于跨机器、跨时区对照；屏幕和运行汇总里同时显示本地时间。`run_<时间戳>.txt` 文件名是运行结束时的本机本地时间。

## 9. 常见问题

| 现象 | 处理 |
|---|---|
| 找不到账号列表文件 | 按第 2 节复制模板为 `accounts.csv` |
| 大量 401 | API Key 错误或已轮换 |
| 大量 404 / DeploymentNotFound | `model` 列应填写**部署名** |
| 429 | 已用满配额，正常现象；占比明显过高时适当降低并发 |
| 少量 500 / 超时 | 服务端偶发抖动，可忽略；明显增多时降低并发 |
| TPM 达不到上限且没有 429 | 提高并发；本地运行时检查上传带宽，或改用 Azure VM |
| Tier 显示"未知" | Azure CLI 未登录、登录的不是该订阅所属租户，或没有订阅读取权限，不影响运行 |
| 运行后 Tier 没变化 | 正常，需要持续多天运行 |
