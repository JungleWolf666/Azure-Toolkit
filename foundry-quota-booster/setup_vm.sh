#!/usr/bin/env bash
# 在全新的 Ubuntu 22.04/24.04 Azure VM 上一次性准备 Foundry Quota Booster 运行环境：
#   bash setup_vm.sh            # 安装 Python 虚拟环境、依赖、tmux，并调高文件句柄上限
#   bash setup_vm.sh --with-az  # 同时安装 Azure CLI（用于查询配额 Tier，之后需执行 az login --use-device-code）
set -euo pipefail

cd "$(dirname "$0")"

sudo apt-get update -y
sudo apt-get install -y python3 python3-venv python3-pip tmux

if [ ! -d .venv ]; then
    python3 -m venv .venv
fi
./.venv/bin/pip install --upgrade pip >/dev/null
./.venv/bin/pip install -r requirements.txt

# 高并发下每个连接占一个文件句柄，默认 1024 不够用
LIMITS_FILE=/etc/security/limits.d/99-quota-booster.conf
if [ ! -f "${LIMITS_FILE}" ]; then
    printf '* soft nofile 65535\n* hard nofile 65535\n' | sudo tee "${LIMITS_FILE}" >/dev/null
fi

if [ "${1:-}" = "--with-az" ] && ! command -v az >/dev/null 2>&1; then
    curl -sL https://aka.ms/InstallAzureCLIDeb | sudo bash
fi

if [ ! -f accounts.csv ]; then
    cp accounts.example.csv accounts.csv
    chmod 600 accounts.csv
    echo "已从模板创建 accounts.csv，请编辑填入真实配置: nano accounts.csv"
fi

echo "环境准备完成。重新登录 SSH 后文件句柄上限生效，之后运行："
echo "  tmux new -s qb"
echo "  source .venv/bin/activate && python quota_booster.py"
