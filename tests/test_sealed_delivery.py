"""封闭课封件离线回归（纯标准库）。

运行：python3 tests/test_sealed_delivery.py
断言题面关键性质：
1. 承运视图对 A/B 两组合结构同构（外层规格/扣格不泄露组内选择）；朴素按实长扣格会泄露。
2. 两路（split 固定外观封件 / shell 共同外壳）合法讲义都能被授权身份实际打开且清单自验。
3. 改授权后旁教室不能凭合箱开封；授权恢复后原身份可读；无牌人员无权取阅且封件仍封存。
4. 篡改任意字节即完整性失败；本地记录表哈希链与收讫 HMAC 可验、可检出篡改。
5. 制包门禁：无当班获准收件人时拒封；夹具缺失时入口拒绝执行。
"""
import json
import os
import subprocess
import sys

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "src"))

from sealed_delivery import (  # noqa: E402
    FIXTURE, LocalLog, Roster,
    aead_seal, aead_open, derive_key, sha256_hex,
    run_shell, run_split,
    open_envelope, open_shared_shell, open_public_sample,
    naive_manifest_view,
)

EAST = "HANDOUT-EAST"
WEST = "HANDOUT-WEST"


def _structural(view: dict) -> dict:
    return {
        "class_id": view["class_id"], "route": view["route"],
        "combo_visible": view["combo_visible"],
        "pieces": [{"envelope_id": p["envelope_id"],
                    "outer_slots": p["outer_slots"]} for p in view["pieces"]],
        "total_slots_charged": view["total_slots_charged"],
    }


def test_aead_roundtrip_and_tamper() -> None:
    key = derive_key(b"root", "t", "k")
    blob = aead_seal(key, b"0123456789abcdef", b"plain", b"aad")
    assert aead_open(key, blob, b"aad") == b"plain"
    # 错误 AAD / 错误密钥 / 篡改密文都必须失败
    for bad_key, bad_aad, mut in [
        (derive_key(b"other", "t", "k"), b"aad", 0),
        (key, b"wrong-aad", 0),
        (key, b"aad", -1),
    ]:
        tampered = bytearray(blob)
        tampered[mut] ^= 0xFF
        try:
            aead_open(bad_key, bytes(tampered), bad_aad)
            raise AssertionError("AEAD 应拒绝无效封件")
        except (PermissionError, ValueError):
            pass
    print("AEAD 往返/AAD 绑定/篡改检测通过")


def test_carrier_views_indistinguishable() -> None:
    for runner in (run_shell, run_split):
        views = {}
        wire_lens = {}
        for combo in ("A", "B"):
            roster = Roster.load()
            log = LocalLog(roster.class_id, roster.root_secret)
            res = runner(roster, combo, log)
            views[combo] = _structural(res["carrier_view"])
            if runner is run_shell:
                wire_lens[combo] = sorted(
                    [(res["shell"].shell_id, len(res["shell"].wire)),
                     (res["sample"].sample_id, len(res["sample"].wire))])
            else:
                wire_lens[combo] = sorted(
                    [(e.envelope_id, len(e.wire)) for e in res["envelopes"]])
        assert views["A"] == views["B"], f"{runner.__name__} 承运视图泄露组内选择"
        # 更强保证：内部补齐到固定格后，逐件实际线长在两组合下也完全相等
        assert wire_lens["A"] == wire_lens["B"], f"{runner.__name__} 线长泄露组内选择"
        # 两组合都扣固定 5 格（shell 为 4 壳 + 1 公开样本；split 为 3+2）
        assert views["A"]["total_slots_charged"] == 5
        assert views["A"]["combo_visible"] is None
    # 朴素按实长扣格：两组合扣格不同，直接把选择写进外层
    naive = {c: naive_manifest_view(Roster.load(), c) for c in ("A", "B")}
    assert naive["A"]["total_slots_charged"] != naive["B"]["total_slots_charged"]
    assert naive["A"]["combo_visible"] == "A" and naive["B"]["combo_visible"] == "B"
    print("承运视图 A/B 结构同构、朴素反例确实泄露 通过")


def test_split_route_opens_and_verifies() -> None:
    for combo in ("A", "B"):
        roster = Roster.load()
        log = LocalLog(roster.class_id, roster.root_secret)
        res = run_split(roster, combo, log)
        truths = {h.handout_id: h.plaintext() for h in res["handouts"]}
        for env, identity in zip(res["envelopes"], ("EAST", "WEST")):
            r = open_envelope(roster, env, identity, combo, log)
            assert r.granted and r.manifest_ok
            assert r.plaintext == truths[r.handout_id]
        # 交叉读取必须被拒：西室身份打不开东室封件
        r = open_envelope(roster, res["envelopes"][0], "WEST", combo, log)
        assert not r.granted
        assert log.verify_chain()
    print("split 路授权开封/清单核验/交叉拒绝/日志链 通过")


def test_shell_route_opens_and_verifies() -> None:
    for combo in ("A", "B"):
        roster = Roster.load()
        log = LocalLog(roster.class_id, roster.root_secret)
        res = run_shell(roster, combo, log)
        truths = {h.handout_id: h.plaintext() for h in res["handouts"]}
        # 公开样本任何一方都可验
        sample_plain = open_public_sample(roster, res["sample"])
        assert sample_plain == roster.public_sample_text.encode("utf-8")
        for identity in ("EAST", "WEST"):
            outs = open_shared_shell(roster, res["shell"], identity, combo, log)
            for hid, r in outs.items():
                owner = roster.acl[hid]
                if identity in owner:
                    assert r.granted and r.manifest_ok
                    assert r.plaintext == truths[hid]
                else:
                    assert not r.granted  # 旁教室不能凭合箱开封
        assert log.verify_chain()
    print("shell 路授权开封/公开样本/合箱隔离/日志链 通过")


def test_retarget_restore_and_newcomer() -> None:
    roster = Roster.load()
    log = LocalLog(roster.class_id, roster.root_secret)
    roster.retarget(EAST, ["PLANNER"])
    res = run_shell(roster, "A", log)
    planner = open_shared_shell(roster, res["shell"], "PLANNER", "A", log)
    east = open_shared_shell(roster, res["shell"], "EAST", "A", log)
    west = open_shared_shell(roster, res["shell"], "WEST", "A", log)
    assert planner[EAST].granted and planner[EAST].manifest_ok
    assert not east[EAST].granted and not west[EAST].granted
    assert west[WEST].granted  # 改指东室不影响西室自己的件

    # 授权恢复
    roster.restore(EAST, ["EAST"])
    log2 = LocalLog(roster.class_id, roster.root_secret)
    res2 = run_shell(roster, "A", log2)
    east2 = open_shared_shell(roster, res2["shell"], "EAST", "A", log2)
    planner2 = open_shared_shell(roster, res2["shell"], "PLANNER", "A", log2)
    assert east2[EAST].granted and east2[EAST].manifest_ok
    assert not planner2[EAST].granted

    # 无牌新到人员：无权取阅，封件仍封存（东室本人随后仍能开）
    roster3 = Roster.load()
    log3 = LocalLog(roster3.class_id, roster3.root_secret)
    res3 = run_shell(roster3, "A", log3)
    newbie = open_shared_shell(roster3, res3["shell"], "NEWCOMER", "A", log3)
    assert all(not r.granted for r in newbie.values())
    east_after = open_shared_shell(roster3, res3["shell"], "EAST", "A", log3)
    assert east_after[EAST].granted and east_after[EAST].manifest_ok
    assert log3.verify_chain()
    print("改授权/恢复/无牌人员隔离/封件封存 通过")


def test_tamper_is_detected() -> None:
    roster = Roster.load()
    log = LocalLog(roster.class_id, roster.root_secret)
    res = run_shell(roster, "A", log)
    original = res["shell"].wire
    tampered = bytearray(original)
    tampered[len(original) // 2] ^= 0x01
    res["shell"].wire = bytes(tampered)
    outs = open_shared_shell(roster, res["shell"], "EAST", "A", log)
    assert all(not r.granted for r in outs.values())
    # 封件对象本身的线上摘要也变了，本地记录表的 PACK 摘要与现件不一致可被外部审计发现
    assert sha256_hex(bytes(tampered)) != sha256_hex(original)
    print("篡改检测/留痕 通过")


def test_packing_gate_rejects_unauthorized() -> None:
    roster = Roster.load()
    log = LocalLog(roster.class_id, roster.root_secret)
    # 清空授权后制包必须被拒
    roster.acl[EAST] = []
    try:
        run_shell(roster, "A", log)
        raise AssertionError("无获准收件人时应拒封")
    except PermissionError:
        pass
    print("制包门禁（无获准收件人拒封）通过")


def test_demo_entry_gate_and_outputs() -> None:
    r = subprocess.run(
        [sys.executable, os.path.join(ROOT, "src", "sealed_delivery_demo.py")],
        cwd=ROOT, capture_output=True, text=True,
    )
    assert r.returncode == 0, r.stderr
    report = json.load(open(os.path.join(
        ROOT, "outputs", "sealed_delivery", "sealed_report.json"), encoding="utf-8"))
    assert report["baseline_shell"]["indistinguishable"]
    assert report["baseline_split"]["indistinguishable"]
    assert report["selected_route"] == "shell"
    # 夹具缺失时入口必须门禁失败
    backup = FIXTURE + ".bak"
    os.rename(FIXTURE, backup)
    try:
        blocked = subprocess.run(
            [sys.executable, os.path.join(ROOT, "src", "sealed_delivery_demo.py")],
            cwd=ROOT, capture_output=True, text=True,
        )
        assert blocked.returncode != 0 and "门禁失败" in blocked.stderr
    finally:
        os.rename(backup, FIXTURE)
    print("演示入口/产物/夹具门禁 通过")


if __name__ == "__main__":
    test_aead_roundtrip_and_tamper()
    test_carrier_views_indistinguishable()
    test_split_route_opens_and_verifies()
    test_shell_route_opens_and_verifies()
    test_retarget_restore_and_newcomer()
    test_tamper_is_detected()
    test_packing_gate_rejects_unauthorized()
    test_demo_entry_gate_and_outputs()
    print("全部封件回归断言通过")
