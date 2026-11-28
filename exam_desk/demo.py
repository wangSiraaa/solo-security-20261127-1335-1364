"""Walkthrough: generate a real answer packet and show what the device sees.

Run:
    python -m exam_desk.demo            # single-use product, full scenario
    python -m exam_desk.demo anchor     # session-anchor product
    python -m exam_desk.demo --json     # machine-readable dump
"""
from __future__ import annotations

import argparse
import json
from typing import Any

from .loader import (
    build_desk,
    load_paper,
    load_presenters,
    load_proofs,
    load_request,
    load_requests,
)
from .model import (
    IssuerKind,
    Right,
    SessionIssuanceRequest,
    SingleUseIssuanceRequest,
)


def _hr(title: str) -> None:
    print("\n" + "=" * 68)
    print(title)
    print("=" * 68)


def _frag_line(label: str, frag: Any) -> str:
    if frag is None:
        return f"{label}: （没有下一页）"
    return (
        f"{label}: 页{frag.page} 第{frag.question}题[{frag.index}] "
        f"正文={frag.text!r}  按下一页后题号={frag.next_question}"
    )


def run(kind: IssuerKind, as_json: bool = False) -> dict[str, Any]:
    req = load_request(load_requests()[0])
    paper = load_paper()
    presenters = load_presenters()
    proofs = load_proofs()
    desk, issuer, publisher, _ = build_desk(kind, proofs=proofs, presenters=presenters)
    session = desk.start(req)
    trace: dict[str, Any] = {"product": kind.value, "steps": []}

    if not as_json:
        _hr(f"产品：{kind.label}   考试：{req.exam}   考场：{req.room}   别名：{req.alias}")
        print(f"报名端只给出别名 {req.alias}、考试 {req.exam}、考场 {req.room}；"
              f"无姓名、无证件号、无理由。")

    # ---- Step 1: first packet, per-question display ------------------- #
    if kind is IssuerKind.SINGLE_USE:
        cred = issuer.issue(SingleUseIssuanceRequest(
            alias=req.alias, room=req.room, right=Right.QUESTION_VIEW,
            reader=req.reader, item="AQ",
        ))
    else:
        cred = issuer.issue(SessionIssuanceRequest(
            alias=req.alias, room=req.room,
            rights=frozenset({Right.QUESTION_VIEW, Right.TIMER}),
        ))

    step1 = desk.submit(
        session, presenter_id=req.reader,
        requested=[Right.QUESTION_VIEW], proofs=[cred],
    )
    trace["steps"].append(step1.to_dict())

    if not as_json:
        _hr("第 1 步：办理逐题显示（设备 %s，每页 %d 字符）"
            % (req.reader, step1.width))
        print(f"核验结果：{step1.reason}（{step1.status.label}）")
        print(f"考场可见能力：{[r.label for r in step1.visible]}")
        print(f"本机已启用：{[r.label for r in step1.enabled]}")
        pk = step1.packet
        print(f"\n生成的答题包（{len(pk.pages)} 页）：")
        for p in pk.pages:
            print(f"  页{p.id}  第{p.question}题[{p.index}]  {p.text!r}"
                  f"  → 下一页题号 {p.next_question}")
        print("\n设备实际读到的片段（按页）：")
        for p in pk.pages:
            print("  " + _frag_line(f"页{p.id}", p.fragment()))
        print("\n跳到第二题时设备看到了什么：")
        print("  " + _frag_line("最初", pk.initial()))
        print("  " + _frag_line("按1次下一页", pk.after_next(1)))
        print("  " + _frag_line("按2次下一页", pk.after_next(2)))

    # ---- Step 2: optionally add timer --------------------------------- #
    if req.second_right is not None and req.second_reader is not None:
        if kind is IssuerKind.SINGLE_USE:
            cred2 = issuer.issue(SingleUseIssuanceRequest(
                alias=req.alias, room=req.room, right=req.second_right,
                reader=req.second_reader, item="AT",
            ))
        else:
            cred2 = cred  # same whole-session card
        step2 = desk.submit(
            session, presenter_id=req.second_reader,
            requested=[req.second_right], proofs=[cred2],
        )
        trace["steps"].append(step2.to_dict())
        if not as_json:
            _hr(f"第 2 步：加做计时提示（设备 {req.second_reader}）")
            print(f"核验结果：{step2.reason}（{step2.status.label}）")
            if step2.accepted:
                print(f"本步新增：{[r.label for r in step2.newly_enabled]}")
                print(f"整场累计启用：{[r.label for r in step2.enabled]}")
                if kind is IssuerKind.SINGLE_USE:
                    print("（逐项产品：第 2 步用的是另外一张、由发行席绑定到"
                          "计时设备的领用件；第 1 步设备并不知道计时能力的存在。）")
                else:
                    print("（整场产品：同一张匿名证再次使用；考场账本上的"
                          "整场能力组合本就对考场可见。）")

    # ---- Counterfactuals --------------------------------------------- #
    moved = desk.rerender(session=session, presenter_id="alternate")
    trace["relocated_width3"] = moved.to_dict()
    if not as_json:
        _hr("迁移对比：只换机型（每页 3 字符），不重验凭据")
        print(f"设备 alternate 每页 {moved.width} 字符：")
        for p in moved.pages:
            print(f"  页{p.id}  第{p.question}题[{p.index}]  {p.text!r}")
        print(f"第 1 题页数：{len(moved.pages_for_question(1))}；"
              f"第 2 题页数：{len(moved.pages_for_question(2))}")

    # Negative: present the previous exam's credential.
    other_desk, other_issuer, _, _ = build_desk(
        kind, proofs=proofs, presenters=presenters)
    other_sess = other_desk.start(req)
    if kind is IssuerKind.SINGLE_USE:
        old = other_issuer.issue(SingleUseIssuanceRequest(
            alias=req.alias, room=req.room, right=Right.QUESTION_VIEW,
            reader=req.reader, item="AX",
        ))
    else:
        from .model import ExamProof
        old = ExamProof(exam=proofs["old"], room=req.room, alias=req.alias)
    bad = other_desk.submit(other_sess, presenter_id=req.reader,
                            requested=[Right.QUESTION_VIEW], proofs=[old])
    trace["previous_session"] = bad.to_dict()
    if not as_json:
        _hr("反例：把本场证明换成上一场（练冬）")
        print(f"结果：{bad.status.label} — {bad.reason}")
        print("（恢复本场证明即可继续；无需两套证明并存。）")

    return trace


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "product", nargs="?", default="single",
        choices=["single", "anchor"],
        help="single = 逐项领用件（默认）；anchor = 整场匿名证",
    )
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)

    kind = IssuerKind.SINGLE_USE if args.product == "single" else IssuerKind.SESSION_ANCHOR
    trace = run(kind, as_json=args.json)
    if args.json:
        print(json.dumps(trace, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
