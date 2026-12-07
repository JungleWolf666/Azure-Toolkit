#!/usr/bin/env python3
"""
check_tiers.py —— 只读查询 accounts.csv 中所有订阅的当前配额 Tier（不发送任何推理请求，不产生费用）。

用法：
    cd <项目目录>
    ./.venv/bin/python tools/check_tiers.py [accounts.csv 路径]
    默认读取同目录上一级的 accounts.csv。
"""

import csv
import os
import sys
import urllib.parse

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(SCRIPT_DIR)
sys.path.insert(0, PROJECT_DIR)

import quota_booster as qb


def main():
    accounts_path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(PROJECT_DIR, "accounts.csv")
    rows = list(csv.DictReader(open(accounts_path, encoding="utf-8-sig")))

    counts = {}
    bad_paths = []
    concurrency_sum = 0

    print("账号数", len(rows))
    print("-" * 80)
    for row in rows:
        info = qb.fetch_quota_tier(row["subscription"])
        tier = info.get("tier") if info else "查询失败"
        counts[tier] = counts.get(tier, 0) + 1
        conc = int(row.get("concurrency") or 35)
        concurrency_sum += conc
        path = urllib.parse.urlparse(row["base_url"]).path.rstrip("/")
        path_ok = "OK" if path.endswith("/openai/v1") else "缺少/openai/v1"
        upgrade_at = qb.parse_azure_time(info.get("upgrade_date")) if info else None
        print(
            f"{row['name']:<20} 当前={str(tier):<8} 下一级={str(info.get('next_tier') if info else None):<8} "
            f"资格={str(info.get('upgrade_status') if info else None):<10} "
            f"最早生效={upgrade_at.strftime('%Y-%m-%dT%H:%M:%SZ') if upgrade_at else '-'} "
            f"并发={conc:<4} 时长={row.get('duration')} path={path_ok}"
        )
        if path_ok != "OK":
            bad_paths.append(row["name"])

    print("-" * 80)
    print("Tier统计:", counts)
    print("并发总和:", concurrency_sum)
    print("缺少 /openai/v1 的账号数:", len(bad_paths))
    if bad_paths:
        print("缺少路径账号:", ", ".join(bad_paths))


if __name__ == "__main__":
    main()
