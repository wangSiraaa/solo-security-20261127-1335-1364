from __future__ import annotations

from dataclasses import dataclass, field
import re

from .codebook import Codebook
from .manual import Manual


@dataclass(frozen=True)
class MacroEdge:
    """一个符号对应的完整码条；积自动机会把它展开成多条逐格小边。"""

    source: str
    symbol: str
    target: str
    bits: str


@dataclass(frozen=True)
class Nfa:
    start: str
    finals: dict[str, str]
    bit_edges: dict[str, dict[str, frozenset[str]]]
    macro_edges: dict[tuple[str, str, str, str], MacroEdge]
    intermediate: frozenset[str]


@dataclass(frozen=True)
class Reading:
    """一份可重走的分格、走状态与盖章路径。"""

    symbols: list[str]
    segments: list[str]
    states: list[str]
    end_state: str
    action: str | None

    def to_dict(self) -> dict:
        return {
            "symbols": self.symbols,
            "segments": self.segments,
            "states": self.states,
            "end_state": self.end_state,
            "action": self.action,
        }


@dataclass(frozen=True)
class ConflictWitness:
    tape: str
    first: Reading
    second: Reading

    def to_dict(self) -> dict:
        return {
            "tape": self.tape,
            "readings": [self.first.to_dict(), self.second.to_dict()],
        }


@dataclass
class Evaluation:
    tape: str
    spellable: bool
    accepted: list[Reading] = field(default_factory=list)
    rejected: list[Reading] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    conflict: bool = False
    decision: str = "return"

    def to_dict(self) -> dict:
        return {
            "tape": self.tape,
            "spellable": self.spellable,
            "decision": self.decision,
            "conflict": self.conflict,
            "actions": self.actions,
            "accepted": [item.to_dict() for item in self.accepted],
            "rejected": [item.to_dict() for item in self.rejected],
        }


def build_nfa(codebook: Codebook, manual: Manual) -> Nfa:
    """在黑白格字母表上构造“版单 × 手册”的积 NFA。

    基本状态 ``(手册状态,)`` 位于码条边界；中间状态
    ``(手册状态, 符号, 下一状态, 已消费格数)`` 位于某个码条内部。每个中间状态
    都记住它属于哪条宏边，因此找到冲突后可以重建成逐符号分格路径。
    """
    unknown = manual.validate_symbols(codebook)
    if unknown:
        raise ValueError(f"手册引用了版单未提供的符号：{unknown}")

    bit_edges: dict[str, dict[str, set[str]]] = {}
    macro_edges: dict[tuple[str, str, str, str], MacroEdge] = {}
    intermediate: set[str] = set()

    def add_edge(source: str, bit: str, target: str) -> None:
        bit_edges.setdefault(source, {}).setdefault(bit, set()).add(target)

    for (source, symbol), targets in manual.transitions.items():
        bits = codebook.plates[symbol]
        for target in targets:
            macro = MacroEdge(source=source, symbol=symbol, target=target, bits=bits)
            macro_edges[(f"({source},)", symbol, f"({target},)", bits)] = macro
            current = f"({source},)"
            for index, bit in enumerate(bits):
                if index == len(bits) - 1:
                    nxt = f"({target},)"
                else:
                    nxt = f"({source},{symbol}->{target},{index + 1}/{len(bits)})"
                    intermediate.add(nxt)
                add_edge(current, bit, nxt)
                current = nxt

    finals = {f"({state},)": action for state, action in manual.finals.items()}
    frozen_edges = {
        source: {bit: frozenset(targets) for bit, targets in groups.items()}
        for source, groups in bit_edges.items()
    }
    return Nfa(
        start=f"({manual.start},)",
        finals=finals,
        bit_edges=frozen_edges,
        macro_edges=macro_edges,
        intermediate=frozenset(intermediate),
    )


def _move(nfa: Nfa, states: frozenset[str], bit: str) -> frozenset[str]:
    nxt: set[str] = set()
    for state in states:
        nxt.update(nfa.bit_edges.get(state, {}).get(bit, frozenset()))
    return frozenset(nxt)


def _conflict_actions(states: frozenset[str], nfa: Nfa) -> list[str] | None:
    # 终态状态名是“码条边界”的基本状态；只可能在完整码条结束处出现。
    actions = sorted(
        {
            nfa.finals[state]
            for state in states
            if state in nfa.finals and state not in nfa.intermediate
        }
    )
    return actions if len(actions) >= 2 else None


def _base_manual_state(state: str) -> str:
    return state[1:-2]


_INTERMEDIATE_RE = re.compile(r"^\((?P<source>.+),(?P<symbol>.+)->(?P<target>.+),(?P<step>\d+)/(?P<length>\d+)\)$")


def _intermediate_info(state: str) -> tuple[str, str, str, int, int]:
    match = _INTERMEDIATE_RE.match(state)
    if match is None:
        raise RuntimeError(f"内部错误：无法解析中间状态 {state!r}")
    return (
        match.group("source"),
        match.group("symbol"),
        match.group("target"),
        int(match.group("step")),
        int(match.group("length")),
    )


def _reconstruct_reading(
    nfa: Nfa,
    layers: list[frozenset[str]],
    tape: str,
    end_state: str,
) -> Reading:
    """沿 BFS 层反向取回一条具体 NFA 路径，再折叠成符号级读法。"""
    path = [end_state]
    current = end_state
    for position in range(len(tape), 0, -1):
        bit = tape[position - 1]
        predecessors = sorted(
            state
            for state in layers[position - 1]
            if current in nfa.bit_edges.get(state, {}).get(bit, frozenset())
        )
        if not predecessors:
            raise RuntimeError("内部错误：重建路径时找不到前驱")
        current = predecessors[0]
        path.append(current)
    path.reverse()

    symbols: list[str] = []
    segments: list[str] = []
    manual_states: list[str] = [_base_manual_state(path[0])]
    boundary = path[0]
    current_symbol = None
    current_target = None
    buffer: list[str] = []

    for bit, state in zip(tape, path[1:]):
        buffer.append(bit)
        if state in nfa.intermediate:
            _, current_symbol, current_target, _, _ = _intermediate_info(state)
            continue
        if current_symbol is None:
            # 长度为 1 的码条没有中间状态，直接从一个边界走到下一个边界。
            macro = next(
                edge
                for edge in nfa.macro_edges.values()
                if f"({edge.source},)" == boundary
                and f"({edge.target},)" == state
                and edge.bits == "".join(buffer)
            )
            current_symbol = macro.symbol
            current_target = macro.target
        if current_symbol is None or current_target is None:
            raise RuntimeError("内部错误：码条边界缺少对应宏边")
        symbols.append(current_symbol)
        segments.append("".join(buffer))
        manual_states.append(current_target)
        buffer = []
        boundary = state
        current_symbol = None
        current_target = None

    end = path[-1]
    return Reading(
        symbols=symbols,
        segments=segments,
        states=manual_states,
        end_state=_base_manual_state(end),
        action=nfa.finals.get(end),
    )


def find_shortest_conflict(codebook: Codebook, manual: Manual) -> ConflictWitness | None:
    """子集构造 + BFS：返回最短的、可由两种读法签不同动作的有限实带。

    状态数有限，所以即使手册含循环，搜索也一定终止；没有冲突时返回 ``None``。
    """
    nfa = build_nfa(codebook, manual)
    start = frozenset({nfa.start})
    parents: dict[frozenset[str], tuple[frozenset[str], str] | None] = {start: None}
    queue = [start]
    goal: frozenset[str] | None = None

    head = 0
    while head < len(queue):
        subset = queue[head]
        head += 1
        actions_here = _conflict_actions(subset, nfa)
        if actions_here is not None:
            goal = subset
            break
        for bit in ("0", "1"):
            nxt = _move(nfa, subset, bit)
            if not nxt or nxt in parents:
                continue
            parents[nxt] = (subset, bit)
            queue.append(nxt)

    if goal is None:
        return None

    chain: list[tuple[frozenset[str], str | None]] = []
    current = goal
    while parents[current] is not None:
        previous, bit = parents[current]
        chain.append((current, bit))
        current = previous
    chain.reverse()

    layers = [start]
    tape = []
    for subset, bit in chain:
        tape.append(bit or "")
        layers.append(subset)
    tape_text = "".join(tape)

    actions = _conflict_actions(goal, nfa) or []
    first_end = next(state for state in goal if nfa.finals.get(state) == actions[0])
    second_end = next(state for state in goal if nfa.finals.get(state) == actions[1])
    first = _reconstruct_reading(nfa, layers, tape_text, first_end)
    second = _reconstruct_reading(nfa, layers, tape_text, second_end)
    return ConflictWitness(tape=tape_text, first=first, second=second)


def evaluate_tape(
    tape: str,
    codebook: Codebook,
    manual: Manual,
    *,
    max_paths: int = 10_000,
) -> Evaluation:
    """复核一条陌生实带：能否拼出、每种分字走到哪里、可否盖章。"""
    normalized = "".join(tape.split())
    if any(ch not in "01" for ch in normalized):
        raise ValueError("实带只能包含 0、1 和用于排版的空白")

    unknown = manual.validate_symbols(codebook)
    if unknown:
        raise ValueError(f"手册引用了版单未提供的符号：{unknown}")

    if not normalized:
        segmentations: list[list[str]] = [[]]
    else:
        segmentations = codebook.segmentations(normalized)

    accepted: list[Reading] = []
    rejected: list[Reading] = []
    seen_paths: set[tuple[tuple[str, ...], tuple[str, ...]]] = set()
    path_count = 0

    for symbols in segmentations:
        # 同一种分字在不确定手册中也可能有多条状态路径；逐符号枚举具体路径。
        # 保留断在半路上的前缀，柜员才能看到第几个符号之后无路可走。
        paths: list[list[str]] = [[manual.start]]
        dead_paths: list[list[str]] = []
        for symbol in symbols:
            extended: list[list[str]] = []
            for prefix in paths:
                successors = manual.transitions.get((prefix[-1], symbol), frozenset())
                if not successors:
                    dead_paths.append(prefix)
                for nxt in successors:
                    extended.append([*prefix, nxt])
            paths = extended
            path_count += len(paths)
            if path_count > max_paths:
                raise ValueError(f"状态路径超过上限 {max_paths}；请缩小来带或调整手册后再验")
        if not symbols:
            paths = [[manual.start]]

        for state_path in paths:
            key = (tuple(symbols), tuple(state_path))
            if key in seen_paths:
                continue
            seen_paths.add(key)
            end = state_path[-1]
            reading = Reading(
                symbols=symbols,
                segments=[codebook.plates[symbol] for symbol in symbols],
                states=state_path,
                end_state=end,
                action=manual.finals.get(end),
            )
            if reading.action is None:
                rejected.append(reading)
            else:
                accepted.append(reading)

        for dead_path in dead_paths:
            key = (tuple(symbols), tuple(dead_path))
            if key in seen_paths:
                continue
            seen_paths.add(key)
            rejected.append(
                Reading(
                    symbols=symbols,
                    segments=[codebook.plates[symbol] for symbol in symbols],
                    states=dead_path,
                    end_state="∅",
                    action=None,
                )
            )

    # 相同终态和分字不应重复；segmentations 本身是枚举，NFA 多路径按终态集合汇总。
    accepted.sort(key=lambda item: (item.symbols, item.end_state))
    rejected.sort(key=lambda item: (item.symbols, item.end_state))
    actions = sorted({item.action for item in accepted if item.action is not None})
    conflict = len(actions) >= 2
    if conflict:
        decision = "conflict"
    elif actions:
        decision = "issue"
    elif not segmentations:
        decision = "unspellable"
    else:
        decision = "no_accepted_reading"
    return Evaluation(
        tape=normalized,
        spellable=bool(segmentations),
        accepted=accepted,
        rejected=rejected,
        actions=actions,
        conflict=conflict,
        decision=decision,
    )
