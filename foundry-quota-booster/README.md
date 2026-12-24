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
| `tools/check_tiers.py` | 可选，只读查询 `accounts.csv`（或指定的其他 CSV）里所有订阅的当前 Tier，不发送任何推理请求、不产生费用，见第 3.1 节 |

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
- **同时运行多个脚本进程时**，每个进程必须用不同的 `--results-dir`，例如 `python3 quota_booster.py --accounts-file accounts_01.csv --results-dir results/group01`。多个进程同时写同一个 `results/` 会互相覆盖汇总文件（`fleet_index.csv` 等）。**如果是一次只跑一个 CSV（串行，不同时有两个进程在跑）**，共享默认的 `results/` 目录是安全的，不需要额外加 `--results-dir`——每个账号本来就按"名字+订阅ID前缀"分到独立子文件夹，互不覆盖。

| 列 | 说明 |
|---|---|
| `name` | 订阅名称（别名），用于结果文件夹命名，建议填写 |
| `subscription` | Azure 订阅 ID（用于查询 Tier） |
| `current_tier` | 订阅当前所处的 Tier，**由脚本自动回写，无需手填**，例如 `Tier 2` |
| `next_tier` | 下一级 Tier；`None` 表示暂无下一级信息 |
| `upgrade_status` | 升级资格状态，**由脚本自动回写**：`Available` = 已具备升级资格；`None` = 暂无下一级资格；`Unknown` = 有下一级信息但状态未知。已是 `Available` 的订阅运行时会被跳过（见下文） |
| `upgrade_date_utc` | 下一级 Tier 的最早生效时间，**由脚本自动回写**，UTC 带 Z（如 `2026-12-07T09:16:59Z`，北京时间加 8 小时）；暂无下一级写 `None` |
| `base_url` | `https://<资源名>.openai.azure.com/openai/v1` |
| `api_key` | 该资源的 API Key |
| `model` | 模型**部署名** |
| `concurrency` | 并发数，按第 5 节表格设置；留空默认 35 |
| `duration` | 运行秒数；留空默认 3600 |
| `max_tokens` | 每次请求的输出上限；留空默认 100（推荐） |
| `prompt_repeat` | 把 `prompt.txt` 重复 N 次作为输入；留空默认 10（推荐，约 8K 输入） |
| `target_tier` | 可选，目标 Tier，如 `Tier 4`；留空默认 `Tier 6`。达到目标后自动跳过，不再产生费用 |

> 脚本按**列名**读取，调整列顺序不影响运行。`current_tier`、`next_tier`、`upgrade_status`、`upgrade_date_utc` 四列固定放在 `name`、`subscription` 之后：旧文件缺少这几列时，首次运行会自动补上并排到该位置。**新增订阅时这几列可以留空，也可以直接填 `Unchecked`**，脚本会把空单元格统一补成 `Unchecked`，表示"尚未查到"；查到真实值后自动覆盖，查询失败时保留原值不覆盖。这几列只保存**最新一次的快照**；每次运行的历史记录仍在结果目录的 `tier_log.csv` 里（它还要用来统计每个 Tier 花了多少天/费用，不能删）。CSV 里每行的 `concurrency`、`duration` 优先于命令行参数，命令行里的同名参数只在 CSV 留空时生效。

```csv
name,subscription,current_tier,next_tier,upgrade_status,upgrade_date_utc,base_url,api_key,model,concurrency,duration,max_tokens,prompt_repeat
team-a,00000000-0000-0000-0000-000000000000,Unchecked,Unchecked,Unchecked,Unchecked,https://my-res.openai.azure.com/openai/v1,<api-key>,gpt-5-nano,35,3600,100,10
```

> `accounts.csv` 含明文 Key，请勿分发，建议 `chmod 600 accounts.csv`。完成后删除测试资源或轮换 Key。

**已具备升级资格的订阅自动跳过**：每次运行开始前，脚本会并发查询所有订阅的 Tier，把结果写回 `current_tier` / `next_tier` / `upgrade_status` / `upgrade_date_utc` 四列，并**跳过状态为 `Available` 的订阅**（不发送任何请求、不产生费用）。Azure 会在该订阅的"最早生效时间"之后自动升级，不需要继续提额（实测：资格出现后暂停运行，仍按时升级）。升级后下一级资格可能紧接着就出现，订阅会继续被跳过；脚本仍会记录这次 Tier 变化（`tier_transitions.csv`）并提醒调高部署 TPM。如果过了最早生效时间仍未升级，加 `--include-eligible` 让这些订阅继续提额；超过最早生效时间 48 小时仍未升级的订阅，脚本运行时会自动恢复提额（只在你运行脚本时判断，不会自行在后台运行）。已达到 `target_tier` 的订阅也会自动跳过（`--include-eligible` 对它无效，需要继续时调高 `target_tier`）。两种跳过都会在 `tier_log.csv` 中记一行（`skipped_eligible` / `skipped_target`）。每次升级后至少运行一次脚本（被跳过也可以），升级统计才会写入 `tier_transitions.csv`。如果两次运行之间连续升了多级，中间 Tier 没有运行记录，脚本会提示，并把升级统计合并成一行（天数包含中间 Tier）：

```bash
python quota_booster.py --accounts-file accounts_tier3.csv --include-eligible
```

> 回写只更新这四列，其余内容和文件权限保持不变；写入失败（例如文件被占用）只会打印提示，不影响运行。查询失败（未登录 `az` 等）的订阅不会被跳过，也不会覆盖原有的值。

### 3.1 按 Tier 拆分 accounts.csv（订阅多、Tier 不同时）

订阅数量多、分处不同 Tier 时，不建议把所有订阅塞进一个 `accounts.csv` 同时跑：不同 Tier 的推荐并发差异很大（见第 5 节），混在一起会出现带宽互相争抢（参考 5.2 节）。推荐做法：

1. **按 Tier 拆成多个 CSV**，文件名体现内容，例如 `accounts_tier1.csv`、`accounts_tier2.csv`、`accounts_tier3.csv`。
2. **用 `--accounts-file` 指定要跑的那个文件**，一次只跑一个 Tier：
   ```bash
   python quota_booster.py --accounts-file accounts_tier1.csv
   ```
3. **在 VM 上用 tmux 会话名对应 CSV 名**，方便区分和重新连接查看：
   ```bash
   tmux new -s tier1
   python quota_booster.py --accounts-file accounts_tier1.csv
   # Ctrl+B 再按 D 离开，之后用 tmux attach -t tier1 重新连接
   ```
4. **先用 `tools/check_tiers.py` 核对分类是否正确**，尤其是刚获得升级资格、还没正式变更 Tier 的订阅容易被误放进新 Tier 的文件里（此时并发也要按**当前** Tier 设置，不要按目标 Tier 设置）：
   ```bash
   ./.venv/bin/python tools/check_tiers.py accounts_tier1.csv
   ```
5. **托管身份按需追加授权**：VM 用托管身份查询 Tier 时（见 6.1 节），新增的订阅默认没有权限，需要单独执行一次角色分配；多个 CSV 文件共用同一个 VM 托管身份即可，不用每个文件单独配置。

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
| `--no-tier-check` | 不查询 Tier（同时也不会做升级资格跳过） |
| `--include-eligible` | 已具备升级资格（`Available`）的订阅默认被跳过，加此开关则仍然继续提额 |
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

### 5.1 同时为多个订阅提额（以一次 10 个订阅为例）

上表是**单个订阅**的推荐配置。实际场景常常是 `accounts.csv` 里一次放多个订阅、在同一个进程里同时提额——这时并发数和所需带宽要按**订阅数量总和**估算，不能只看单个订阅那一行（见第 3 节"资源按总量计算"的说明）。下表以 10 个同 Tier 订阅同时运行为例：

| 10 个同 Tier 订阅同时提额 | 总并发 | 总目标 TPM | 预估总带宽（含 20–30% 余量） | 建议运行位置 |
|---|---:|---:|---:|---|
| 10 × Tier 1 | 350 | 50M | 约 36–39 Mbps | 本地电脑（普通宽带即可，已实测验证） |
| 10 × Tier 2 | 1100 | 160M | 约 115–125 Mbps | 本地千兆宽带/专线，或 Azure VM |
| 10 × Tier 3 | 3000 | 460M | 约 330–360 Mbps | 建议 Azure VM |
| 10 × Tier 4 | 6000 | 900M | 约 650–700 Mbps | Azure VM |
| 10 × Tier 5 | 10000 | 1500M | 约 1.1–1.2 Gbps | 建议拆成多台 Azure VM 分别运行 |
| 10 × Tier 6 | 15000 | 2250M | 约 1.6–1.8 Gbps | 建议拆成多台 Azure VM 分别运行 |

折算方法：总并发 = 单订阅并发 × 订阅数；总目标 TPM = 单订阅 TPM × 订阅数；总带宽按"每 1M 目标 TPM 约需 0.6 Mbps"估算（和上面单订阅的带宽数字换算比例一致）。订阅数不是 10 时按比例缩放即可，例如 17 个 Tier 1 订阅 ≈ 595 并发、85M 目标 TPM、约 61–66 Mbps 带宽。

### 5.2 快速判断：本地电脑还是 Azure VM

跑之前按下面的清单快速判断，不用每次都重新算：

1. **测本机实际上传带宽**：macOS 用 `networkQuality`，其他系统可用 `speedtest-cli`。不要在开着代理（如 V2Ray）的情况下测，代理会拖慢实测值也可能影响脚本本身的 DNS 解析。
2. **按 5.1 的表或折算方法估算这次要跑的总带宽需求**。
3. **对比**：如果总带宽需求超过实测上传带宽的 **70%**，或者组合里有 Tier 3 及以上的订阅且总数较多，直接上 Azure VM，不要在本地硬跑——本地硬跑的表现是开始出现 `ConnectionTimeoutError`/`client_request_body_timeout`/`ClientOSError` 这类网络层错误，而不是正常的 429 限流，钱花了但效果打折。
4. **检查文件句柄上限**（`ulimit -n`）：总并发超过几百时，默认上限（macOS 通常 256、Linux 通常 1024）可能不够，本地按需调高，VM 用 `setup_vm.sh` 已自动设置为 65535。
5. **低并发（Tier 1/2、订阅数不多）优先选本地电脑**，省去开 VM 的时间和费用；Tier 3 及以上或订阅数较多时优先选 Azure VM，带宽、文件句柄都更宽裕。

**每次升级后**：

1. 显示“升级资格: 下一级 Tier X，状态 已具备升级资格”时，说明订阅已获得升级资格，将在显示的最早生效时间之后自动升级（实际生效时间以 Azure 为准，可能晚于该时间）。Azure 的资格邮件里的链接只用于选择留在当前 Tier，需要升级时不要点击。
2. 脚本检测到 Tier 变化时会跳过当次运行，并记录上一级 Tier 的天数和费用。
3. 在 Foundry 门户把部署 TPM 调到新 Tier 上限。
4. 按上表修改 `concurrency`。
5. 把 `duration` 临时改为 120 短测，确认出现少量 429；然后改回 3600，每天固定时间运行。

## 6. 在 Azure VM 上运行（Tier 4 及以上）

在 **Foundry 资源所在区域**创建 Ubuntu 24.04 VM，规格 **`Standard_D4s_v5`**（4 vCPU / 16 GB）可以覆盖单个订阅 Tier 1–6、以及几个订阅的小规模批量提额：脚本是单进程，主要依赖单核性能和网络，大部分场景下更多 vCPU 帮助不大。身份验证选 SSH 公钥，网络安全组只允许自己的 IP 访问 22 端口。

> **批量为多个订阅提额时的规格提醒**：按 5.1 节估算，带宽一般不是瓶颈（Dv5 系列 NIC 上限普遍有数 Gbps），但单进程处理几千个并发连接时，CPU/事件循环开销没有被充分验证过。10 个以内同 Tier 订阅（如 10×Tier1/Tier2）`D4s_v5` 通常够用；订阅数更多或 Tier 更高（如 10×Tier3 即 3000 并发）建议先用 `duration=120` 短测，如果出现大量非 429 的网络/超时错误，换成 `Standard_D8s_v5`（8 vCPU）再正式跑。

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

- **查询 Tier**：在 VM 上执行 `az login --use-device-code`；如果被条件访问策略阻止（企业租户常见，见 6.1 节），改用托管标识登录。
- **取回结果**：`scp -i <key> -r azureuser@<IP>:~/foundry-quota-booster/results ./results_vm`。从本地换到 VM 时，把本地的 `results/` 目录也上传到 VM 的 `foundry-quota-booster` 目录下，统计会接着记录。
- **节省费用**：每次运行结束后在门户中**停止（解除分配）** VM，停止后不收取计算费用。

### 6.1 用托管标识查询 Tier（`az login --use-device-code` 被阻止时）

企业租户通常会在 Entra ID 的条件访问策略里**屏蔽设备代码流**（微软官方安全建议，防止设备代码钓鱼），导致 `az login --use-device-code` 无法完成。不建议为此专门关闭租户级安全策略，改用 VM 的**系统分配托管标识**更简单安全：它是绑定在这台 VM 上的独立身份，通过 Azure 实例元数据服务（IMDS）本机获取令牌，不走交互式登录流程，因此不受"设备代码流"条件访问策略影响。

> 注意：托管标识是 VM 专属的一个新身份，和你用来登录门户的管理员账号（即使该账号是订阅所有者）是两个完全独立的主体，默认没有任何权限，必须单独为它分配角色。

**一次性配置步骤**（在本机或任意已 `az login` 的终端执行，VM 侧不需要操作）：

```bash
# 1. 找到 VM 所在的资源组和名称（如果已知可跳过）
az vm list -d --query "[?publicIps=='<VM公网IP>'].{resourceGroup:resourceGroup, name:name}" -o table --subscription <该VM所在订阅ID>

# 2. 为 VM 开启系统分配的托管标识，记下返回的 principalId
az vm identity assign -g <resourceGroup> -n <vmName> --subscription <该VM所在订阅ID>

# 3. 给这个 principalId 在每个要提额的订阅上都分配"读者"角色
#    （多个订阅需要循环执行；只需要读权限来查询 quotaTiers，不需要更高权限）
az role assignment create \
  --assignee-object-id <principalId> \
  --assignee-principal-type ServicePrincipal \
  --role Reader \
  --scope /subscriptions/<订阅ID> \
  --subscription <订阅ID>
```

**之后每次在 VM 上查询 Tier 前**，只需要：

```bash
az login --identity          # 几秒内完成，无需任何浏览器交互
./.venv/bin/python tools/check_tiers.py
```

托管标识没有有效期限制，VM 重启后依然可用；只有当你新增订阅或更换 VM 时，才需要重新执行第 3 步给新订阅授权。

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
| `tier_log.csv` | 每次运行或跳过一行：动作（`run` / `skipped_eligible` / `skipped_target` / `skipped_tier_change`）、当时的 Tier 及其生效时间、UTC 开始时间，以及升级资格（下一级、状态、最早生效时间）。只有 `run` 计入运行次数和费用 |

`results/` 根目录下：

- `fleet_index.csv`：每个订阅一行，包含最近一次运行结果和当前 Tier。
- `tier_transitions.csv`：每次升级自动追加一行，记录该 Tier 的起止时间、天数、运行次数、累计 Token 和费用。起点是该 Tier 的实际生效时间，终点是下一级的实际生效时间；开始提额时所在的那一级（通常是 Tier 1），起点改为第一次运行的时间。整级都没有运行时，运行次数和费用为 0，天数照常计算。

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
| `error:ClientConnectorDNSError` | 本机 DNS 解析偶发失败，常见诱因是同时开着代理客户端（如 V2Ray）干扰了系统 DNS；关闭代理后重试，占比不高（个位数百分比）时不影响统计准确性 |
| "在线查价失败，使用本地回退单价" | Azure Retail Prices API 对部分模型（如 `gpt-5-nano`）偶发返回空结果，属于上游服务不稳定，脚本已重试 3 次；重试仍失败会自动使用内置 `PRICE_TABLE` 单价，不影响费用统计准确性 |
