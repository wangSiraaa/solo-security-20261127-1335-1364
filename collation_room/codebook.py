from __future__ import annotations

from dataclasses import dataclass

from .errors import FormatError

_BIT_ALIASES = {
    "0": "0",
    "1": "1",
    ".": "0",
    "□": "0",
    "白": "0",
    "#": "1",
    "■": "1",
    "黑": "1",
}


def normalize_bits(raw: str) -> str:
    """把白/黑等写法规范化为连续的 ``0`` / ``1``；空白只用于排版，不占码条。"""
    if not isinstance(raw, str):
        raise FormatError("码条必须是字符串")
    chars = []
    for ch in "".join(raw.split()):
        if ch not in _BIT_ALIASES:
            raise FormatError(f"码条含非法格值 {ch!r}；只允许 0/1、白/黑、□/■、./#")
        chars.append(_BIT_ALIASES[ch])
    return "".join(chars)


@dataclass(frozen=True)
class Codebook:
    """一份实际锁版用的版单；同号替代字模应作为另一个版单版本存档。"""

    name: str
    plates: dict[str, str]
    description: str = ""

    @classmethod
    def from_dict(cls, raw: dict) -> "Codebook":
        if not isinstance(raw, dict):
            raise FormatError("版单必须是 JSON 对象")
        name = raw.get("name")
        if not isinstance(name, str) or not name:
            raise FormatError("版单缺少非空 name")

        raw_plates = raw.get("plates")
        if not isinstance(raw_plates, dict) or not raw_plates:
            raise FormatError("版单 plates 必须是非空对象")

        plates: dict[str, str] = {}
        for symbol, value in raw_plates.items():
            if not isinstance(symbol, str) or not symbol:
                raise FormatError("符号名必须是非空字符串")
            if isinstance(value, dict):
                value = value.get("bits", "")
            bits = normalize_bits(value)
            if not bits:
                raise FormatError(f"符号 {symbol!r} 的码条为空；零前进格无法锁版")
            plates[symbol] = bits

        return cls(name=name, plates=dict(sorted(plates.items())), description=str(raw.get("description", "")))

    @classmethod
    def from_mapping(cls, name: str, plates: dict[str, str], description: str = "") -> "Codebook":
        return cls.from_dict({"name": name, "plates": plates, "description": description})

    def to_dict(self) -> dict:
        return {"name": self.name, "description": self.description, "plates": dict(self.plates)}

    def segmentations(self, tape: str) -> list[list[str]]:
        """返回实带所有完整分字；没有任何分字时返回空列表。"""
        paths: list[list[list[str]]] = [[[]]] + [[] for _ in tape]
        for pos in range(len(tape)):
            if not paths[pos]:
                continue
            for symbol, bits in self.plates.items():
                end = pos + len(bits)
                if end <= len(tape) and tape[pos:end] == bits:
                    paths[end].extend([[*prefix, symbol] for prefix in paths[pos]])
        return paths[len(tape)]

    def spell(self, symbols: list[str]) -> str:
        """按送印顺序把符号码条首尾紧接。"""
        try:
            return "".join(self.plates[symbol] for symbol in symbols)
        except KeyError as exc:
            raise FormatError(f"版单 {self.name!r} 中没有符号 {exc.args[0]!r}") from exc

    @property
    def duplicate_codewords(self) -> list[str]:
        seen: dict[str, str] = {}
        duplicates = []
        for symbol, bits in self.plates.items():
            if bits in seen:
                duplicates.append(f"{seen[bits]}={symbol}={bits}")
            else:
                seen[bits] = symbol
        return duplicates
