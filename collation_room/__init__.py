"""无字缝校勘带：变长码版单、有限状态手册与离线验柜。

术语对应：

- 版单 ``Codebook``：符号 -> 非空 0/1 码条，印带时首尾相接且不写字界；
- 手册 ``Manual``：允许有循环和不确定性的有限自动机，收尾状态各对应一种动作；
- 读法：一条实带的完整分字，且手册从起点消费该符号序列后停在收尾状态；
- 冲突：同一有限实带存在两个读法，收尾动作不同。
"""

from .archive import Archive, CabinetRecord, Receipt
from .codebook import Codebook
from .errors import CollationError, ConflictDetected, FormatError, UnknownRecordError
from .manual import Manual
from .product import ConflictWitness, Reading, build_nfa, evaluate_tape, find_shortest_conflict

__all__ = [
    "Archive",
    "CabinetRecord",
    "Codebook",
    "CollationError",
    "ConflictDetected",
    "ConflictWitness",
    "FormatError",
    "Manual",
    "Reading",
    "Receipt",
    "UnknownRecordError",
    "build_nfa",
    "evaluate_tape",
    "find_shortest_conflict",
]

__version__ = "1.0.0"
