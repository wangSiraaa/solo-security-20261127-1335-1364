#!/usr/bin/env python3
"""轮次发布处 + 独立公告席：端到端可验演示。

同一个脚本对两种开架策略各跑一遍完全相同的输入（三件分时到稿、
两次停机再起、截止后投放、独立公告席、外部观察员、撤权），并把所有
凭据写入 ``rounddesk/deliverables/``，最后由独立验证器复核。

场景时间线（整数秒，day0 零点起）：
    6000~6200  三件稿分时封存、出单；前两件获批，第三件仅后台预览
    9000       早两件开放（item: 逐稿；group: 冻结后一次切换）
    9500       读者实际打开早两件 —— 第一次停机再起
    15000      越过发布处截止钟 14000，第三件投放被拒并审计
    17100      越过公告席截止钟 17000，次日凭据被标注“另属后轮”
    91300      次日开窗后旧凭据被标注“无从确认”
    闭轮公示前 第二次停机再起，重放哈希链后闭轮
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from rdlib.desk import (  # noqa: E402
    AnnouncementDesk,
    DeskRejected,
    LABEL_CURRENT,
    LABEL_LATER,
    LABEL_UNKNOWN,
)
from rdlib.office import OfficeRejected, PublishingOffice  # noqa: E402
from rdlib.primitives import (  # noqa: E402
    EnvelopeError,
    decode_token,
    encode_token,
)

OUT = ROOT / "deliverables"
OFFICE_WINDOW = (4000, 10000)   # 截止 14000
DESK_WINDOW = (5000, 12000)     # 截止 17000
T_SEAL_1, T_SEAL_2, T_SEAL_3 = 6000, 6100, 6200
T_OPEN = 9000
T_AFTER_OFFICE_CUTOFF = 15000
T_AFTER_DESK_CUTOFF = 17100
T_NEXT_DAY = 91300              # 次日开窗后（窗 90400–100400 / 91400–103400）

BODIES = {
    "MS-1": "早两件之一：晨稿正文",
    "MS-2": "早两件之二：午稿正文",
    "MS-3": "第三件：夜稿，仍带待批预览",
}
LOCATIONS = {"MS-1": "loc-ms1", "MS-2": "loc-ms2", "MS-3": "loc-ms3"}


class Report:
    def __init__(self) -> None:
        self.checks: list[dict] = []

    def check(self, name: str, ok: bool, detail: str = "") -> None:
        self.checks.append({"name": name, "ok": bool(ok), "detail": detail})
        mark = "PASS" if ok else "FAIL"
        print(f"  [{mark}] {name}" + (f" —— {detail}" if detail else ""))

    def all_ok(self) -> bool:
        return all(c["ok"] for c in self.checks)


def build_office(base: Path, strategy: str) -> PublishingOffice:
    root = base / f"office-{strategy}"
    if root.exists():
        shutil.rmtree(root)
    return PublishingOffice.initialize(
        root, location="office-A", strategy=strategy,
        window_start=OFFICE_WINDOW[0], window_length=OFFICE_WINDOW[1],
        key_id="office-key-1", now=T_SEAL_1)


def build_desk(base: Path, strategy: str,
               office: PublishingOffice) -> AnnouncementDesk:
    # 每个策略配一个独立公告席（独立地点钟、独立日志与钥匙）。
    root = base / f"desk-{strategy}"
    if root.exists():
        shutil.rmtree(root)
    return AnnouncementDesk.initialize(
        root, location=f"desk-{strategy}", key_id="desk-key-1",
        window_start=DESK_WINDOW[0], window_length=DESK_WINDOW[1],
        trusted_offices={"office-key-1": office.root / "verify.key"},
        now=T_SEAL_1)


def run_strategy(base: Path, strategy: str, report: Report) -> dict:
    print(f"\n=== 策略 {strategy}: "
          f"{'逐稿开架，清单依据逐稿事实' if strategy == 'item' else '冻结成组，一次切换，清单依据组边界'} ===")
    office = build_office(base, strategy)
    desk = build_desk(base, strategy, office)

    # 1) 三件稿分时封存与出单；前两件获批，第三件只预览。
    for i, (mid, body) in enumerate(BODIES.items()):
        office.set_clock([T_SEAL_1, T_SEAL_2, T_SEAL_3][i])
        office.seal_manuscript(mid, f"标题-{mid}", "v1", body)
        office.prepare_order(f"ORD-{mid}", mid, LOCATIONS[mid], "hold")
    office.set_clock(T_OPEN - 200)
    office.grant_approval("MS-1")
    office.grant_approval("MS-2")
    formal_tail_before_preview = office.formal.tail_hash
    office.enter_preview("MS-3")
    report.check(
        f"{strategy}/后台预览不生成正式在架记录",
        office.formal.tail_hash == formal_tail_before_preview
        and office.preview.size == 1 and not office.is_readable("MS-3"))

    # 2) 开放早两件。
    tokens: dict[str, str] = {}
    if strategy == "item":
        tokens["MS-1"] = office.deliver("ORD-MS-1")
        office.set_clock(T_OPEN)
        tokens["MS-2"] = office.deliver("ORD-MS-2")
        report.check(f"{strategy}/逐稿投放后各自立即可读，无需凑组",
                     office.is_readable("MS-1") and office.is_readable("MS-2"))
    else:
        office.freeze_group("g-early", ["ORD-MS-1", "ORD-MS-2"])
        frozen_readable = office.is_readable("MS-1")
        office.set_clock(T_OPEN)
        group_tokens = office.switch_group("g-early")
        tokens["MS-1"], tokens["MS-2"] = group_tokens
        report.check(f"{strategy}/冻结不可读、切换后整组统一可读",
                     not frozen_readable and office.is_readable("MS-1")
                     and office.is_readable("MS-2"))

    # 3) 读者确实打开早两件 -> 第一次停机再起。
    office.open_for_reader("MS-1", "reader-A")
    office.open_for_reader("MS-2", "reader-B")
    office_1 = PublishingOffice(office.root)   # 第一次重启
    office_1.verify_chain()
    report.check(
        f"{strategy}/第一次停机再起：早两件仍可读、第三件不可读、留痕不丢",
        office_1.is_readable("MS-1") and office_1.is_readable("MS-2")
        and not office_1.is_readable("MS-3")
        and len(office_1.state.reads) == 2)

    # 4) 截止钟后投放第三件：被拒、审计、降到下一轮。
    office_1.set_clock(T_AFTER_OFFICE_CUTOFF)
    office_1.grant_approval("MS-3")  # 即使补批也救不了本轮
    try:
        if strategy == "item":
            office_1.deliver("ORD-MS-3")
        else:
            office_1.freeze_group("g-late", ["ORD-MS-3"])
            office_1.switch_group("g-late")
        raised = False
    except OfficeRejected:
        raised = True
    report.check(
        f"{strategy}/截止后投放被拒并留 delivery-rejected，第三件不入本轮",
        raised and not office_1.is_readable("MS-3")
        and any(r["manuscript_id"] == "MS-3"
                for r in office_1.state.rejections))

    # 5) 次日开窗：同版号同封存时间的稿重新出柜，只能进下一轮。
    office_1.set_clock(T_NEXT_DAY)
    office_1.prepare_order("ORD-MS-3-R2", "MS-3", "loc-ms3-r2", "ready")
    if strategy == "item":
        late_token = office_1.deliver("ORD-MS-3-R2")
    else:
        office_1.freeze_group("g-r2", ["ORD-MS-3-R2"])
        late_token = office_1.switch_group("g-r2")[0]
    late_payload = office_1.verify_receipt_token(late_token)
    early_payload = office_1.verify_receipt_token(tokens["MS-1"])
    report.check(
        f"{strategy}/实际出柜移过截点：版号/历史不变但轮次降级",
        late_payload["round_id"] != early_payload["round_id"]
        and late_payload["version"] == "v1"
        and late_payload["body_sha256"]
        == office_1.state.manuscripts["MS-3"]["body_sha256"],
        f"早轮={early_payload['round_id']} 晚轮={late_payload['round_id']}")

    # 6) 闭轮公示前第二次停机再起，重放后闭轮。
    office_2 = PublishingOffice(office_1.root)
    office_2.verify_chain()
    day0_round = early_payload["round_id"]
    manifest, closure_token = office_2.close_round(day0_round)
    entries = sorted(e["manuscript_id"] for e in manifest["entries"])
    report.check(
        f"{strategy}/第二次停机再起后闭轮清单只含早两件，依据="
        f"{manifest['basis']}",
        entries == ["MS-1", "MS-2"],
        f"entries={entries}")

    # 7) 公告席：三类标注 + 同位置抢占 + 生效公告验证真打开 + 撤权。
    desk.set_clock(T_OPEN + 100)
    rec1 = desk.ingest(tokens["MS-1"], BODIES["MS-1"])
    rec2 = desk.ingest(tokens["MS-2"], BODIES["MS-2"])
    report.check(f"{strategy}/公告席标注本轮投放为『{LABEL_CURRENT}』",
                 rec1["label"] == LABEL_CURRENT
                 and rec2["label"] == LABEL_CURRENT)

    # 同名同位置抢占：另一篇合法凭据指向已承诺地点，必须被拒。
    office_2.seal_manuscript("MS-1X", "标题-MS-1", "v1", "同名不同正文")
    office_2.grant_approval("MS-1X")
    office_2.set_clock(T_NEXT_DAY)
    office_2.prepare_order("ORD-MS-1X", "MS-1X", LOCATIONS["MS-1"], "ready")
    if strategy == "item":
        squat_token = office_2.deliver("ORD-MS-1X")
    else:
        office_2.freeze_group("g-squat", ["ORD-MS-1X"])
        squat_token = office_2.switch_group("g-squat")[0]
    try:
        desk.ingest(squat_token, "同名不同正文")
        squat_blocked = False
    except DeskRejected:
        squat_blocked = True
    report.check(f"{strategy}/同位置另一篇（标题相同）不得抢前一篇的位置",
                 squat_blocked
                 and desk.locations.holder(LOCATIONS["MS-1"])[
                     "manuscript_id"] == "MS-1")

    # 另属后轮：公告席走到自己截止之后，受理次日投放凭据。
    desk.set_clock(T_AFTER_DESK_CUTOFF)
    rec_late = desk.ingest(late_token, BODIES["MS-3"])
    report.check(f"{strategy}/公告席以自己的钟标注『{LABEL_LATER}』",
                 rec_late["label"] == LABEL_LATER)

    # 无从确认：次日开窗后拿 day0 的旧凭据再次送达（跨轮重复受理）。
    desk.set_clock(T_NEXT_DAY)
    rec_old = desk.ingest(tokens["MS-1"], BODIES["MS-1"])
    report.check(f"{strategy}/早于本轮开窗的旧凭据标注『{LABEL_UNKNOWN}』",
                 rec_old["label"] == LABEL_UNKNOWN)

    announcement, ann_token = desk.publish_announcement(
        f"ANN-{strategy}-1")
    labels = {i["ingest_id"]: i["label"] for i in announcement["items"]}
    report.check(
        f"{strategy}/一份已生效公告同时承载三类标注",
        {LABEL_CURRENT, LABEL_LATER, LABEL_UNKNOWN}
        <= set(labels.values()))

    # 外部观察员凭授权真打开；随后撤权，凭据仍真但取不到正文。
    grant = desk.issue_grant(LOCATIONS["MS-1"], "observer-X")
    opened = desk.open_for_observer(grant)
    report.check(f"{strategy}/生效公告+授权下观察员实际打开正文",
                 opened == BODIES["MS-1"])
    desk.revoke_location(LOCATIONS["MS-1"])
    desk_restarted = AnnouncementDesk(desk.root)
    try:
        desk_restarted.open_for_observer(grant)
        denied = False
    except DeskRejected:
        denied = True
    still_valid = office_2.verify_receipt_token(tokens["MS-1"])[
        "manuscript_id"] == "MS-1"
    report.check(
        f"{strategy}/撤权后取不到正文，但原投放凭据仍验得真",
        denied and still_valid)

    # 8) 篡改凭据必被识别。
    forged = decode_token(tokens["MS-1"])
    forged["payload"]["body_sha256"] = "f" * 64
    try:
        desk.ingest(encode_token(forged), BODIES["MS-1"])
        tamper_blocked = False
    except DeskRejected:
        tamper_blocked = True
    report.check(f"{strategy}/改写凭据内容即签名失配被拒", tamper_blocked)

    return {
        "strategy": strategy,
        "tokens": {**tokens, "MS-3-late": late_token,
                   "announcement": ann_token, "grant": grant,
                   "closure": closure_token},
        "announcement": announcement,
        "round_manifest": manifest,
    }


def main() -> int:
    if OUT.exists():
        shutil.rmtree(OUT)
    (OUT / "tokens").mkdir(parents=True)
    report = Report()
    summaries = []
    for strategy in ("item", "group"):
        result = run_strategy(OUT, strategy, report)
        summaries.append({
            "strategy": strategy,
            "round_manifest": {
                "round_id": result["round_manifest"]["round_id"],
                "basis": result["round_manifest"]["basis"],
                "entries": result["round_manifest"]["entries"],
            },
            "announcement_items": [
                {"ingest_id": i["ingest_id"], "label": i["label"]}
                for i in result["announcement"]["items"]
            ],
        })
        for name, token in result["tokens"].items():
            (OUT / "tokens" / f"{strategy}-{name}.token").write_text(
                token, encoding="utf-8")
    (OUT / "summary.json").write_text(
        json.dumps({"checks": report.checks, "strategies": summaries},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    ok = report.all_ok()
    print("\n========================================")
    print(f"演示检查合计 {len(report.checks)} 项，"
          f"全部通过: {ok}")
    print(f"凭据目录: {OUT}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
