"""Print-destination audit for the dual-slot museum terminal (post-change).

This module models the *changed* print-dispatch flow requested in the ticket:

* An approved package may carry a **virtual dispatch table** ("routing graph")
  that takes effect only once that exact generation has actually booted
  successfully.  A graph that has merely been written or switched to a trial
  slot is *not yet in force* and must not be honored.
* The graph has exactly one entry button, ``SEND``.  It fans copies out to
  queues.  A queue either splits to several successors or branches on the
  parity of the copy count; leaves are **named local simulated paper trays**.
* For a copy already sent, the original count travels along every path.
  A split hands the *original* count to both sides.  Every reachable terminal
  prints exactly **one stub** per receipt (stubbing is idempotent per
  job/tray), so a single copy that reaches a tray cannot inflate the tray.
* If the reachable process of one job revisits a node (a loop), the whole
  order is suspended and no paper is produced.
* Before a job is accepted the receptionist knows, per paper tray, which
  room holds it; which rooms a ticket kind is allowed to appear in; and one
  required signature room that the job must actually reach.  Only when
  **every** destination is approved *and* that signature room is among
  them may paper be deducted and an auditable receipt issued.  It is
  forbidden to dispatch to an unapproved tray and then quietly clear the
  counter records.

All ticket data here is fictional sample material.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .errors import StateError, VerificationError
from .security import canonical_json, sha256_bytes, sign_payload
from .store import Store, add_event, utc_now


# ---------------------------------------------------------------------------
# Routing graph schema and parsing
# ---------------------------------------------------------------------------

#: Entry button of every dispatch table.
ENTRY_BUTTON = "SEND"


def _safe_id(value: Any, label: str, seen: set) -> str:
    if not isinstance(value, str) or not value:
        raise VerificationError(f"{label} 必须是非空字符串: {value!r}")
    if value in seen:
        raise VerificationError(f"{label} 重复: {value!r}")
    seen.add(value)
    return value


def validate_dispatch_graph(raw: Any) -> Dict[str, Any]:
    """Validate a virtual dispatch table and return an internal spec dict.

    The returned dict:
        {
          "entry": "SEND",
          "nodes": {node_id: {"kind": "button|queue|split|tray|parity",
                              ...}},
        }

    Tray nodes carry ``room`` (which room holds the tray).  Parity nodes
    carry ``even`` / ``odd`` successor lists.  Split nodes carry ``succ``.
    The entry button carries a single ``succ`` list.
    """
    if not isinstance(raw, dict):
        raise VerificationError("虚拟转送表必须是 JSON 对象")

    entry = raw.get("buttons", {}).get(ENTRY_BUTTON)
    if not isinstance(entry, dict):
        raise VerificationError(f"虚拟转送表必须包含入口按钮 {ENTRY_BUTTON}")

    nodes: Dict[str, Dict[str, Any]] = {}
    ids: set = set()

    # Entry button.
    entry_id = _safe_id(entry.get("id", ENTRY_BUTTON), "按钮 id", ids)
    entry_succ = entry.get("to")
    if not isinstance(entry_succ, list) or not entry_succ:
        raise VerificationError(f"入口按钮 {ENTRY_BUTTON} 必须指向至少一个后继")
    nodes[entry_id] = {
        "kind": "button",
        "succ": [_safe_role_id(t) for t in entry_succ],
    }

    # Queues are declared in a flat list.  Each has a mode.
    queues = raw.get("queues")
    if not isinstance(queues, list):
        raise VerificationError("虚拟转送表必须包含 queues 列表")
    for q in queues:
        if not isinstance(q, dict):
            raise VerificationError("每个 queue 必须是对象")
        qid = _safe_id(q.get("id"), "queue id", ids)
        mode = q.get("mode")
        if mode == "split":
            succ = q.get("to")
            if not isinstance(succ, list) or not succ:
                raise VerificationError(f"分送队列 {qid} 必须至少有一个后继")
            nodes[qid] = {"kind": "split", "succ": [_safe_role_id(t) for t in succ], "room": q.get("room")}
        elif mode == "parity":
            even = q.get("even")
            odd = q.get("odd")
            if not isinstance(even, list) or not isinstance(odd, list) or not even or not odd:
                raise VerificationError(f"奇偶队列 {qid} 必须同时给出非空的 even 与 odd")
            nodes[qid] = {
                "kind": "parity",
                "even": [_safe_role_id(t) for t in even],
                "odd": [_safe_role_id(t) for t in odd],
                "room": q.get("room"),
            }
        else:
            raise VerificationError(f"未知的 queue mode={mode!r}（只支持 split / parity）")

    # Trays (named local simulated paper trays) carry the holding room.
    trays = raw.get("trays")
    if not isinstance(trays, list) or not trays:
        raise VerificationError("虚拟转送表必须声明至少一个 trays 末端")
    for t in trays:
        if not isinstance(t, dict):
            raise VerificationError("每个 tray 必须是对象")
        tid = _safe_id(t.get("id"), "tray id", ids)
        room = t.get("room")
        if not isinstance(room, str) or not room:
            raise VerificationError(f"tray {tid} 必须声明保管房间 room")
        nodes[tid] = {"kind": "tray", "room": room}

    # Every successor must resolve to a declared node; only trays may be leaves.
    for nid, node in nodes.items():
        succs: List[str] = []
        if node["kind"] in ("button", "split"):
            succs = node["succ"]
        elif node["kind"] == "parity":
            succs = node["even"] + node["odd"]
        for target in succs:
            if target not in nodes:
                raise VerificationError(f"节点 {nid} 指向未声明的后继 {target!r}")
        if node["kind"] in ("button", "queue", "split", "parity") and not succs:
            raise VerificationError(f"非末端节点 {nid} 没有后继")
        for target in succs:
            if nodes[target]["kind"] == "tray":
                continue
            # non-tray successors of buttons/queues/splits/parity are allowed
            if nodes[target]["kind"] == "button":
                raise VerificationError(f"末端之外不允许回到按钮 {target!r}")

    # A parity queue may only branch on copies; it must not be the entry.
    if nodes[entry_id]["kind"] != "button":
        raise VerificationError("入口必须是按钮")

    return {"entry": entry_id, "nodes": nodes}


def _safe_role_id(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise VerificationError(f"后继引用必须是非空字符串: {value!r}")
    return value


def dispatch_graph_digest(raw: Dict[str, Any]) -> str:
    """Stable digest of the declared routing graph, used to keep evidence honest."""
    return sha256_bytes(canonical_json(raw))


# ---------------------------------------------------------------------------
# Pure simulation of the dispatch table
# ---------------------------------------------------------------------------


@dataclass
class ReachabilityResult:
    trays: List[str] = field(default_factory=list)
    stub_count: int = 0
    loop: bool = False
    loop_node: Optional[str] = None


def simulate_dispatch(graph: Dict[str, Any], count: int) -> ReachabilityResult:
    """Walk the dispatch table for a job with ``count`` copies.

    * The original count is propagated unchanged; a split hands it to both
      sides and a parity queue selects its branch by ``count % 2``.
    * Each reachable tray receives exactly one stub (idempotent per job), so
      whatever the branching shape, ``stub_count`` equals the number of
      reachable trays.
    * A node revisited **on the current path** is a reachable cycle, which
      suspends the whole order: no trays, no stubs, ``loop=True``.

    The DFS is coloured (white/grey/black) and memoized per node.  Since the
    parity of a job's count is constant across its whole walk, a node need
    only be explored once, so even exponentially fanning graphs stay linear.
    """
    if count < 0:
        raise StateError("份数不能为负")
    nodes = graph["nodes"]
    parity = count % 2

    WHITE, GREY, BLACK = 0, 1, 2
    color: Dict[str, int] = {nid: WHITE for nid in nodes}
    trays: List[str] = []

    def successors(node_id: str) -> List[str]:
        node = nodes[node_id]
        if node["kind"] in ("button", "split"):
            return list(node["succ"])
        if node["kind"] == "parity":
            return list(node["even"] if parity == 0 else node["odd"])
        return []

    loop_node: Optional[str] = None

    def dfs(node_id: str) -> bool:
        nonlocal loop_node
        node = nodes[node_id]
        if node["kind"] == "tray":
            # Idempotent stub: record the tray at most once per job.
            if color[node_id] != BLACK:
                trays.append(node_id)
                color[node_id] = BLACK
            return False
        if color[node_id] == GREY:
            loop_node = node_id
            return True
        if color[node_id] == BLACK:
            return False
        color[node_id] = GREY
        for target in successors(node_id):
            if dfs(target):
                return True
        color[node_id] = BLACK
        return False

    if dfs(graph["entry"]):
        return ReachabilityResult(trays=[], stub_count=0, loop=True, loop_node=loop_node)

    return ReachabilityResult(trays=sorted(trays), stub_count=len(trays), loop=False)


# ---------------------------------------------------------------------------
# Reception desk knowledge: tray->room, permitted rooms per ticket kind,
# and the one required signature room.
# ---------------------------------------------------------------------------

#: Which rooms each ticket kind is allowed to appear in.  Fictional sample
#: policy; the ticket kind is an opaque label such as ``BLUE-6``.
DEFAULT_TICKET_POLICY: Dict[str, List[str]] = {
    "BLUE-6": ["signing-room"],
    "BLUE-6-OUTSOURCED": ["signing-room"],
    "GENERIC": ["signing-room", "back-office", "reading-room", "outsource"],
}


def default_desk_config() -> Dict[str, Any]:
    """Reception knowledge seeded at init; fictional, in-memory only."""
    return {
        "ticket_rooms": {k: list(v) for k, v in DEFAULT_TICKET_POLICY.items()},
        "required_signature_room": "signing-room",
        "paper_drawers": {},  # populated lazily on first accepted job
        "note": "虚构样例：接待员按房间核对落点与签领点；纸盒为本地模拟纸盒。",
    }


def _tray_rooms(graph: Dict[str, Any]) -> Dict[str, str]:
    """Map tray id -> holding room from the dispatch table's tray declarations."""
    return {
        nid: node["room"]
        for nid, node in graph["nodes"].items()
        if node["kind"] == "tray"
    }


def _paper_drawer(state: Dict[str, Any], tray_id: str) -> Dict[str, Any]:
    desk = state.setdefault("print_desk", default_desk_config())
    drawers = desk.setdefault("paper_drawers", {})
    return drawers.setdefault(tray_id, {"sheets": 100, "last_count": 0})


# ---------------------------------------------------------------------------
# Activation: a dispatch table only takes effect after a real successful boot
# ---------------------------------------------------------------------------


def activate_dispatch(
    store: Store,
    state: Dict[str, Any],
    machine_id: str,
    *,
    order_id: Optional[str] = None,
    generation: Optional[int] = None,
    slot: Optional[str] = None,
    booted_now: bool = False,
    receipts: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """Make the approved dispatch table of ``generation`` the in-force one.

    Refuses unless the generation has booted at least once because the
    caller just recorded a successful boot **now** (``booted_now``) or a
    concrete signed success receipt is supplied.  A merely-written or
    trial-switched table is therefore never honored early.
    """
    if not booted_now:
        good = [
            r
            for r in (receipts or [])
            if r.get("result") == "pass"
            and (generation is None or r.get("generation") == generation)
            and (slot is None or r.get("slot") == slot)
        ]
        if not good:
            raise StateError(
                f"{machine_id} 第 {generation} 代转送表尚未成功启动过，不能提前背书"
            )
        if generation is None:
            generation = good[0].get("generation")
        if slot is None:
            slot = good[0].get("slot")

    ledger = state.setdefault("dispatch_ledger", {"active": {}, "history": []})
    raw = state.get("approved_dispatch_graphs", {}).get(str(generation))
    if raw is None:
        # Nothing approved for this generation: clear any in-force table so a
        # later rollback to a different generation cannot keep using it.
        if machine_id in ledger["active"]:
            old = ledger["active"].pop(machine_id)
            ledger["history"].append(
                {"machine": machine_id, "generation": generation, "deactivated": old.get("generation"),
                 "at": utc_now(), "shift": int(state["clock"]["shift"])}
            )
            add_event(store, state, "dispatch_deactivated",
                      f"{machine_id} 回退到无转送表代次，原第 {old.get('generation')} 代转送表停止生效。",
                      machine_id=machine_id)
        return None

    graph = validate_dispatch_graph(raw)
    active = {
        "generation": int(generation),
        "slot": slot,
        "order_id": order_id,
        "graph": graph,
        "graph_raw": raw,
        "graph_digest": dispatch_graph_digest(raw),
        "activated_shift": int(state["clock"]["shift"]),
        "activated_at": utc_now(),
        "evidence": "成功启动后生效" if (booted_now or receipts) else "不得提前背书",
    }
    ledger["active"][machine_id] = active
    ledger["history"].append(
        {"machine": machine_id, "generation": int(generation), "activated": active["graph_digest"],
         "at": utc_now(), "shift": int(state["clock"]["shift"]), "evidence": active["evidence"]}
    )
    add_event(
        store,
        state,
        "dispatch_activated",
        f"{machine_id} 第 {generation} 代虚拟转送表已随成功启动生效（{active['graph_digest'][:16]}…）。",
        machine_id=machine_id,
        generation=int(generation),
        slot=slot,
        graph_digest=active["graph_digest"],
    )
    return active


def active_dispatch(state: Dict[str, Any], machine_id: str) -> Optional[Dict[str, Any]]:
    ledger = state.get("dispatch_ledger", {}).get("active", {})
    return ledger.get(machine_id)


# ---------------------------------------------------------------------------
# Job acceptance and the print-destination audit
# ---------------------------------------------------------------------------


def submit_print_job(
    store: Store,
    state: Dict[str, Any],
    request: Dict[str, Any],
    *,
    machine_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Receptionist submits a print job and the terminal audits destinations.

    The audit uses *only* the dispatch table actually in force on the
    machine (the one that booted successfully).  Every reachable tray must
    be a declared tray, its holding room must be permitted for the ticket
    kind, and the required signature room must be among the reachable rooms.
    Paper is deducted and a signed receipt is issued **only** on a clean pass.
    An unapproved dispatch is never followed by clearing the counter logs.
    """
    job_id = str(request.get("job_id") or "").strip()
    if not job_id:
        raise StateError("打印作业必须包含 job_id")
    jobs = state.setdefault("print_jobs", {})
    if job_id in jobs:
        raise StateError(f"打印作业 {job_id} 已存在，不能重复受理")

    mid = machine_id or request.get("machine")
    if not mid:
        raise StateError("打印作业必须指定受理机器 machine")
    machine = state["machines"].get(mid)
    if machine is None:
        raise StateError(f"未知机器号: {mid}")
    machine_state = machine.get("state", "")
    if machine_state in ("disabled_repair_required", "retired_stopped"):
        raise StateError(f"{mid} 当前未实际运行（{machine_state}），不能受理打印作业")
    if machine_state == "trial_awaiting_boot":
        raise StateError(f"{mid} 正切到试启槽等待开机；未经成功启动确认，不能打印")

    active = active_dispatch(state, mid)
    if active is None:
        raise StateError(f"{mid} 当前没有已随成功启动生效的虚拟转送表，不能打印")

    ticket_kind = str(request.get("ticket_kind") or "")
    desk = state.setdefault("print_desk", default_desk_config())
    permitted = desk.get("ticket_rooms", {}).get(ticket_kind)
    if not permitted:
        raise StateError(f"票种 {ticket_kind!r} 未获准出现在任何房间")
    required_room = desk.get("required_signature_room")
    if not required_room:
        raise StateError("接待配置缺少必达签领房间")

    try:
        count = int(request.get("count"))
    except (TypeError, ValueError):
        raise StateError("打印作业的 count 必须是整数")
    if count <= 0:
        raise StateError("打印作业的份数必须为正整数")

    graph = active["graph"]
    tray_rooms = _tray_rooms(graph)
    check = simulate_dispatch(graph, count)

    audit: Dict[str, Any] = {
        "job_id": job_id,
        "machine": mid,
        "ticket_kind": ticket_kind,
        "count": count,
        "graph_generation": active["generation"],
        "graph_digest": active["graph_digest"],
        "graph_was_activated_at_shift": active.get("activated_shift"),
        "required_signature_room": required_room,
        "permitted_rooms": list(permitted),
        "reachable_trays": list(check.trays),
        "tray_rooms": {t: tray_rooms.get(t) for t in check.trays},
        "loop": check.loop,
        "loop_node": check.loop_node,
    }

    def _finish(outcome: str, reason: str, passed: bool) -> Dict[str, Any]:
        audit["outcome"] = outcome
        audit["passed"] = passed
        audit["reason"] = reason
        audit["at"] = utc_now()
        audit["shift"] = int(state["clock"]["shift"])
        jobs[job_id] = audit
        # An auditable record is kept even for rejections; nothing is cleared.
        add_event(
            store,
            state,
            "print_" + outcome,
            f"打印作业 {job_id}（{ticket_kind} {count} 份）：{reason}",
            machine_id=mid,
            job_id=job_id,
            outcome=outcome,
            passed=passed,
            reachable_trays=list(check.trays),
        )
        store.save(state)
        return audit

    if check.loop:
        return _finish(
            "suspended_loop",
            f"可送达过程出现循环（节点 {check.loop_node}），整单挂起，不出纸。",
            False,
        )

    if not check.trays:
        return _finish("rejected_no_destination", "没有任何可送达的纸盒，整单挂起。", False)

    unapproved = [
        t for t in check.trays if tray_rooms.get(t) not in permitted
    ]
    audit["unapproved_trays"] = [
        {"tray": t, "room": tray_rooms.get(t)} for t in unapproved
    ]
    if unapproved:
        return _finish(
            "rejected_unapproved_room",
            "存在落点房间未获准："
            + ", ".join(f"{t}∈{tray_rooms.get(t)}" for t in unapproved)
            + "；拒绝并保留柜面记录，不清账。",
            False,
        )

    reachable_rooms = {tray_rooms.get(t) for t in check.trays}
    if required_room not in reachable_rooms:
        return _finish(
            "rejected_no_signature",
            f"三处必达签领点 {required_room} 未出现在实际落点：{sorted(reachable_rooms)}；不扣纸。",
            False,
        )

    # Clean pass: check every reachable tray has paper *before* deducting, so
    # a short tray suspends the whole order without partially decrementing
    # other drawers.
    for tray in check.trays:
        if _paper_drawer(state, tray).get("sheets", 0) < 1:
            return _finish(
                "rejected_paper_short",
                f"纸盒 {tray} 余纸不足，整单挂起。",
                False,
            )
    deductions: Dict[str, int] = {}
    for tray in check.trays:
        drawer = _paper_drawer(state, tray)
        drawer["sheets"] -= 1
        drawer["last_count"] = count
        deductions[tray] = 1

    receipt_no = int(state.get("next_print_receipt_seq", 1))
    state["next_print_receipt_seq"] = receipt_no + 1
    receipt = {
        "receipt_id": f"PR-{receipt_no:04d}",
        "schema": "museum-print-receipt/v1",
        "job_id": job_id,
        "machine": mid,
        "ticket_kind": ticket_kind,
        "count": count,
        "graph_generation": active["generation"],
        "graph_digest": active["graph_digest"],
        "reachable_trays": list(check.trays),
        "tray_rooms": {t: tray_rooms.get(t) for t in check.trays},
        "stub_count": check.stub_count,
        "required_signature_room": required_room,
        "signature_room_hit": required_room in reachable_rooms,
        "deductions": deductions,
        "shift": int(state["clock"]["shift"]),
        "at": utc_now(),
    }
    receipt["signature"] = sign_payload(machine["device_secret"], receipt)
    state.setdefault("print_receipts", []).append(receipt)
    audit["receipt_id"] = receipt["receipt_id"]
    return _finish(
        "printed",
        f"全部落点均获准且命中签领点 {required_room}；每盒出 1 存根，已扣纸并出具收条 {receipt['receipt_id']}。",
        True,
    )


# ---------------------------------------------------------------------------
# Operations-review: show which landing decided a settlement, from the
# operator-imported table and a job.
# ---------------------------------------------------------------------------


def review_cutover(store: Store, state: Dict[str, Any], machine_id: str) -> Dict[str, Any]:
    """Reconstruct the affecting landing for settlement from the log."""
    ledger = state.get("dispatch_ledger", {})
    active = ledger.get("active", {}).get(machine_id)
    return {
        "machine": machine_id,
        "active_graph_generation": active["generation"] if active else None,
        "active_graph_digest": active["graph_digest"] if active else None,
        "history": [h for h in ledger.get("history", []) if h.get("machine") == machine_id],
    }


def explain_affecting_landing(state: Dict[str, Any], job_id: str) -> Dict[str, Any]:
    """From a stored job, find the one landing that decided its settlement."""
    job = state.get("print_jobs", {}).get(job_id)
    if not job:
        raise StateError(f"未知打印作业: {job_id}")
    decisive: Optional[Dict[str, Any]] = None
    if job.get("unapproved_trays"):
        decisive = {"kind": "unapproved", **job["unapproved_trays"][0]}
    elif job.get("outcome") == "rejected_no_signature":
        decisive = {"kind": "missing_signature", "room": job.get("required_signature_room")}
    elif job.get("outcome") == "rejected_no_destination":
        decisive = {"kind": "no_destination"}
    elif job.get("outcome") == "suspended_loop":
        decisive = {"kind": "loop", "node": job.get("loop_node")}
    elif job.get("outcome") == "printed":
        for tray, room in (job.get("tray_rooms") or {}).items():
            if room == job.get("required_signature_room"):
                decisive = {"kind": "signature_hit", "tray": tray, "room": room}
                break
    return {
        "job_id": job_id,
        "outcome": job.get("outcome"),
        "passed": job.get("passed"),
        "count": job.get("count"),
        "ticket_kind": job.get("ticket_kind"),
        "reachable_trays": job.get("reachable_trays"),
        "decisive_landing": decisive,
        "reason": job.get("reason"),
    }


def audit_against_table(
    state: Dict[str, Any], request: Dict[str, Any], raw_graph: Dict[str, Any]
) -> Dict[str, Any]:
    """Audit a job against an explicitly supplied (possibly imported) table.

    Used by operations review to reason about a table an operator imported
    from the change, alongside a job — without ever mutating state or
    pretending the imported table is already in force.
    """
    graph = validate_dispatch_graph(raw_graph)
    trays = _tray_rooms(graph)
    desk = state.get("print_desk", default_desk_config())
    ticket_kind = str(request.get("ticket_kind") or "")
    permitted = desk.get("ticket_rooms", {}).get(ticket_kind)
    if not permitted:
        raise StateError(f"票种 {ticket_kind!r} 未获准出现在任何房间")
    required_room = desk.get("required_signature_room")
    count = int(request.get("count"))
    if count <= 0:
        raise StateError("打印作业的份数必须为正整数")
    check = simulate_dispatch(graph, count)
    if check.loop:
        return {"outcome": "suspended_loop", "loop_node": check.loop_node,
                "reachable_trays": [], "decisive_landing": {"kind": "loop", "node": check.loop_node}}
    unapproved = [{"tray": t, "room": trays.get(t)} for t in check.trays if trays.get(t) not in permitted]
    reachable_rooms = {trays.get(t) for t in check.trays}
    if unapproved:
        return {"outcome": "rejected_unapproved_room", "reachable_trays": check.trays,
                "unapproved_trays": unapproved,
                "decisive_landing": {"kind": "unapproved", **unapproved[0]}}
    if not check.trays:
        return {"outcome": "rejected_no_destination", "reachable_trays": [],
                "decisive_landing": {"kind": "no_destination"}}
    if required_room not in reachable_rooms:
        return {"outcome": "rejected_no_signature", "reachable_trays": check.trays,
                "decisive_landing": {"kind": "missing_signature", "room": required_room}}
    return {"outcome": "would_print", "reachable_trays": check.trays,
            "decisive_landing": {"kind": "signature_hit",
                                 "room": required_room,
                                 "tray": next(t for t in check.trays if trays.get(t) == required_room)}}


def cutover_review(
    store: Store,
    state: Dict[str, Any],
    machine_id: str,
    *,
    imported_graph: Optional[Dict[str, Any]] = None,
    job_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Operate-role review: old cutover log + imported table + job.

    Reconstructs why a settlement was decided from the log.  When an
    operator-imported table and/or a stored job are supplied, it audits the
    job against that table and reports the single *affecting landing* —
    the destination that decided pass/fail — together with the in-force
    table that must have actually booted.
    """
    review = review_cutover(store, state, machine_id)
    if job_id is not None:
        review["job"] = explain_affecting_landing(state, job_id)
    if imported_graph is not None:
        review["imported_graph_digest"] = dispatch_graph_digest(imported_graph)
        if job_id is not None:
            job = state.get("print_jobs", {}).get(job_id)
            if not job:
                raise StateError(f"未知打印作业: {job_id}")
            request = {"ticket_kind": job.get("ticket_kind"), "count": job.get("count")}
            review["imported_audit"] = audit_against_table(state, request, imported_graph)
    return review


__all__ = [
    "ENTRY_BUTTON",
    "ReachabilityResult",
    "validate_dispatch_graph",
    "dispatch_graph_digest",
    "simulate_dispatch",
    "default_desk_config",
    "activate_dispatch",
    "active_dispatch",
    "submit_print_job",
    "review_cutover",
    "explain_affecting_landing",
    "audit_against_table",
    "cutover_review",
]
