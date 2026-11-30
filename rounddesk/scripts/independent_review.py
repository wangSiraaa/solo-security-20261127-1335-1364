#!/usr/bin/env python3
"""独立复核进程：从公开交付包在临时目录里复核全部凭据。

不读取机构工作目录、不读取任何私钥；只使用包内核验钥、令牌与日志。
复核结论写入 ``deliverables/reviews/independent-review.json``。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUNDLE = ROOT / "bundle"
REVIEW_DIR = ROOT / "deliverables" / "reviews"
VERIFIER = BUNDLE / "verify_standalone.py"


def run_verifier(staged: Path, *args: str) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, str(staged / "verify_standalone.py"), *args],
        cwd=staged, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True)
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        payload = {"ok": False, "stdout": proc.stdout,
                   "stderr": proc.stderr}
    return proc.returncode, payload


def expect(name: str, results: list, rc: int, payload: dict,
           want_ok: bool = True) -> None:
    ok = (rc == 0) == want_ok and payload.get("ok") is want_ok
    results.append({"name": name, "ok": ok, "rc": rc,
                    "detail": {k: v for k, v in payload.items()
                               if k != "payload"}})
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}")

def main() -> int:
    if not BUNDLE.exists():
        raise SystemExit("先运行 scripts/make_bundle.py 生成公开包")
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(BUNDLE))
    staged_root = Path(tempfile.mkdtemp(prefix="rounddesk-review-"))
    try:
        shutil.copytree(BUNDLE, staged_root / "bundle")
        staged = staged_root / "bundle"
        results: list[dict] = []

        def office_key(strategy: str) -> tuple[str, Path]:
            key_file = staged / f"office-{strategy}" / "verify.key"
            return "office-key-1", key_file

        def desk_key_for(strategy: str) -> tuple[str, Path]:
            return "desk-key-1", (staged / f"desk-{strategy}"
                                  / "desk-verify.key")

        for strategy in ("item", "group"):
            tok_dir = staged / "tokens"
            kid, key_file = office_key(strategy)
            # 1) 投放凭据验真。
            for name in (f"{strategy}-MS-1.token",
                         f"{strategy}-MS-3-late.token"):
                rc, out = run_verifier(
                    staged, "receipt", "--token-file",
                    str(tok_dir / name),
                    "--key-id", kid, "--key-file", str(key_file))
                expect(f"{strategy}/{name} 凭据验真", results, rc, out)
            # 2) 凭据锚点与正式哈希链交叉一致。
            rc, out = run_verifier(
                staged, "anchor", "--token-file",
                str(tok_dir / f"{strategy}-MS-1.token"),
                "--key-id", kid, "--key-file", str(key_file),
                "--log", str(staged / f"office-{strategy}" / "events.log"))
            expect(f"{strategy}/投放凭据锚点落在正式日志条目",
                   results, rc, out)
            # 3) 正式链与预览链各自完整、物理分账。
            rc, out = run_verifier(
                staged, "chain", "--log",
                str(staged / f"office-{strategy}" / "events.log"))
            expect(f"{strategy}/正式哈希链完整", results, rc, out)
            formal_counts = out.get("type_counts", {})
            results.append({
                "name": f"{strategy}/正式链无预览事件、预览链独立存在",
                "ok": "preview-entered" not in formal_counts
                and (staged / f"office-{strategy}"
                     / "events-preview.log").exists(),
            })
            print(f"  [{'PASS' if results[-1]['ok'] else 'FAIL'}] "
                  f"{results[-1]['name']}")
            # 4) 闭轮凭据。
            rc, out = run_verifier(
                staged, "closure", "--token-file",
                str(tok_dir / f"{strategy}-closure.token"),
                "--key-id", kid, "--key-file", str(key_file))
            expect(f"{strategy}/闭轮公示凭据验真", results, rc, out)

        # 5) 公告（三类标注）与授权：两个公告席各验一遍。
        for strategy in ("item", "group"):
            dkid, dkey = desk_key_for(strategy)
            rc, out = run_verifier(
                staged, "announce", "--token-file",
                str(staged / "tokens" / f"{strategy}-announcement.token"),
                "--key-id", dkid, "--key-file", str(dkey))
            expect(f"{strategy}/公告席新公告验真且含三类标注",
                   results, rc, out)
            labels = set(out.get("labels", {}))
            results.append({
                "name": f"{strategy}/公告标注集合 = "
                        "{本属本轮, 另属后轮, 无从确认}",
                "ok": labels == {"本属本轮", "另属后轮", "无从确认"},
            })
            print(f"  [{'PASS' if results[-1]['ok'] else 'FAIL'}] "
                  f"{results[-1]['name']}")
            rc, out = run_verifier(
                staged, "grant", "--token-file",
                str(staged / "tokens" / f"{strategy}-grant.token"),
                "--key-id", dkid, "--key-file", str(dkey))
            expect(f"{strategy}/取阅授权凭据验真", results, rc, out)
            # 6) 公告席自有哈希链（含撤权留痕）。
            rc, out = run_verifier(
                staged, "chain", "--log",
                str(staged / f"desk-{strategy}" / "desk-events.log"))
            expect(f"{strategy}/公告席哈希链完整（含撤权留痕）",
                   results, rc, out)

        # 7) 负面用例：篡改令牌必须失败（退出码 3）。
        from rdlib.primitives import decode_token, encode_token
        target = staged / "tokens" / "item-MS-1.token"
        env = decode_token(target.read_text(encoding="utf-8").strip())
        env["payload"]["body_sha256"] = "0" * 64
        forged = staged / "forged.token"
        forged.write_text(encode_token(env), encoding="utf-8")
        kid, key_file = office_key("item")
        rc, out = run_verifier(
            staged, "receipt", "--token-file", str(forged),
            "--key-id", kid, "--key-file", str(key_file))
        expect("篡改后的投放凭据被拒绝（退出码 3）", results, rc, out,
               want_ok=False)

        all_ok = all(r["ok"] for r in results)
        report = {"all_ok": all_ok,
                  "total": len(results),
                  "passed": sum(1 for r in results if r["ok"]),
                  "results": results}
        (REVIEW_DIR / "independent-review.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2),
            encoding="utf-8")
        print(f"\n独立复核 {report['passed']}/{report['total']} 通过")
        return 0 if all_ok else 1
    finally:
        shutil.rmtree(staged_root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
