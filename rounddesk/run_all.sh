#!/usr/bin/env bash
# 一键跑完轮次发布/公告席的全部验证：单元测试 → 双策略演示 →
# 公开包裁剪 → 独立进程复核 → 子进程交接演示。
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

echo "[1/5] 单元测试与防篡改测试（48 项）"
python3 -m unittest discover -s tests

echo
echo "[2/5] 两种开架策略端到端演示（28 项检查）"
python3 scripts/run_demo.py

echo
echo "[3/5] 裁剪公开交付包（强制检查无私钥/正文泄漏）"
python3 scripts/make_bundle.py

echo
echo "[4/5] 独立进程只凭交付包复核（21 项）"
python3 scripts/independent_review.py

echo
echo "[5/5] 临场短稿交接与独立查看进程负面用例（11 项）"
python3 scripts/handoff_demo.py

echo
echo "全部完成。入门见 README.md，需求对照见 DESIGN.md。"
