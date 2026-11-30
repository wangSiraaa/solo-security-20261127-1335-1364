#!/usr/bin/env python3
"""交接端演示：临场交入短稿，独立查看进程证明“实际错误不能发生”。

全部动作都以子进程方式运行（机构 CLI 与查看器是不同进程），查看器
只拿到核验钥与令牌，永远接触不到私钥。对每一类负面用例断言查看器
以退出码 3 + 结构化原因失败，而不是错误地放行。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from rdlib.primitives import decode_token, encode_token  # noqa: E402

PY = sys.executable
OFFICE_CLI = ROOT / "bin" / "office_cli.py"
DESK_CLI = ROOT / "bin" / "desk_cli.py"
VIEWER = ROOT / "rdlib" / "viewer.py"
WORK = ROOT / "deliverables" / "handoff"


def run(*args: str, input_token: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([str(a) for a in args],
                          capture_output=True, text=True)


def show(title: str, proc: subprocess.CompletedProcess) -> None:
    print(f"\n--- {title} (exit={proc.returncode}) ---")
    if proc.stdout.strip():
        print(proc.stdout.strip())
    if proc.stderr.strip():
        print("STDERR:", proc.stderr.strip())


def main() -> int:
    if WORK.exists():
        shutil.rmtree(WORK)
    (WORK / "bodies").mkdir(parents=True)
    office = WORK / "office"
    desk = WORK / "desk"
    tokens = WORK / "tokens"
    short_path = WORK / "bodies" / "short.txt"
    short_path.write_text("临场交入短稿正文 S-2026", encoding="utf-8")

    results: list[dict] = []

    def record(name: str, proc: subprocess.CompletedProcess,
               expect_rc: int) -> None:
        ok = proc.returncode == expect_rc
        results.append({"name": name, "ok": ok,
                        "rc": proc.returncode, "expect_rc": expect_rc})
        print(f"[{'PASS' if ok else 'FAIL'}] {name} "
              f"(rc={proc.returncode}, 期望 {expect_rc})")

    # 1) 机构侧：初始化、封存短稿、出单、批准、投放（独立进程）。
    show("初始化发布处", run(PY, OFFICE_CLI, "init", office,
         "--location", "office-H", "--strategy", "item", "--now", "6000"))
    show("封存临场短稿", run(PY, OFFICE_CLI, "seal", office,
         "--id", "S-1", "--title", "临场短稿", "--body", short_path))
    show("预备稍后公开出单", run(PY, OFFICE_CLI, "order", office,
         "--order-id", "O-S1", "--manuscript-id", "S-1",
         "--location", "loc-s1", "--mode", "hold"))
    show("后台预览（不产生正式记录）", run(PY, OFFICE_CLI, "preview", office,
         "--manuscript-id", "S-1"))
    show("批准", run(PY, OFFICE_CLI, "approve", office,
         "--manuscript-id", "S-1"))
    p = run(PY, OFFICE_CLI, "deliver", office, "--order-id", "O-S1",
            "--out", tokens / "s1.token")
    show("正式投放", p)
    record("投放成功退出码 0", p, 0)

    # 2) 独立公告席受理并出公告、授权。
    show("初始化公告席（只带核验钥）", run(PY, DESK_CLI, "init", desk,
         "--location", "desk-H",
         "--trust", f"office-key-1={office}/verify.key", "--now", "6000"))
    p = run(PY, DESK_CLI, "ingest", desk,
            "--token", tokens / "s1.token", "--body", short_path)
    show("公告席凭凭据+实见正文受理", p)
    record("受理成功退出码 0", p, 0)
    p = run(PY, DESK_CLI, "announce", desk, "--announcement-id", "ANN-H1",
            "--out", tokens / "ann.token")
    show("签发新公告", p)
    record("公告成功退出码 0", p, 0)
    p = run(PY, DESK_CLI, "grant", desk, "--location", "loc-s1",
            "--observer", "observer-hand", "--out", tokens / "grant.token")
    show("授予地点取阅权", p)

    office_key = office / "verify.key"
    desk_key = desk / "desk-verify.key"

    # 3) 独立查看进程：只持核验钥，逐条核验。
    p = run(PY, VIEWER, "verify-delivery", f"@{tokens/'s1.token'}",
            "--key-id", "office-key-1", "--key-file", office_key)
    show("查看器核验投放凭据", p)
    record("查看器确认投放凭据为真", p, 0)

    p = run(PY, VIEWER, "verify-announce", f"@{tokens/'ann.token'}",
            "--key-id", "desk-key-1", "--key-file", desk_key)
    show("查看器核验新公告", p)
    record("查看器确认公告为真", p, 0)

    p = run(PY, VIEWER, "open", f"@{tokens/'grant.token'}",
            "--desk-root", desk)
    show("查看器凭授权实际打开短稿", p)
    record("有权时实际打开成功（退出码 0）", p, 0)
    body_open_ok = "临场交入短稿正文 S-2026" in p.stdout

    # 4) 负面用例：每一类错误都必须被查看进程拒绝（退出码 3）。
    # 4a) 篡改投放凭据。
    env = decode_token((tokens / "s1.token").read_text(encoding="utf-8"))
    env["payload"]["body_sha256"] = "0" * 64
    forged = tokens / "forged.token"
    forged.write_text(encode_token(env), encoding="utf-8")
    p = run(PY, VIEWER, "verify-delivery", f"@{forged}",
            "--key-id", "office-key-1", "--key-file", office_key)
    show("篡改凭据被查看器拒绝", p)
    record("篡改凭据不得验真（退出码 3）", p, 3)

    # 4b) 用错核验钥（模拟不在接收范围的机构）。
    other_key = WORK / "wrong.key"
    other_key.write_bytes(b"x" * 32)
    p = run(PY, VIEWER, "verify-delivery", f"@{tokens/'s1.token'}",
            "--key-id", "office-key-1", "--key-file", other_key)
    show("错误核验钥被拒绝", p)
    record("非接收范围核验钥不得通过（退出码 3）", p, 3)

    # 4c) 撤权后查看器仍能验真凭据，但打不开正文。
    p = run(PY, DESK_CLI, "revoke", desk, "--location", "loc-s1")
    show("公告席撤销该地点查件权", p)
    p = run(PY, VIEWER, "verify-delivery", f"@{tokens/'s1.token'}",
            "--key-id", "office-key-1", "--key-file", office_key)
    record("撤权后投放凭据仍验得真（退出码 0）", p, 0)
    p = run(PY, VIEWER, "open", f"@{tokens/'grant.token'}",
            "--desk-root", desk)
    show("撤权后取件被查看器拒绝", p)
    record("撤权后取不到正文（退出码 3）", p, 3)

    # 4d) 后台预览从来不是正式在架：直接对未投放稿请求打开。
    p = run(PY, OFFICE_CLI, "seal", office, "--id", "S-2",
            "--title", "仅预览稿", "--body", short_path)
    run(PY, OFFICE_CLI, "order", office, "--order-id", "O-S2",
        "--manuscript-id", "S-2", "--location", "loc-s2")
    run(PY, OFFICE_CLI, "preview", office, "--manuscript-id", "S-2")
    p = run(PY, OFFICE_CLI, "open", office, "--manuscript-id", "S-2",
            "--reader", "observer-hand")
    show("仅预览稿在发布处打开被拒", p)
    record("后台预览不能当公开（发布处退出码 3）", p, 3)

    all_ok = all(r["ok"] for r in results) and body_open_ok
    out = {"all_ok": all_ok,
           "body_returned_unchanged": body_open_ok,
           "checks": results}
    (WORK / "handoff-report.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n交接端检查 {sum(1 for r in results if r['ok'])}/"
          f"{len(results)} 通过；正文原样取回: {body_open_ok}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
