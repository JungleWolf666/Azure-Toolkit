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
- **When running several script processes at the same time**, give each process its own `--results-dir`, e.g. `python3 quota_booster.py --accounts-file accounts_01.csv --results-dir results/group01`. Processes writing to the same `results/` overwrite each other's summary files.

| Column | Description |
|---|---|
| `subscription` | Azure subscription ID (used to query the tier) |
| `name` | Optional alias, used in the result folder name |
| `base_url` | `https://<resource-name>.openai.azure.com/openai/v1` |
| `api_key` | API key of the resource |
| `model` | Model **deployment name** |
| `concurrency` | Concurrent workers, see the table in section 5; default 35 |
| `duration` | Run time in seconds; default 3600 |
| `max_tokens` | Output limit per request; default 100 (recommended) |
| `prompt_repeat` | Repeat `prompt.txt` N times as input; default 10 (recommended, about 8K input) |

```csv
subscription,name,base_url,api_key,model,concurrency,duration,max_tokens,prompt_repeat
00000000-0000-0000-0000-000000000000,team-a,https://my-res.openai.azure.com/openai/v1,<api-key>,gpt-5-nano,35,3600,100,10
```

> `accounts.csv` contains plaintext keys. Do not share it; consider `chmod 600 accounts.csv`. Delete the test resource or rotate the keys when finished.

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
| `--no-tier-check` | Do not query the tier |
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

**After each upgrade**:

1. When the output shows "upgrade eligibility: next tier X, status eligible (Available)", the subscription already has the upgrade and will be upgraded automatically after the displayed earliest effective time (the actual time is decided by Azure and may be later). The link in Azure's eligibility email only lets you stay on the current tier; do not click it if you want the upgrade.
2. When the script detects a tier change it skips that run and records the days and cost of the previous tier.
3. Raise the deployment TPM to the new tier's limit in the Foundry portal.
4. Update `concurrency` according to the table.
5. Temporarily set `duration` to 120 for a short run and confirm a few 429s appear; then set it back to 3600 and run daily at a fixed time.

## 6. Running on an Azure VM (Tier 4 and above)

Create an Ubuntu 24.04 VM **in the same region as the Foundry resource**. **`Standard_D4s_v5`** (4 vCPU / 16 GB) covers Tier 1–6: the script is a single process that depends mainly on single-core speed and network, so more vCPUs help little. Use SSH public-key authentication and allow port 22 only from your own IP.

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

- **Tier query**: run `az login --use-device-code` on the VM. If Conditional Access blocks it, enable the VM's system-assigned managed identity, grant it Reader on the subscription, and use `az login --identity`.
- **Fetch results**: `scp -i <key> -r azureuser@<IP>:~/foundry-quota-booster/results ./results_vm`. When moving from local to a VM, upload your local `results/` folder into the VM's `foundry-quota-booster` folder as well so the statistics continue.
- **Save cost**: **stop (deallocate)** the VM in the portal after each run; a deallocated VM incurs no compute charges.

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
| `tier_log.csv` | Per run: tier, UTC start time, and the upgrade eligibility found before the run (next tier, status, earliest effective time) |

In the `results/` root:

- `fleet_index.csv`: one row per subscription with the latest run and current tier.
- `tier_transitions.csv`: one row appended per upgrade, with the tier's start/end time, days, number of runs, total tokens and cost.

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
