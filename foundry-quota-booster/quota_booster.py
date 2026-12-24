#!/usr/bin/env python3
"""
Foundry Quota Booster：Azure Foundry 配额 Tier 自动提升工具

对 accounts.csv 中的每个模型部署持续发起并发请求，把 Token 吞吐维持在当前配额 Tier
上限附近，并记录 Token、状态码、预估费用、当前 Tier 及每级 Tier 的升级成本。

用法：python3 quota_booster.py [--help]
配置、各 Tier 推荐参数、模型选择和输出说明见同目录 README.md / README_EN.md。
"""

import argparse
import asyncio
import csv
import json
import os
import random
import signal
import ssl
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

try:
    import aiohttp
    import certifi
except ImportError:
    print("缺少依赖，请先运行: pip install -r requirements.txt", file=sys.stderr)
    sys.exit(1)

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

# 每百万 token 的美元单价（Standard/GlobalStandard 口径），作为联网查价失败时的回退值。
# 已用 Azure 官方定价页 + Retail Prices API 交叉核实（2026-11，US 地区标价）。
# 不同客户的合同折扣/地区/Data Zone 部署可能不同，请按实际账单核实。
PRICE_TABLE = {
    "gpt-5.4-mini": {"input": 0.75, "output": 4.50},
    # gpt-5-nano：实测 Azure Retail Prices API 对 "Foundry Models" + "nano" 的组合查询偶发返回空结果集
    # （同一请求反复测试时好时坏，判断是服务端分片/索引不一致，非本脚本的匹配逻辑问题），已加重试但不保证必中，
    # 这里的回退单价已核对线上目录数据，可放心使用。
    "gpt-5-nano": {"input": 0.05, "cached_input": 0.005, "output": 0.40},
    "gpt-4.1-nano": {"input": 0.10, "cached_input": 0.025, "output": 0.40},
    "gpt-5.4-nano": {"input": 0.20, "output": 1.25},
}
# 未列出缓存单价的模型按输入单价的 10% 估算缓存命中部分（与官方多数模型一致，请按账单核实）
CACHED_INPUT_FALLBACK_RATIO = 0.1

RETAIL_PRICES_API = "https://prices.azure.com/api/retail/prices"
_price_lookup_cache = {}
_price_lookup_locks = {}


def _retail_price_keyword(model):
    # 尝试将 "gpt-5.4-mini" 这类模型名转换为 Retail Prices API 的 meterName 关键词 "5.4 mini"
    name = model.lower()
    if name.startswith("gpt-"):
        name = name[len("gpt-"):]
    return name.replace("-", " ").strip()


# meterName 里各家族/批次的缩写并不统一（如 gpt-5-nano 用 "Inpt"/"outpt"/"Glbl"，
# 旧模型用 "Inp"/"Opt"/"Gl"），这里按单词匹配而不是固定拼死某一种缩写，避免再次对不上。
_EXCLUDE_METER_WORDS = {"batch", "dzone", "dz", "ft", "flex", "training", "hosting", "reserved", "ptu"}
_CACHED_WORDS = {"cchd", "cached", "cd"}
_INPUT_WORDS = {"inp", "inpt", "input"}
_OUTPUT_WORDS = {"opt", "outp", "outpt", "output"}
_GLOBAL_WORDS = {"gl", "glbl", "global"}


def _classify_meter(meter_name, model_keyword):
    # 返回 "input" / "cached_input" / "output"，匹配不上（错误模型、批量、DataZone、微调等变体）则返回 None
    words = set(meter_name.lower().replace("-", " ").split())
    model_words = set(model_keyword.lower().replace("-", " ").split())
    if not model_words.issubset(words) or words & _EXCLUDE_METER_WORDS or not words & _GLOBAL_WORDS:
        return None
    is_cached = bool(words & _CACHED_WORDS)
    if words & _INPUT_WORDS:
        return "cached_input" if is_cached else "input"
    if words & _OUTPUT_WORDS:
        return "output"
    return None


def _price_per_million(price, unit_of_measure):
    unit = (unit_of_measure or "").strip().lower()
    if unit.startswith("1k"):
        return float(price) * 1000
    return float(price)


async def fetch_retail_price(session, model):
    # 多个订阅同时启动时，同一模型只查一次，避免并发重复请求 Retail Prices API
    lock = _price_lookup_locks.setdefault(model, asyncio.Lock())
    async with lock:
        if model not in _price_lookup_cache:
            _price_lookup_cache[model] = await _fetch_retail_price_uncached(session, model)
    return _price_lookup_cache[model]


async def _fetch_retail_price_uncached(session, model):
    # 返回 {"input":..,"output":..,"cached_input":..(可选)} 或 None（查询失败/未找到匹配项时）
    keyword = _retail_price_keyword(model)
    # Azure Retail Prices API 的 contains 区分大小写；不同模型目录采用不同大小写，依次尝试。
    keywords = list(dict.fromkeys((keyword.title(), keyword)))
    result = None
    for search_keyword in keywords:
        filter_expr = f"serviceName eq 'Foundry Models' and contains(meterName, '{search_keyword}')"
        url = f"{RETAIL_PRICES_API}?api-version=2023-01-01-preview&$filter={filter_expr}"

        for attempt in range(3):
            try:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                    data = await resp.json(content_type=None) if resp.status == 200 else None
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                data = None

            if data:
                input_price = cached_input_price = output_price = None
                for item in data.get("Items", []):
                    price = item.get("retailPrice")
                    if price is None:
                        continue
                    kind = _classify_meter(item.get("meterName", ""), keyword)
                    price = _price_per_million(price, item.get("unitOfMeasure"))
                    if kind == "input" and input_price is None:
                        input_price = price
                    elif kind == "cached_input" and cached_input_price is None:
                        cached_input_price = price
                    elif kind == "output" and output_price is None:
                        output_price = price

                if input_price is not None and output_price is not None:
                    result = {"input": input_price, "output": output_price}
                    if cached_input_price is not None:
                        result["cached_input"] = cached_input_price
                    break

            if attempt < 2:
                await asyncio.sleep(1.5)

        if result is not None:
            break

    return result


def estimate_cost(model, prompt_tokens, completion_tokens, cached_tokens=0):
    rates = PRICE_TABLE.get(model)
    if not rates:
        return None
    cached_rate = rates.get("cached_input", rates["input"] * CACHED_INPUT_FALLBACK_RATIO)
    return (
        ((prompt_tokens - cached_tokens) / 1_000_000) * rates["input"]
        + (cached_tokens / 1_000_000) * cached_rate
        + (completion_tokens / 1_000_000) * rates["output"]
    )


def fetch_quota_tier(subscription_id):
    # 依赖本地已登录的 az CLI 会话（az login），调用控制面 API 查询订阅当前的配额 Tier；
    # label 不是真实订阅 ID、未装 az、未登录等情况一律返回 None，不中断运行流程。
    url = (
        f"https://management.azure.com/subscriptions/{subscription_id}"
        "/providers/Microsoft.CognitiveServices/quotaTiers?api-version=2025-10-01-preview"
    )
    try:
        proc = subprocess.run(
            ["az", "rest", "--method", "get", "--url", url, "--subscription", subscription_id],
            capture_output=True, text=True, timeout=30,
        )
        if proc.returncode != 0:
            return None
        items = json.loads(proc.stdout).get("value") or []
        if not items:
            return None
        props = items[0].get("properties", {})
        eligibility = props.get("tierUpgradeEligibilityInfo") or {}
        return {
            "tier": props.get("currentTierName"),
            "assignment_date": props.get("assignmentDate"),
            "upgrade_policy": props.get("tierUpgradePolicy"),
            "next_tier": eligibility.get("nextTierName"),
            "upgrade_status": eligibility.get("upgradeAvailabilityStatus"),
            "upgrade_date": eligibility.get("upgradeApplicableDate"),
        }
    except (subprocess.TimeoutExpired, FileNotFoundError, json.JSONDecodeError, OSError):
        return None


def parse_azure_time(text):
    # Azure 返回的时间一律是 UTC（带小数秒和 Z）
    if not text:
        return None
    try:
        return datetime.strptime(text.split(".")[0].rstrip("Z"), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def format_time(dt):
    # 文件里统一存 UTC（与 Azure 一致）；屏幕和汇总里同时给出本机本地时间方便对照
    local = dt.astimezone()
    return f"{dt.strftime('%Y-%m-%d %H:%M')} UTC（本地 {local.strftime('%Y-%m-%d %H:%M')} UTC{local.strftime('%z')}）"


def describe_upgrade(tier_info):
    next_tier = tier_info.get("next_tier")
    if not next_tier:
        return "升级资格: 未查询到下一级 Tier 信息"
    status = tier_info.get("upgrade_status") or "未知"
    text = f"升级资格: 下一级 {next_tier}，状态 {'已具备升级资格 (Available)' if status == 'Available' else status}"
    when = parse_azure_time(tier_info.get("upgrade_date"))
    if when:
        text += f"，最早生效时间 {format_time(when)}"
    return text


TIER_COLUMNS = ("current_tier", "next_tier", "upgrade_status", "upgrade_date_utc")
UNCHECKED = "Unchecked"  # 新增订阅或查询失败时的固定占位文字，便于一眼识别"尚未查到"


def has_upgrade_eligibility(tier_info):
    # 已拿到下一级 Tier 的升级资格；Azure 会在 upgrade_date 之后自动升级，无需继续提额
    return bool(tier_info and tier_info.get("next_tier") and tier_info.get("upgrade_status") == "Available")


ELIGIBLE_GRACE_HOURS = 48


def upgrade_overdue(tier_info, now=None):
    # 有资格但已超过最早生效时间 48 小时仍未升级：视为升级卡住，自动恢复提额
    when = parse_azure_time(tier_info.get("upgrade_date")) if tier_info else None
    if not when:
        return False
    return (now or datetime.now(timezone.utc)) > when + timedelta(hours=ELIGIBLE_GRACE_HOURS)


DEFAULT_TARGET_TIER = "Tier 6"


def tier_number(tier_name):
    # "Tier 4" -> 4；无法识别返回 None
    parts = (tier_name or "").split()
    if len(parts) == 2 and parts[0].lower() == "tier" and parts[1].isdigit():
        return int(parts[1])
    return None


def reached_target_tier(tier_info, target_tier):
    current, target = tier_number(tier_info.get("tier") if tier_info else None), tier_number(target_tier)
    return current is not None and target is not None and current >= target


def tier_columns_values(tier_info):
    # 写入 accounts CSV 的四列文本；查询失败返回 None，表示不覆盖 CSV 里原有的值
    if not tier_info:
        return None
    next_tier = tier_info.get("next_tier")
    upgrade_at = parse_azure_time(tier_info.get("upgrade_date"))
    return {
        "current_tier": tier_info.get("tier") or UNCHECKED,
        "next_tier": next_tier or "None",
        "upgrade_status": (tier_info.get("upgrade_status") or "Unknown") if next_tier else "None",
        # 与 README 约定一致：时间一律 UTC 带 Z；有下一级但拿不到时间写 Unknown
        "upgrade_date_utc": (upgrade_at.strftime("%Y-%m-%dT%H:%M:%SZ") if upgrade_at else "Unknown") if next_tier else "None",
    }


def write_tier_columns(path, row_values):
    # row_values: {数据行序号（从 0 起，不含表头）: tier_columns_values 的结果或 None}。
    # 四列固定放在 subscription 之后；空单元格补 UNCHECKED；其余内容、BOM、换行和文件权限原样保留
    with open(path, "rb") as f:
        raw = f.read()
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    line_end = "\r\n" if b"\r\n" in raw else "\n"
    with open(path, "r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        original_fields = list(reader.fieldnames or [])
        rows = list(reader)
    if not original_fields:
        return
    rest = [name for name in original_fields if name not in TIER_COLUMNS]
    # 固定把 name、subscription 排在最前，其后依次是三个 Tier 列，再接其余列
    lead = [name for name in ("name", "subscription") if name in rest]
    rest = [name for name in rest if name not in lead]
    fields = lead + list(TIER_COLUMNS) + rest
    changed = fields != original_fields
    for index, row in enumerate(rows):
        values = row_values.get(index) or {}
        for column in TIER_COLUMNS:
            current = (row.get(column) or "").strip()
            new_value = values.get(column) or current or UNCHECKED
            if row.get(column) != new_value:
                row[column] = new_value
                changed = True
    if not changed:
        return
    tmp_path = f"{path}.tmp"
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, os.stat(path).st_mode & 0o777)
    with os.fdopen(fd, "w", newline="", encoding="utf-8-sig" if has_bom else "utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore", lineterminator=line_end)
        writer.writeheader()
        writer.writerows(rows)
    os.replace(tmp_path, path)


NONCE_MARK = "@@QB_NONCE@@"
ERROR_SAMPLES_PER_TYPE = 3


@dataclass
class Stats:
    status_counts: dict = field(default_factory=dict)
    error_samples: dict = field(default_factory=dict)
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    requests_done: int = 0
    cancelled_inflight: int = 0

    def record_status(self, code):
        self.status_counts[code] = self.status_counts.get(code, 0) + 1

    def record_error_sample(self, key, message):
        samples = self.error_samples.setdefault(key, [])
        if len(samples) < ERROR_SAMPLES_PER_TYPE:
            samples.append(message[:300])

    def record_usage(self, usage):
        if not usage:
            return
        self.prompt_tokens += usage.get("prompt_tokens", 0)
        self.cached_tokens += (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0) or 0
        self.completion_tokens += usage.get("completion_tokens", 0)
        self.total_tokens += usage.get("total_tokens", 0)


def build_request_body(model, prompt, max_tokens, cache_bust):
    # 预先序列化一次；开启防缓存时每个请求只替换开头的随机串，避免每次重新 json.dumps 几十 KB 的 prompt
    content = f"[{NONCE_MARK}]\n{prompt}" if cache_bust else prompt
    body = json.dumps(
        {
            "model": model,
            "messages": [{"role": "user", "content": content}],
            # 新一代模型（如 gpt-5.x 系列）用 max_completion_tokens，不再接受 max_tokens
            "max_completion_tokens": max_tokens,
        },
        ensure_ascii=False,
    )
    if not cache_bust:
        encoded = body.encode("utf-8")
        return lambda: encoded
    head, tail = body.split(NONCE_MARK, 1)
    head_b, tail_b = head.encode("utf-8"), tail.encode("utf-8")
    return lambda: head_b + uuid.uuid4().hex.encode("ascii") + tail_b


async def worker(session, url, headers, make_body, stats, deadline, stop_event, start_delay):
    if start_delay > 0:
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=start_delay)
            return
        except asyncio.TimeoutError:
            pass
    backoff = 1.0
    while time.monotonic() < deadline and not stop_event.is_set():
        in_flight = True
        try:
            async with session.post(url, headers=headers, data=make_body()) as resp:
                stats.record_status(resp.status)
                try:
                    data = await resp.json(content_type=None)
                except (json.JSONDecodeError, aiohttp.ContentTypeError):
                    # 偶发的 500/网关错误可能返回空包体或非 JSON 内容，跳过解析不要让单个坏响应拖垮整个运行
                    data = None
                in_flight = False
                if resp.status == 200:
                    if data:
                        stats.record_usage(data.get("usage"))
                    backoff = 1.0
                elif resp.status == 429:
                    retry_after = resp.headers.get("Retry-After")
                    wait = float(retry_after) if retry_after else backoff
                    backoff = min(backoff * 2, 30)
                    await asyncio.sleep(wait + random.uniform(0, 0.5))
                else:
                    stats.record_error_sample(resp.status, json.dumps(data, ensure_ascii=False) if data else "")
                    await asyncio.sleep(min(backoff, 5))
                    backoff = min(backoff * 2, 30)
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            in_flight = False
            key = f"error:{type(exc).__name__}"
            stats.record_status(key)
            stats.record_error_sample(key, repr(exc))
            await asyncio.sleep(min(backoff, 5))
            backoff = min(backoff * 2, 30)
        except asyncio.CancelledError:
            # 已发出但被收尾取消的请求，Azure 侧通常仍会计费，单独计数不混进状态码
            if in_flight:
                stats.cancelled_inflight += 1
            raise
        stats.requests_done += 1


async def progress_reporter(stats, start_time, deadline, model, interval, label):
    prefix = f"[{label}]" if label else ""
    while time.monotonic() < deadline:
        await asyncio.sleep(interval)
        elapsed = time.monotonic() - start_time
        rpm = stats.requests_done / elapsed * 60 if elapsed > 0 else 0
        tpm = stats.total_tokens / elapsed * 60 if elapsed > 0 else 0
        cost = estimate_cost(model, stats.prompt_tokens, stats.completion_tokens, stats.cached_tokens)
        cost_str = f"${cost:.4f}" if cost is not None else "未知(缺单价)"
        print(
            f"{prefix}[{elapsed:6.0f}s] 请求:{stats.requests_done:6d} RPM≈{rpm:7.1f} TPM≈{tpm:9.0f} "
            f"token(输入/输出/合计)={stats.prompt_tokens}/{stats.completion_tokens}/{stats.total_tokens} "
            f"缓存={stats.cached_tokens} 费用≈{cost_str} 状态码={stats.status_counts}",
            flush=True,
        )


def write_summary(args, stats, elapsed, cost, out, tier_info=None, started_at=None):
    out.write(f"订阅/标识: {args.label}\n")
    out.write(f"模型: {args.model}\n")
    if started_at:
        out.write(f"开始时间: {format_time(started_at)}\n")
    out.write(f"耗时: {elapsed:.1f} 秒  并发数: {args.concurrency}\n")
    out.write(
        f"请求形态: prompt_repeat={getattr(args, 'prompt_repeat', 1)} max_tokens={args.max_tokens} "
        f"prompt缓存={'关（防缓存）' if getattr(args, 'cache_bust', False) else '开'}\n"
    )
    out.write(f"总请求数: {stats.requests_done}\n")
    out.write("状态码分布:\n")
    for code, count in sorted(stats.status_counts.items(), key=lambda x: -x[1]):
        out.write(f"  {code}: {count}\n")
    out.write(f"其中 429 限流次数: {stats.status_counts.get(429, 0)}\n")
    if stats.cancelled_inflight:
        out.write(f"收尾时取消的在途请求: {stats.cancelled_inflight}（未计入 token 统计）\n")
    out.write(f"输入 token 总数: {stats.prompt_tokens}（其中缓存命中 {stats.cached_tokens}）\n")
    out.write(f"输出 token 总数: {stats.completion_tokens}\n")
    out.write(f"合计 token 总数: {stats.total_tokens}\n")
    ok = stats.status_counts.get(200, 0)
    if ok:
        out.write(f"平均每个成功请求 token: {stats.total_tokens / ok:.0f}\n")
    if stats.error_samples:
        out.write("错误样例（每类最多 3 条）:\n")
        for key, samples in stats.error_samples.items():
            for sample in samples:
                out.write(f"  {key}: {sample}\n")
    out.write(f"预估费用: ${cost:.4f} USD\n" if cost is not None else "预估费用: 未知，请在 PRICE_TABLE 中补充该模型单价\n")
    if tier_info:
        assigned = parse_azure_time(tier_info["assignment_date"])
        out.write(
            f"运行前配额 Tier: {tier_info['tier']}"
            f"（生效时间 {format_time(assigned) if assigned else tier_info['assignment_date']}，"
            f"升级策略 {tier_info['upgrade_policy']}）\n"
        )
    else:
        out.write("运行前配额 Tier: 未知（查询失败，需本机已 az login 且 label 为真实订阅ID）\n")


def append_history_csv(history_path, run_id, args, stats, elapsed, cost):
    is_new = not os.path.exists(history_path)
    with open(history_path, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if is_new:
            writer.writerow([
                "run_id", "label", "model", "concurrency", "duration_s", "requests",
                "status_200", "status_429", "other_count",
                "prompt_tokens", "completion_tokens", "total_tokens", "estimated_cost_usd",
            ])
        other_count = sum(c for k, c in stats.status_counts.items() if k not in (200, 429))
        writer.writerow([
            run_id, args.label, args.model, args.concurrency, f"{elapsed:.1f}", stats.requests_done,
            stats.status_counts.get(200, 0), stats.status_counts.get(429, 0), other_count,
            stats.prompt_tokens, stats.completion_tokens, stats.total_tokens,
            f"{cost:.6f}" if cost is not None else "",
        ])


def write_cumulative_summary(history_path, summary_path):
    if not os.path.exists(history_path):
        return
    totals = {
        "runs": 0, "requests": 0, "status_200": 0, "status_429": 0, "other_count": 0,
        "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "estimated_cost_usd": 0.0,
    }
    with open(history_path, "r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            totals["runs"] += 1
            totals["requests"] += int(row["requests"])
            totals["status_200"] += int(row["status_200"])
            totals["status_429"] += int(row["status_429"])
            totals["other_count"] += int(row["other_count"])
            totals["prompt_tokens"] += int(row["prompt_tokens"])
            totals["completion_tokens"] += int(row["completion_tokens"])
            totals["total_tokens"] += int(row["total_tokens"])
            if row["estimated_cost_usd"]:
                totals["estimated_cost_usd"] += float(row["estimated_cost_usd"])
    with open(summary_path, "w", encoding="utf-8") as f:
        f.write("================ 历史累计（所有运行汇总）================\n")
        f.write(f"累计运行次数: {totals['runs']}\n")
        f.write(f"累计请求数: {totals['requests']}\n")
        f.write(f"累计 429 限流次数: {totals['status_429']}\n")
        f.write(f"累计其他失败次数: {totals['other_count']}\n")
        f.write(f"累计输入 token: {totals['prompt_tokens']}\n")
        f.write(f"累计输出 token: {totals['completion_tokens']}\n")
        f.write(f"累计合计 token: {totals['total_tokens']}\n")
        f.write(f"累计预估费用: ${totals['estimated_cost_usd']:.4f} USD\n")


FLEET_INDEX_FIELDS = [
    "subscription_id", "name", "model", "concurrency",
    "last_run_id", "last_run_duration_s", "requests",
    "status_200", "status_429", "other_count",
    "total_tokens", "estimated_cost_usd", "quota_tier", "tier_assignment_date",
    "results_dir",
]


def upsert_fleet_index(results_root, subscription_id, args, stats, elapsed, cost, tier_info, run_id):
    # 订阅数一多，100+ 个按订阅ID命名的文件夹不好一眼看全局；这里在 results 根目录维护一份
    # 单文件汇总表，每个订阅一行、按最新一次运行覆盖，方便跨订阅横向查看/筛选，不用逐个文件夹翻。
    os.makedirs(results_root, exist_ok=True)
    fleet_path = os.path.join(results_root, "fleet_index.csv")
    rows = {}
    if os.path.exists(fleet_path):
        with open(fleet_path, "r", newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                rows[row["subscription_id"]] = row
    other_count = sum(c for k, c in stats.status_counts.items() if k not in (200, 429))
    previous = rows.get(subscription_id, {})
    rows[subscription_id] = {
        "subscription_id": subscription_id,
        "name": args.label,
        "model": args.model,
        "concurrency": args.concurrency,
        "last_run_id": run_id,
        "last_run_duration_s": f"{elapsed:.1f}",
        "requests": stats.requests_done,
        "status_200": stats.status_counts.get(200, 0),
        "status_429": stats.status_counts.get(429, 0),
        "other_count": other_count,
        "total_tokens": stats.total_tokens,
        "estimated_cost_usd": f"{cost:.6f}" if cost is not None else "",
        # 本次查询失败时保留上次已知的 Tier，否则下次运行没有对比基准，会漏掉升级提醒和统计
        "quota_tier": tier_info["tier"] if tier_info else previous.get("quota_tier", ""),
        "tier_assignment_date": tier_info["assignment_date"] if tier_info else previous.get("tier_assignment_date", ""),
        "results_dir": args.results_dir,
    }
    with open(fleet_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FLEET_INDEX_FIELDS)
        writer.writeheader()
        for key in sorted(rows):
            writer.writerow(rows[key])


def read_last_known_tier(results_root, subscription_id):
    # 从 fleet_index.csv 里读上一次记录的 Tier 及其生效时间，用于和这次开始前查到的 Tier 比较
    fleet_path = os.path.join(results_root, "fleet_index.csv")
    if not os.path.exists(fleet_path):
        return None, None
    with open(fleet_path, "r", newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row.get("subscription_id") == subscription_id:
                return row.get("quota_tier") or None, row.get("tier_assignment_date") or None
    return None, None


def update_fleet_tier_only(results_root, subscription_id, tier_info):
    # 检测到 Tier 变化但跳过本次运行时，只更新 Tier 字段，不要用空统计覆盖上一次真实运行的数据
    fleet_path = os.path.join(results_root, "fleet_index.csv")
    if not os.path.exists(fleet_path):
        return
    rows = {}
    with open(fleet_path, "r", newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            rows[row["subscription_id"]] = row
    if subscription_id not in rows:
        return
    rows[subscription_id]["quota_tier"] = tier_info["tier"] if tier_info else ""
    rows[subscription_id]["tier_assignment_date"] = tier_info["assignment_date"] if tier_info else ""
    with open(fleet_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FLEET_INDEX_FIELDS)
        writer.writeheader()
        for key in sorted(rows):
            writer.writerow(rows[key])


TIER_LOG_FIELDS = [
    "run_id", "action", "start_tier", "tier_assignment_utc", "started_at_utc",
    "next_tier", "upgrade_status", "upgrade_applicable_utc",
]


def append_tier_log(results_dir, run_id, start_tier_info, started_at, action="run"):
    # action：run = 真实运行；skipped_* = 只查询未发请求（不计入升级统计，只用于保留 Tier 和资格的时间线）。
    # 旧版本文件缺少新列时整体重写补齐，旧行的 action 留空（视同 run）
    os.makedirs(results_dir, exist_ok=True)
    tier_log_path = os.path.join(results_dir, "tier_log.csv")
    rows = []
    if os.path.exists(tier_log_path):
        with open(tier_log_path, "r", newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
    info = start_tier_info or {}
    applicable = parse_azure_time(info.get("upgrade_date"))
    assigned = parse_azure_time(info.get("assignment_date"))
    rows.append({
        "run_id": run_id,
        "action": action,
        "start_tier": info.get("tier") or "",
        "tier_assignment_utc": assigned.strftime("%Y-%m-%dT%H:%M:%SZ") if assigned else "",
        "started_at_utc": started_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "next_tier": info.get("next_tier") or "",
        "upgrade_status": info.get("upgrade_status") or "",
        "upgrade_applicable_utc": applicable.strftime("%Y-%m-%dT%H:%M:%SZ") if applicable else "",
    })
    with open(tier_log_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=TIER_LOG_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


TIER_TRANSITIONS_FIELDS = [
    "subscription_id", "name", "model", "from_tier", "to_tier",
    "detected_at", "tier_assignment_date", "period_start", "period_end",
    "days_in_from_tier", "runs_in_from_tier",
    "total_tokens_in_from_tier", "estimated_cost_in_from_tier_usd",
]


def record_tier_transition(results_dir, results_root, subscription_id, label, model, from_tier, to_tier, tier_info,
                           from_tier_assignment=None):
    # 检测到 Tier 变化时，把这之前打着 from_tier 标签的所有 run 聚合一下，回答「这个 Tier 花了几天/多少 token/多少钱」
    tier_log_path = os.path.join(results_dir, "tier_log.csv")
    history_path = os.path.join(results_dir, "history.csv")
    tier_by_run = {}
    started_by_run = {}
    if os.path.exists(tier_log_path):
        with open(tier_log_path, "r", newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                tier_by_run[row["run_id"]] = row.get("start_tier")
                started_by_run[row["run_id"]] = row.get("started_at_utc")

    runs_count = 0
    total_tokens = 0
    total_cost = 0.0
    earliest_start = None
    first_run_any_tier = None
    latest_end = None
    if os.path.exists(history_path):
        with open(history_path, "r", newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                run_id = row.get("run_id")
                duration = float(row.get("duration_s") or 0)
                try:
                    if started_by_run.get(run_id):
                        run_dt = datetime.strptime(started_by_run[run_id], "%Y-%m-%dT%H:%M:%SZ")
                    else:
                        # 旧记录没有 UTC 开始时间：run_id 是运行结束时的本机本地时间，换算成 UTC 后减去耗时
                        run_dt = (
                            datetime.strptime(run_id, "%Y%m%d_%H%M%S").astimezone(timezone.utc).replace(tzinfo=None)
                            - timedelta(seconds=duration)
                        )
                except (ValueError, TypeError):
                    run_dt = None
                if run_dt is not None and (first_run_any_tier is None or run_dt < first_run_any_tier):
                    first_run_any_tier = run_dt
                if tier_by_run.get(run_id) != from_tier:
                    continue
                runs_count += 1
                total_tokens += int(row.get("total_tokens") or 0)
                try:
                    total_cost += float(row.get("estimated_cost_usd") or 0)
                except ValueError:
                    pass
                if run_dt is not None:
                    if earliest_start is None or run_dt < earliest_start:
                        earliest_start = run_dt
                    end_dt = run_dt + timedelta(seconds=duration)
                    if latest_end is None or end_dt > latest_end:
                        latest_end = end_dt

    # 周期起点用上一级的实际生效时间（整级都未运行也能算天数）；
    # 若该生效时间早于该订阅的第一次运行（即开始提额前就已在这一级），改用第一次运行时间
    prev_assigned = parse_azure_time(from_tier_assignment)
    prev_assigned = prev_assigned.replace(tzinfo=None) if prev_assigned else None
    if prev_assigned and (first_run_any_tier is None or prev_assigned >= first_run_any_tier):
        period_start = prev_assigned
    else:
        period_start = earliest_start or prev_assigned

    period_end = latest_end
    assignment_date = tier_info.get("assignment_date") if tier_info else None
    if assignment_date:
        try:
            # Azure 返回的是实际升级生效的时刻，比最后一次 run 结束时间更准确，优先用它作为周期终点
            period_end = datetime.strptime(assignment_date.split(".")[0].rstrip("Z"), "%Y-%m-%dT%H:%M:%S")
        except ValueError:
            pass
    days_elapsed = None
    if period_start and period_end:
        days_elapsed = (period_end - period_start).total_seconds() / 86400.0

    transitions_path = os.path.join(results_root, "tier_transitions.csv")
    is_new = not os.path.exists(transitions_path)
    with open(transitions_path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=TIER_TRANSITIONS_FIELDS)
        if is_new:
            writer.writeheader()
        writer.writerow({
            "subscription_id": subscription_id,
            "name": label,
            "model": model,
            "from_tier": from_tier,
            "to_tier": to_tier,
            "detected_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "tier_assignment_date": assignment_date or "",
            "period_start": period_start.strftime("%Y-%m-%dT%H:%M:%SZ") if period_start else "",
            "period_end": period_end.strftime("%Y-%m-%dT%H:%M:%SZ") if period_end else "",
            "days_in_from_tier": f"{days_elapsed:.2f}" if days_elapsed is not None else "",
            "runs_in_from_tier": runs_count,
            "total_tokens_in_from_tier": total_tokens,
            "estimated_cost_in_from_tier_usd": f"{total_cost:.6f}",
        })



def detect_tier_change(args, tier_info):
    # 与 fleet_index.csv 中上次记录的 Tier 对比；有变化时记录上一级 Tier 的升级统计并提醒调高部署 TPM
    subscription_id = getattr(args, "subscription_id", None) or args.label
    results_root = getattr(args, "results_root", args.results_dir)
    last_tier, last_assignment = read_last_known_tier(results_root, subscription_id)
    if not last_tier or last_tier == tier_info["tier"]:
        return False
    record_tier_transition(
        args.results_dir, results_root, subscription_id, args.label, args.model,
        last_tier, tier_info["tier"], tier_info, last_assignment,
    )
    print(
        f"[{args.label}] 检测到配额 Tier 发生变化：{last_tier} -> {tier_info['tier']}！"
        f"请先去 Azure Foundry 门户把 {args.model} 这个部署的 TPM 配额调整到新 Tier 的上限。",
        flush=True,
    )
    last_n, current_n = tier_number(last_tier), tier_number(tier_info["tier"])
    if last_n is not None and current_n is not None and current_n - last_n > 1:
        print(
            f"[{args.label}] 注意：上次记录后跨过了多个 Tier（{last_tier} -> {tier_info['tier']}），中间 Tier 没有运行记录，"
            f"升级统计合并为一行，天数包含中间 Tier。每次升级后运行一次脚本（被跳过也可以）可以避免。",
            flush=True,
        )
    return True


async def run(args, stop_event):
    with open(args.prompt_file, "r", encoding="utf-8") as f:
        prompt = f.read()
    prompt_repeat = max(1, getattr(args, "prompt_repeat", 1))
    if prompt_repeat > 1:
        prompt = "\n\n".join([prompt] * prompt_repeat)

    url = f"{args.base_url.rstrip('/')}/chat/completions"
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {args.api_key}"}
    make_body = build_request_body(args.model, prompt, args.max_tokens, getattr(args, "cache_bust", False))

    stats = Stats()
    started_at = datetime.now(timezone.utc)
    start_time = time.monotonic()
    deadline = start_time + args.duration
    subscription_id = getattr(args, "subscription_id", None) or args.label

    loop = asyncio.get_running_loop()

    start_tier_info = None
    if not args.no_tier_check:
        # 开始前先查一次，方便根据订阅当前所在 Tier（不一定是 Tier1）决定这次该跑多大并发；run_all 预检已查到的结果直接复用
        start_tier_info = getattr(args, "preloaded_tier_info", None) or await loop.run_in_executor(
            None, fetch_quota_tier, subscription_id
        )
        if start_tier_info:
            print(f"[{args.label}] 开始前配额 Tier: {start_tier_info['tier']}", flush=True)
            print(f"[{args.label}] {describe_upgrade(start_tier_info)}", flush=True)
            if detect_tier_change(args, start_tier_info) and not getattr(args, "force", False):
                print(
                    f"[{args.label}] 确认调整完成后重新运行本脚本即可（也可以加 --force 跳过这次提醒直接运行）。"
                    f"本次已跳过，未发送任何请求，不产生费用。",
                    flush=True,
                )
                update_fleet_tier_only(getattr(args, "results_root", args.results_dir), subscription_id, start_tier_info)
                append_tier_log(
                    args.results_dir, time.strftime("%Y%m%d_%H%M%S"), start_tier_info, started_at, "skipped_tier_change"
                )
                return
        else:
            print(f"[{args.label}] 开始前查询配额 Tier 失败（需本机已 az login 且订阅ID正确）", flush=True)

    # python.org 发行版常缺本地根证书，显式用 certifi 的 CA 链校验，避免 SSLCertVerificationError
    ssl_context = ssl.create_default_context(cafile=certifi.where())
    connector = aiohttp.TCPConnector(limit=args.concurrency, ssl=ssl_context, ttl_dns_cache=300)
    timeout = aiohttp.ClientTimeout(total=getattr(args, "request_timeout", 60), sock_connect=10)
    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
        if not args.no_price_lookup:
            fetched = await fetch_retail_price(session, args.model)
            if fetched:
                PRICE_TABLE[args.model] = fetched
                print(
                    f"[{args.label}] 已通过 Azure Retail Prices API 获取 {args.model} 单价: "
                    f"input=${fetched['input']}/1M output=${fetched['output']}/1M",
                    flush=True,
                )
            elif args.model in PRICE_TABLE:
                print(f"[{args.label}] 在线查价失败，使用本地回退单价", flush=True)
            else:
                print(f"[{args.label}] 在线查价失败且无本地回退单价，费用将显示为未知", flush=True)

        ramp_up = max(0.0, getattr(args, "ramp_up", 0))
        workers = [
            asyncio.create_task(worker(
                session, url, headers, make_body, stats, deadline, stop_event,
                ramp_up * i / args.concurrency,
            ))
            for i in range(args.concurrency)
        ]
        reporter = asyncio.create_task(
            progress_reporter(stats, start_time, deadline, args.model, args.report_interval, args.label)
        )

        async def drain_guard():
            # 到时间或 Ctrl+C 后只等 drain_seconds，剩余在途请求直接取消，避免被慢请求拖住整个请求超时
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=max(0.0, deadline - time.monotonic()))
            except asyncio.TimeoutError:
                pass
            await asyncio.sleep(getattr(args, "drain_seconds", 10))
            for w in workers:
                w.cancel()

        guard = asyncio.create_task(drain_guard())
        await asyncio.gather(*workers, return_exceptions=True)
        guard.cancel()
        reporter.cancel()

    elapsed = time.monotonic() - start_time
    cost = estimate_cost(args.model, stats.prompt_tokens, stats.completion_tokens, stats.cached_tokens)

    # Tier 只在运行前查一次；运行中如果发生升级，下次运行前与 fleet_index.csv 的对比会发现
    tier_info = start_tier_info
    print(f"\n================ [{args.label}] 运行汇总 ================")
    write_summary(args, stats, elapsed, cost, sys.stdout, tier_info, started_at)

    os.makedirs(args.results_dir, exist_ok=True)
    # run_id 只用作文件名：运行结束时的本机本地时间；带时区的开始时间见 started_at（UTC）
    run_id = time.strftime("%Y%m%d_%H%M%S")
    run_file = os.path.join(args.results_dir, f"run_{run_id}.txt")
    history_path = os.path.join(args.results_dir, "history.csv")
    summary_path = os.path.join(args.results_dir, "cumulative_summary.txt")

    with open(run_file, "w", encoding="utf-8") as f:
        write_summary(args, stats, elapsed, cost, f, tier_info, started_at)
    append_history_csv(history_path, run_id, args, stats, elapsed, cost)
    write_cumulative_summary(history_path, summary_path)
    upsert_fleet_index(getattr(args, "results_root", args.results_dir), subscription_id, args, stats, elapsed, cost, tier_info, run_id)
    if not args.no_tier_check:
        # 给这次 run 打上 Tier 标签，供下次检测到变化时聚合统计这个 Tier 总共花了几天/多少钱/多少token
        append_tier_log(args.results_dir, run_id, start_tier_info, started_at)

    print(f"\n[{args.label}] 本次结果已写入: {run_file}")
    print(f"[{args.label}] 历史记录已追加: {history_path}")
    print(f"[{args.label}] 累计汇总已更新: {summary_path}")


def _sanitize_name(name):
    return "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in name.strip())


def _coerce(value, caster, default):
    if value is None or str(value).strip() == "":
        return default
    return caster(value)


class RunConfig(argparse.Namespace):
    pass


def load_accounts_csv(path, defaults):
    configs = []
    seen_subscriptions = set()
    seen_folders = set()
    with open(path, "r", newline="", encoding="utf-8-sig") as f:
        for line_no, row in enumerate(csv.DictReader(f), start=2):
            subscription = (row.get("subscription") or "").strip()
            name = (row.get("name") or "").strip()
            base_url = (row.get("base_url") or "").strip()
            api_key = (row.get("api_key") or "").strip()
            model = (row.get("model") or "").strip()
            if not (subscription and base_url and api_key and model):
                print(f"accounts.csv 第 {line_no} 行缺少 subscription/base_url/api_key/model，已跳过", file=sys.stderr)
                continue
            # 文件夹名用「友好名_订阅ID前8位」，订阅量大时既好认又不会因为重名而互相覆盖
            folder_name = _sanitize_name(f"{name}_{subscription[:8]}") if name else _sanitize_name(subscription)
            if folder_name in seen_folders:
                print(f"accounts.csv 第 {line_no} 行与前面某行的订阅和 name 都相同，结果会互相覆盖，已跳过", file=sys.stderr)
                continue
            if subscription in seen_subscriptions:
                print(
                    f"注意：accounts.csv 第 {line_no} 行与前面某行是同一订阅。同一订阅同一区域的部署共用 TPM 配额，"
                    f"Tier 变化提醒和升级统计也按订阅记录，建议每个订阅只保留一行",
                    file=sys.stderr,
                )
            seen_folders.add(folder_name)
            seen_subscriptions.add(subscription)
            cfg = RunConfig(
                label=name or subscription,
                subscription_id=subscription,
                base_url=base_url,
                api_key=api_key,
                model=model,
                prompt_file=defaults.prompt_file,
                concurrency=_coerce(row.get("concurrency"), int, defaults.concurrency),
                duration=_coerce(row.get("duration"), float, defaults.duration),
                max_tokens=_coerce(row.get("max_tokens"), int, defaults.max_tokens),
                prompt_repeat=_coerce(row.get("prompt_repeat"), int, defaults.prompt_repeat),
                ramp_up=defaults.ramp_up,
                request_timeout=defaults.request_timeout,
                drain_seconds=defaults.drain_seconds,
                cache_bust=defaults.cache_bust,
                report_interval=defaults.report_interval,
                results_dir=os.path.join(defaults.results_dir, folder_name),
                results_root=defaults.results_dir,
                no_price_lookup=defaults.no_price_lookup,
                no_tier_check=defaults.no_tier_check,
                force=defaults.force,
                csv_row_index=line_no - 2,
                target_tier=(row.get("target_tier") or "").strip() or DEFAULT_TARGET_TIER,
            )
            configs.append(cfg)
    return configs


async def run_all(configs, accounts_file=None, include_eligible=False):
    # 所有账号共用一个停止信号：信号处理器每个事件循环只能注册一个，按账号各自注册会只生效最后一个
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass  # Windows 上不支持 add_signal_handler

    configs = await precheck_upgrade_eligibility(configs, loop, accounts_file, include_eligible)
    if not configs:
        print("所有订阅都已达到目标 Tier 或已具备升级资格，本次没有发送任何请求，不产生费用。")
        return
    results = await asyncio.gather(*(run(cfg, stop_event) for cfg in configs), return_exceptions=True)
    for cfg, result in zip(configs, results):
        if isinstance(result, BaseException):
            print(f"[{cfg.label}] 运行出错（其他账号不受影响）: {result!r}", file=sys.stderr)


async def precheck_upgrade_eligibility(configs, loop, accounts_file, include_eligible):
    # 运行前并发查询各订阅的 Tier 和升级资格：把状态回写到 CSV 的 upgrade_status 列，
    # 已具备升级资格（Available）的订阅默认跳过，不发请求、不产生费用
    if any(getattr(cfg, "no_tier_check", False) for cfg in configs):
        return configs
    infos = await asyncio.gather(
        *(loop.run_in_executor(None, fetch_quota_tier, cfg.subscription_id) for cfg in configs)
    )
    if accounts_file:
        updates = {cfg.csv_row_index: tier_columns_values(info) for cfg, info in zip(configs, infos)}
        try:
            write_tier_columns(accounts_file, updates)
        except OSError as exc:
            print(f"更新 {accounts_file} 的 {'/'.join(TIER_COLUMNS)} 列失败（不影响运行）: {exc}", file=sys.stderr)

    to_run = []
    for cfg, info in zip(configs, infos):
        target_reached = reached_target_tier(info, cfg.target_tier)
        eligible = has_upgrade_eligibility(info)
        overdue = eligible and upgrade_overdue(info)
        if target_reached or (eligible and not overdue and not include_eligible):
            # 升级后紧接着就可能拿到下一级资格；跳过运行也要记录这次 Tier 变化，否则升级统计会漏掉
            if detect_tier_change(cfg, info):
                update_fleet_tier_only(cfg.results_root, cfg.subscription_id, info)
            append_tier_log(
                cfg.results_dir, time.strftime("%Y%m%d_%H%M%S"), info, datetime.now(timezone.utc),
                "skipped_target" if target_reached else "skipped_eligible",
            )
            if target_reached:
                print(
                    f"[{cfg.label}] 已达到目标 {cfg.target_tier}（当前 {info['tier']}），本次跳过（未发送任何请求，不产生费用）。"
                    f"如不再需要，可以删除该测试资源或轮换 Key。",
                    flush=True,
                )
            else:
                print(
                    f"[{cfg.label}] 已具备升级资格，本次跳过（未发送任何请求，不产生费用）：{describe_upgrade(info)}"
                    f"。如需继续提额，加 --include-eligible 运行。",
                    flush=True,
                )
            continue
        if overdue and not include_eligible:
            print(
                f"[{cfg.label}] 已超过最早生效时间 {ELIGIBLE_GRACE_HOURS} 小时仍未升级，自动恢复提额：{describe_upgrade(info)}",
                flush=True,
            )
        cfg.preloaded_tier_info = info
        to_run.append(cfg)
    return to_run


def main():
    parser = argparse.ArgumentParser(description="Foundry Quota Booster：Azure Foundry 配额 Tier 自动提升工具")
    parser.add_argument("--prompt-file", default=os.path.join(SCRIPT_DIR, "prompt.txt"))
    parser.add_argument("--concurrency", type=int, default=35, help="CSV 中某行留空时使用的默认并发 worker 数")
    parser.add_argument("--duration", type=float, default=3600, help="CSV 中某行留空时使用的默认运行时长（秒）")
    parser.add_argument("--max-tokens", type=int, default=100, help="CSV 中某行留空时使用的默认 max_completion_tokens")
    parser.add_argument(
        "--prompt-repeat", type=int, default=10,
        help="CSV 中某行留空时使用：把 prompt.txt 重复 N 次作为输入（随附 prompt 约 800 token/份），用大输入小输出提高单请求 token 量",
    )
    parser.add_argument("--ramp-up", type=float, default=30, help="在多少秒内逐步启动全部 worker，避免开局连接风暴")
    parser.add_argument("--request-timeout", type=float, default=60, help="单个请求超时（秒）")
    parser.add_argument("--drain-seconds", type=float, default=10, help="到时间后等待在途请求的最长秒数，超过即取消")
    parser.add_argument(
        "--cache-bust", action="store_true",
        help="在每个请求开头加随机串，让 Azure 自动 prompt 缓存失效（默认不加，缓存命中的输入按折扣价计费，且实测照样计入 TPM）",
    )
    parser.add_argument("--report-interval", type=float, default=10, help="进度打印间隔（秒）")
    parser.add_argument("--results-dir", default=os.path.join(SCRIPT_DIR, "results"), help="结果输出目录")
    parser.add_argument(
        "--accounts-file",
        default=os.path.join(SCRIPT_DIR, "accounts.csv"),
        help="订阅/Foundry 项目列表 CSV 文件路径，格式见 accounts.example.csv",
    )
    parser.add_argument(
        "--no-price-lookup",
        action="store_true",
        help="禁用运行时联网查价，只用脚本内置的 PRICE_TABLE 回退值",
    )
    parser.add_argument(
        "--no-tier-check",
        action="store_true",
        help="禁用运行前通过本地 az CLI 查询订阅当前配额 Tier（需要本机已 az login）",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="检测到配额 Tier 相比上次记录发生变化时，仍强制按当前并发继续运行（默认会跳过本次并提示先去调整 Foundry 的 TPM）",
    )
    parser.add_argument(
        "--include-eligible",
        action="store_true",
        help="已具备升级资格（Available）的订阅默认会被跳过；加上此开关则仍然继续提额（例如过了最早生效时间仍未升级时）",
    )
    args = parser.parse_args()

    if not os.path.exists(args.prompt_file):
        print(f"找不到 prompt 文件: {args.prompt_file}", file=sys.stderr)
        sys.exit(1)

    if not os.path.exists(args.accounts_file):
        print(f"找不到账号列表文件: {args.accounts_file}，请参考 accounts.example.csv 创建", file=sys.stderr)
        sys.exit(1)

    configs = load_accounts_csv(args.accounts_file, args)
    if not configs:
        print(f"{args.accounts_file} 中没有有效的账号行", file=sys.stderr)
        sys.exit(1)
    print(f"从 {args.accounts_file} 读取到 {len(configs)} 个账号，开始运行...")
    asyncio.run(run_all(configs, args.accounts_file, args.include_eligible))


if __name__ == "__main__":
    main()
