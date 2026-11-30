from __future__ import annotations

from dataclasses import dataclass

from .errors import FormatError


def _state(value) -> str:
    if value is None or isinstance(value, bool):
        raise FormatError("状态名不能为 null 或布尔值")
    return str(value)


@dataclass(frozen=True)
class Manual:
    """当季办件手册：一个以版单符号为输入字母表的有限自动机。

    自动机允许转移不确定，也允许绕回。每个收尾状态映射到一个动作；同一个动作
    可以由多个收尾状态签发。
    """

    name: str
    start: str
    transitions: dict[tuple[str, str], frozenset[str]]
    finals: dict[str, str]
    description: str = ""

    @classmethod
    def from_dict(cls, raw: dict) -> "Manual":
        if not isinstance(raw, dict):
            raise FormatError("手册必须是 JSON 对象")
        name = raw.get("name")
        if not isinstance(name, str) or not name:
            raise FormatError("手册缺少非空 name")
        if "start" not in raw:
            raise FormatError("手册缺少 start")
        start = _state(raw["start"])

        raw_finals = raw.get("finals", [])
        finals: dict[str, str] = {}
        if isinstance(raw_finals, dict):
            iterator = raw_finals.items()
        elif isinstance(raw_finals, list):
            iterator = (
                (item.get("state"), item.get("action")) if isinstance(item, dict) else (None, None)
                for item in raw_finals
            )
        else:
            raise FormatError("手册 finals 必须是对象或数组")
        for state, action in iterator:
            if state is None or not isinstance(action, str) or not action:
                raise FormatError("每个收尾项都必须有状态和非空动作")
            state_text = _state(state)
            if state_text in finals:
                raise FormatError(f"收尾状态 {state_text!r} 被指定了多个动作")
            finals[state_text] = action

        transitions: dict[tuple[str, str], set[str]] = {}
        raw_transitions = raw.get("transitions", [])
        if isinstance(raw_transitions, dict):
            if any(not isinstance(group, dict) for group in raw_transitions.values()):
                raise FormatError("字典式 transitions 必须形如 {起点: {符号: [终点]}}")
            groups = [
                {"from": source, "symbol": symbol, "to": targets}
                for source, group in raw_transitions.items()
                for symbol, targets in group.items()
            ]
        elif isinstance(raw_transitions, list):
            groups = raw_transitions
        else:
            raise FormatError("手册 transitions 必须是数组或对象")

        for item in groups:
            if not isinstance(item, dict) or "from" not in item or "to" not in item:
                raise FormatError("每条转移必须包含 from、symbol/read 和 to")
            symbol = item.get("symbol", item.get("read"))
            if not isinstance(symbol, str) or not symbol:
                raise FormatError("转移符号必须是非空字符串；本系统不使用空转移")
            target = item["to"]
            targets = target if isinstance(target, list) else [target]
            key = (_state(item["from"]), symbol)
            transitions.setdefault(key, set()).update(_state(value) for value in targets)

        states = {start}
        for (source, _), targets in transitions.items():
            states.add(source)
            states.update(targets)
        unknown_final_states = sorted(set(finals) - states)
        if unknown_final_states:
            raise FormatError(f"收尾状态未出现在状态集合中：{unknown_final_states}")

        frozen = {key: frozenset(value) for key, value in sorted(transitions.items())}
        return cls(
            name=name,
            start=start,
            transitions=frozen,
            finals=dict(sorted(finals.items())),
            description=str(raw.get("description", "")),
        )

    def to_dict(self) -> dict:
        grouped: dict[str, dict[str, list[str]]] = {}
        for (source, symbol), targets in self.transitions.items():
            grouped.setdefault(source, {})[symbol] = sorted(targets)
        return {
            "name": self.name,
            "description": self.description,
            "start": self.start,
            "finals": [{"state": state, "action": action} for state, action in self.finals.items()],
            "transitions": [
                {"from": source, "symbol": symbol, "to": targets}
                for source, group in sorted(grouped.items())
                for symbol, targets in sorted(group.items())
            ],
        }

    def end_states(self, symbols: list[str]) -> frozenset[str]:
        """从起点消费整条符号序列后可停到的状态集合。"""
        current = frozenset({self.start})
        for symbol in symbols:
            nxt: set[str] = set()
            for state in current:
                nxt.update(self.transitions.get((state, symbol), frozenset()))
            current = frozenset(nxt)
            if not current:
                break
        return current

    def validate_symbols(self, codebook: Codebook) -> list[str]:
        """返回手册引用但版单未提供的符号。"""
        known = set(codebook.plates)
        return sorted({symbol for (_, symbol) in self.transitions if symbol not in known})
