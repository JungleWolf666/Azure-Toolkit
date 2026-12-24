# Foundry Quota Booster

**Automatic quota tier upgrades for Azure Foundry**

[中文](README.md) | English · [Releases](https://github.com/JungleWolf666/Azure-Toolkit/releases?q=foundry-quota-booster&expanded=true) · [Changelog](CHANGELOG.md)

Foundry Quota Booster sends sustained concurrent requests to a model deployment so that token throughput stays close to the limit of the subscription's current quota tier. This builds up the usage that Azure's automatic tier upgrade evaluates. Every run records token usage, status codes, estimated cost and the current tier, and the tool automatically reports how many days and how much spend each tier took.

> Azure decides tier upgrades based on consumption trends over a longer period, agreement type and payment history. **A single run does not guarantee an immediate upgrade**; expect to keep usage high for several consecutive days.

## 1. Files

| File | Description |
|---|---|
| `quota_booster.py` | Main script |
| `accounts.example.csv` | Configuration template; copy it to `accounts.csv` and fill it in |
| `prompt.txt` | Prompt used for the requests |
| `requirements.txt` | Python dependencies |
| `CHANGELOG.md` | Version history |
| `setup_vm.sh` | Optional; only for running on an Azure Ubuntu VM (see section 6), not needed for local runs |
| `tools/check_tiers.py` | Optional; read-only check of the current tier of every subscription in `accounts.csv` (or another CSV). Sends no inference requests and costs nothing; see section 3.1 |

## 2. Prerequisites

1. **Python 3.9+**.
2. **A dedicated Foundry resource**: do not use a production resource. Delete it once the target tier is reached.
3. **A model deployment**: `gpt-5-nano` (GlobalStandard) is recommended. Set the deployment TPM to the current tier's limit (see section 5).
4. **Azure CLI (optional, used to query the tier)**: run `az login` first; the account needs read access to the subscription. Without it the tool still runs and shows the tier as "unknown".

Install:

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
cp accounts.example.csv accounts.csv
```

## 3. Configuring accounts.csv

One row per subscription / Foundry resource. All rows run at the same time, independently.

- **One tenant per `accounts.csv`**: put only subscriptions from the same tenant in one file, and sign in to that tenant first with `az login --tenant <tenant-id>`. Prepare a separate CSV for each tenant and run them separately.
- **One row per subscription**: deployments in the same subscription and region share the TPM quota, and tier records are kept per subscription. The script warns about duplicate subscriptions and skips rows whose subscription and `name` are both duplicated.
- **Resources add up**: all rows run in one process, so upload bandwidth and CPU are the sum of all rows (see section 5). For example, three Tier 3 subscriptions at once need roughly the bandwidth of one Tier 5. With many subscriptions, run on an Azure VM or split them into several CSV files on different machines.
- **When running several script processes at the same time**, give each process its own `--results-dir`, e.g. `python3 quota_booster.py --accounts-file accounts_01.csv --results-dir results/group01`. Processes writing to the same `results/` overwrite each other's summary files (`fleet_index.csv` and so on). **If you run one CSV at a time (never two processes at once)**, sharing the default `results/` is safe and `--results-dir` is not needed: each account already has its own subfolder named after its name and subscription ID prefix.

| Column | Description |
|---|---|
| `name` | Subscription alias, used in the result folder name; recommended |
| `subscription` | Azure subscription ID (used to query the tier) |
| `current_tier` | Current tier of the subscription, **written back by the script; no need to fill in**, e.g. `Tier 2` |
| `next_tier` | Next tier; `None` means no next-tier information |
| `upgrade_status` | Upgrade eligibility, **written back by the script**: `Available` = eligible for the upgrade; `None` = no next-tier eligibility; `Unknown` = next tier known but status unknown. Subscriptions marked `Available` are skipped (see below) |
| `upgrade_date_utc` | Earliest effective time of the next tier, **written back by the script**, in UTC with a trailing Z (e.g. `2026-12-07T09:16:59Z`); `None` when there is no next tier |
| `base_url` | `https://<resource-name>.openai.azure.com/openai/v1` |
| `api_key` | API key of the resource |
| `model` | Model **deployment name** |
| `concurrency` | Concurrent workers, see the table in section 5; default 35 |
| `duration` | Run time in seconds; default 3600 |
| `max_tokens` | Output limit per request; default 100 (recommended) |
| `prompt_repeat` | Repeat `prompt.txt` N times as input; default 10 (recommended, about 8K input) |
| `target_tier` | Optional target tier, e.g. `Tier 4`; default `Tier 6`. Once reached, the subscription is skipped and incurs no further cost |

> Columns are read by **name**, so their order does not matter. The four columns `current_tier`, `next_tier`, `upgrade_status` and `upgrade_date_utc` are kept right after `name` and `subscription`: if an older file lacks them, the first run adds them there. **For a new subscription you can leave these columns empty or write `Unchecked`**; empty cells are filled with `Unchecked` ("not queried yet"), replaced by real values once queried, and left unchanged if a query fails. They only hold the **latest snapshot**; the per-run history stays in `tier_log.csv` in the results folder (also used for the per-tier days and cost report, so do not delete it). Per-row `concurrency` and `duration` in the CSV take precedence over the command-line options, which only apply when the CSV cell is empty.

```csv
name,subscription,current_tier,next_tier,upgrade_status,upgrade_date_utc,base_url,api_key,model,concurrency,duration,max_tokens,prompt_repeat
team-a,00000000-0000-0000-0000-000000000000,Unchecked,Unchecked,Unchecked,Unchecked,https://my-res.openai.azure.com/openai/v1,<api-key>,gpt-5-nano,35,3600,100,10
```

> `accounts.csv` contains plaintext keys. Do not share it; consider `chmod 600 accounts.csv`. Delete the test resource or rotate the keys when finished.

**Subscriptions that are already eligible are skipped automatically**: before each run the script queries the tier of all subscriptions in parallel, writes the result back to the four columns above, and **skips subscriptions whose status is `Available`** (no requests, no cost). Azure upgrades them automatically after the earliest effective time, so further boosting is not needed (observed: pausing after eligibility still upgraded on time). Eligibility for the next tier can appear right after an upgrade, so the subscription keeps being skipped; the script still records the tier change (`tier_transitions.csv`) and reminds you to raise the deployment TPM. If a subscription has not been upgraded after its earliest effective time, add `--include-eligible` to keep boosting it; a subscription still not upgraded 48 hours after its earliest effective time is resumed automatically (checked only when you run the script; nothing runs in the background). Subscriptions that have reached their `target_tier` are skipped too (`--include-eligible` does not override this; raise `target_tier` to continue). Both kinds of skip add a row to `tier_log.csv` (`skipped_eligible` / `skipped_target`). Run the script at least once after each upgrade (a skipped run is enough) so the upgrade is recorded in `tier_transitions.csv`. If several tiers were skipped between two runs, the intermediate tiers have no run record, so the script warns you and merges the statistics into one row (the days include the intermediate tiers):

```bash
python quota_booster.py --accounts-file accounts_tier3.csv --include-eligible
```

> Only these four columns are rewritten; everything else and the file permissions are preserved. A failed write (e.g. the file is locked) only prints a warning. Subscriptions whose query fails (e.g. `az` not signed in) are not skipped and their existing values are kept.

### 3.1 Splitting accounts.csv by tier (many subscriptions on different tiers)

With many subscriptions on different tiers, avoid putting them all into one `accounts.csv`: recommended concurrency differs a lot per tier (section 5) and mixing them makes them compete for bandwidth (section 5.2). Recommended:

1. **Split into one CSV per tier** with descriptive names, e.g. `accounts_tier1.csv`, `accounts_tier2.csv`, `accounts_tier3.csv`.
2. **Pick the file with `--accounts-file`** and run one tier at a time:
   ```bash
   python quota_booster.py --accounts-file accounts_tier1.csv
   ```
3. **On a VM, name the tmux session after the CSV** so you can tell them apart and reattach:
   ```bash
   tmux new -s tier1
   python quota_booster.py --accounts-file accounts_tier1.csv
   # Ctrl+B then D to detach; reattach with tmux attach -t tier1
   ```
4. **Check the grouping with `tools/check_tiers.py` first**, especially for subscriptions that just became eligible but have not changed tier yet; they are easily put into the next tier's file by mistake (concurrency must follow the **current** tier, not the target tier):
   ```bash
   ./.venv/bin/python tools/check_tiers.py accounts_tier1.csv
   ```
5. **Grant the managed identity access as you add subscriptions**: when the VM queries tiers with a managed identity (section 6.1), new subscriptions have no access until you add a role assignment; all CSV files share the same VM identity.

## 4. Running

```bash
python3 quota_booster.py
```

Progress (RPM, TPM, tokens, cache hits, cost, status codes) is printed every 10 seconds. At the end a summary is printed and written to `results/`. Before the run the current tier is shown together with the next tier's upgrade eligibility and earliest effective time (in both UTC and local time), and recorded in `tier_log.csv`. Press `Ctrl+C` to stop early; statistics collected so far are saved.

**Long runs**: a run lasts about an hour, so keep the machine awake and the session open.

- macOS: `nohup caffeinate -is python3 quota_booster.py > run.log 2>&1 &`, then `tail -f run.log`.
- Linux: run inside a `tmux` session.
- Windows: set sleep to "Never" in the power settings.

Common options:

| Option | Description |
|---|---|
| `--accounts-file` | Configuration file, default `./accounts.csv` |
| `--cache-bust` | Disable prompt caching (caching is on by default and costs about 1/5) |
| `--force` | Run with the current settings even right after a tier change (by default the run is skipped with a reminder to raise TPM) |
| `--no-tier-check` | Do not query the tier (also disables skipping eligible subscriptions) |
| `--include-eligible` | Keep boosting subscriptions that are already eligible (`Available`), which are skipped by default |
| `--no-price-lookup` | Use built-in prices only |

## 5. Recommended settings per tier (gpt-5-nano, GlobalStandard)

Use `prompt_repeat=10`, `max_tokens=100` and `duration=3600` for every tier; only the deployment TPM and `concurrency` change.

| Current tier | Deployment TPM | Starting `concurrency` | Where to run | Approx. cost per hour |
|---|---:|---:|---|---:|
| Tier 1 | 5M | 35 | Local computer | $3 |
| Tier 2 | 16M | 110 | Local computer | $10 |
| Tier 3 | 46M | 300 | Local computer or Azure VM | $29 |
| Tier 4 | 90M | 600 | Azure VM | $55 |
| Tier 5 | 150M | 1000 | Azure VM | $92 |
| Tier 6 | 225M | 1500 | Azure VM | $138 |

- TPM limits come from the [official quota documentation](https://learn.microsoft.com/azure/ai-foundry/openai/quotas-limits); always check the latest page.
- A small share of 429 responses (5–10%) means the quota is fully used, which is expected; rejected requests are not billed. If there is no 429, raise the concurrency.
- Costs are estimates with caching on; the Azure bill is authoritative.
- When running locally, the main limit is **upload bandwidth**: about 27 Mbps for Tier 3, 55 Mbps for Tier 4, 90 Mbps for Tier 5 and 135 Mbps for Tier 6, plus 20–30% headroom. Do not route traffic through a proxy.

### 5.1 Boosting several subscriptions at once (example: 10 subscriptions)

The table above is for **one subscription**. When `accounts.csv` holds several subscriptions running in one process, total concurrency and bandwidth are the **sum over all subscriptions** (see "Resources add up" in section 3). Example for 10 subscriptions on the same tier:

| 10 subscriptions on | Total concurrency | Total target TPM | Estimated bandwidth (incl. 20–30% headroom) | Where to run |
|---|---:|---:|---:|---|
| 10 × Tier 1 | 350 | 50M | ~36–39 Mbps | Local computer (ordinary broadband; tested) |
| 10 × Tier 2 | 1100 | 160M | ~115–125 Mbps | Local gigabit / leased line, or Azure VM |
| 10 × Tier 3 | 3000 | 460M | ~330–360 Mbps | Azure VM recommended |
| 10 × Tier 4 | 6000 | 900M | ~650–700 Mbps | Azure VM |
| 10 × Tier 5 | 10000 | 1500M | ~1.1–1.2 Gbps | Split across several Azure VMs |
| 10 × Tier 6 | 15000 | 2250M | ~1.6–1.8 Gbps | Split across several Azure VMs |

How to scale: total concurrency = per-subscription concurrency × number of subscriptions; total target TPM = per-subscription TPM × number of subscriptions; bandwidth ≈ 0.6 Mbps per 1M target TPM (same ratio as the single-subscription figures above). For other counts, scale proportionally; for example 17 Tier 1 subscriptions ≈ 595 concurrency, 85M target TPM, ~61–66 Mbps.

### 5.2 Quick check: local computer or Azure VM

1. **Measure your real upload bandwidth**: `networkQuality` on macOS, or `speedtest-cli` elsewhere. Do not measure with a proxy (e.g. V2Ray) on; it lowers the result and can also break the script's DNS resolution.
2. **Estimate the total bandwidth for this run** from the table or formula in 5.1.
3. **Compare**: if the requirement exceeds **70%** of your measured upload bandwidth, or the mix includes many Tier 3+ subscriptions, use an Azure VM. Overloading a local connection shows up as network errors such as `ConnectionTimeoutError`, `client_request_body_timeout` or `ClientOSError` instead of normal 429 throttling, so you pay without getting the usage.
4. **Check the file-descriptor limit** (`ulimit -n`): with more than a few hundred total concurrency, the default (usually 256 on macOS, 1024 on Linux) may be too low. Raise it locally if needed; `setup_vm.sh` sets 65535 on the VM.
5. **Prefer the local computer for low concurrency** (Tier 1/2, few subscriptions) to save the VM time and cost; prefer an Azure VM for Tier 3+ or many subscriptions, which has more bandwidth and file descriptors.

**After each upgrade**:

1. When the output shows "upgrade eligibility: next tier X, status eligible (Available)", the subscription already has the upgrade and will be upgraded automatically after the displayed earliest effective time (the actual time is decided by Azure and may be later). The link in Azure's eligibility email only lets you stay on the current tier; do not click it if you want the upgrade.
2. When the script detects a tier change it skips that run and records the days and cost of the previous tier.
3. Raise the deployment TPM to the new tier's limit in the Foundry portal.
4. Update `concurrency` according to the table.
5. Temporarily set `duration` to 120 for a short run and confirm a few 429s appear; then set it back to 3600 and run daily at a fixed time.

## 6. Running on an Azure VM (Tier 4 and above)

Create an Ubuntu 24.04 VM **in the same region as the Foundry resource**. **`Standard_D4s_v5`** (4 vCPU / 16 GB) covers a single subscription on Tier 1–6 and small batches of several subscriptions: the script is a single process that depends mainly on single-core speed and network, so more vCPUs usually help little. Use SSH public-key authentication and allow port 22 only from your own IP.

> **VM size for larger batches**: per section 5.1 bandwidth is rarely the limit (Dv5 NICs offer several Gbps), but a single process handling thousands of concurrent connections has not been fully validated for CPU / event-loop overhead. Up to about 10 subscriptions on the same tier (e.g. 10 × Tier 1/2) usually fit `D4s_v5`; for more subscriptions or higher tiers (e.g. 10 × Tier 3, 3000 concurrency), do a short run with `duration=120` first, and if you see many non-429 network or timeout errors, switch to `Standard_D8s_v5` (8 vCPU).

Create the VM yourself in the Azure portal or with the Azure CLI; `setup_vm.sh` only prepares an existing VM (Python environment, dependencies, tmux, Azure CLI, and a higher file-descriptor limit).

```bash
# Local: upload
scp -i <key> -r foundry-quota-booster azureuser@<IP>:~/

# VM: first-time setup
ssh -i <key> azureuser@<IP>
cd ~/foundry-quota-booster && bash setup_vm.sh --with-az
nano accounts.csv
exit                                   # log in again so the settings take effect

# VM: each run
ssh -i <key> azureuser@<IP>
tmux new -s qb                         # after a disconnect: tmux attach -t qb
cd ~/foundry-quota-booster && source .venv/bin/activate
python quota_booster.py                # Ctrl+B then D to detach; the run continues
```

- **Tier query**: run `az login --use-device-code` on the VM. If Conditional Access blocks it (common in enterprise tenants, see section 6.1), sign in with the managed identity instead.
- **Fetch results**: `scp -i <key> -r azureuser@<IP>:~/foundry-quota-booster/results ./results_vm`. When moving from local to a VM, upload your local `results/` folder into the VM's `foundry-quota-booster` folder as well so the statistics continue.
- **Save cost**: **stop (deallocate)** the VM in the portal after each run; a deallocated VM incurs no compute charges.

### 6.1 Querying the tier with a managed identity (when `az login --use-device-code` is blocked)

Enterprise tenants often **block the device code flow** with an Entra ID Conditional Access policy (a Microsoft security recommendation against device-code phishing), so `az login --use-device-code` cannot complete. Instead of relaxing the tenant policy, use the VM's **system-assigned managed identity**: an identity bound to the VM that gets tokens locally from the Azure Instance Metadata Service (IMDS) without an interactive sign-in, so the device-code policy does not apply.

> Note: the managed identity is a new, separate principal. It is unrelated to the admin account you use in the portal (even a subscription owner) and has no permissions until you grant it a role.

**One-time setup** (run on your local machine or any terminal signed in with `az login`; nothing to do on the VM):

```bash
# 1. Find the VM's resource group and name (skip if known)
az vm list -d --query "[?publicIps=='<VM public IP>'].{resourceGroup:resourceGroup, name:name}" -o table --subscription <VM subscription ID>

# 2. Enable the system-assigned managed identity and note the returned principalId
az vm identity assign -g <resourceGroup> -n <vmName> --subscription <VM subscription ID>

# 3. Grant that principalId the Reader role on every subscription you boost
#    (loop for several subscriptions; reading quotaTiers needs only Reader)
az role assignment create \
  --assignee-object-id <principalId> \
  --assignee-principal-type ServicePrincipal \
  --role Reader \
  --scope /subscriptions/<subscription ID> \
  --subscription <subscription ID>
```

**Each time before querying tiers on the VM**:

```bash
az login --identity          # completes in seconds, no browser needed
./.venv/bin/python tools/check_tiers.py
```

The managed identity does not expire and survives VM restarts; repeat step 3 only when you add subscriptions or replace the VM.

## 7. Model choice

Use **`gpt-5-nano` (GlobalStandard)**: it has the highest TPM limits and the lowest prices in its class (per million tokens: input $0.05, cached input $0.005, output $0.40).

When `gpt-5-nano` is retired, choose a replacement by these criteria:

1. **GA status**; avoid legacy models and models with an announced retirement date (see the [model retirements page](https://learn.microsoft.com/azure/ai-foundry/openai/concepts/model-retirements)).
2. **High TPM limits per tier** (see the [quota documentation](https://learn.microsoft.com/azure/ai-foundry/openai/quotas-limits)), so more usage is produced in the same time.
3. **Low input and cached-input prices**: requests are mostly input, so the output price matters less.
4. **GlobalStandard deployment available** in the Foundry resource's region.

This is usually the newest `nano` model at the time. Once chosen:

1. Deploy the new model in Foundry and set `model` in `accounts.csv` to the new deployment name.
2. Add its prices to `PRICE_TABLE` in `quota_booster.py`; otherwise the cost shows as "unknown".
3. Re-estimate concurrency from the new model's TPM limit (about target TPM ÷ 150,000) and calibrate with a short run (`duration=120`).

> If you do not switch in time, a GlobalStandard deployment is automatically upgraded to Microsoft's designated replacement model at retirement. The deployment name stays the same, but prices and TPM limits may differ, so steps 2 and 3 above still apply.

## 8. Output

Each subscription gets a folder `results/<alias>_<first 8 chars of subscription ID>/`:

| File | Content |
|---|---|
| `run_<timestamp>.txt` | Summary of a single run |
| `history.csv` | One row per run |
| `cumulative_summary.txt` | Cumulative requests, tokens and cost |
| `tier_log.csv` | One row per run or skip: action (`run` / `skipped_eligible` / `skipped_target` / `skipped_tier_change`), the tier and its effective time, UTC start time, and upgrade eligibility (next tier, status, earliest effective time). Only `run` rows count toward runs and cost |

In the `results/` root:

- `fleet_index.csv`: one row per subscription with the latest run and current tier.
- `tier_transitions.csv`: one row appended per upgrade, with the tier's start/end time, days, number of runs, total tokens and cost. The period starts at the tier's actual effective time and ends at the next tier's effective time; for the tier where boosting began (usually Tier 1) it starts at the first run. A tier with no runs shows 0 runs and cost, with days still calculated.

**Time convention**: all times in the CSV files are UTC (with a trailing Z), matching Azure, so results from different machines and time zones can be compared; the screen output and run summaries show local time as well. The `run_<timestamp>.txt` file name is the machine's local time at the end of the run.

## 9. Troubleshooting

| Symptom | Action |
|---|---|
| Account list file not found | Copy the template to `accounts.csv` (section 2) |
| Many 401 | Wrong or rotated API key |
| Many 404 / DeploymentNotFound | The `model` column must be the **deployment name** |
| 429 | Quota fully used, expected; lower the concurrency a little if the share is very high |
| A few 500 / timeouts | Occasional service-side issues, can be ignored; lower the concurrency if they increase |
| TPM below the limit and no 429 | Raise the concurrency; when running locally check upload bandwidth or use an Azure VM |
| Tier shown as "unknown" | Azure CLI not signed in, signed in to a different tenant than the subscription's, or no read access to the subscription; the run is not affected |
| Tier unchanged after a run | Expected; keep running for several days |
| `error:ClientConnectorDNSError` | Occasional local DNS failures, often caused by a proxy client (e.g. V2Ray) interfering with system DNS; turn the proxy off and retry. A small share (single-digit percent) does not affect the statistics |
| "Online price lookup failed, using built-in prices" | The Azure Retail Prices API occasionally returns empty results for some models (e.g. `gpt-5-nano`). The script retries 3 times and then uses the built-in `PRICE_TABLE`, so cost estimates stay accurate |
