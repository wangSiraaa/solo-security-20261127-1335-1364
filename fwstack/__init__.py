"""fwstack：完全离线的固件栈检查与装板工具（仅依赖 Python 标准库）。"""
from .analyzer import analyze
from .calib import (
    CalibItem,
    CalibTable,
    CalibrationCard,
    DoubleBuffer,
    Recipient,
    ReadCertificate,
    WritePhase,
    WritePlan,
    boundary_windows,
    build_default_scenario,
    card_from_scenario,
    pair_is_verified,
    read_double_buffer,
    read_single_table,
    release_card,
)
from .deliver import build_config, load_config, save_config, verify_fingerprints
from .interpreter import ReplayError, replay
from .parser import parse_board_file, parse_program_file

__all__ = [
    "analyze",
    "build_config",
    "load_config",
    "save_config",
    "verify_fingerprints",
    "replay",
    "ReplayError",
    "parse_board_file",
    "parse_program_file",
    "CalibItem",
    "CalibTable",
    "CalibrationCard",
    "DoubleBuffer",
    "Recipient",
    "ReadCertificate",
    "WritePhase",
    "WritePlan",
    "boundary_windows",
    "build_default_scenario",
    "card_from_scenario",
    "pair_is_verified",
    "read_double_buffer",
    "read_single_table",
    "release_card",
]
