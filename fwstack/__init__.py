"""fwstack：完全离线的固件栈检查与装板工具（仅依赖 Python 标准库）。"""
from .analyzer import analyze
from .deliver import build_config, load_config, save_config, verify_fingerprints
from .interpreter import ReplayError, replay
from .parser import parse_board_file, parse_program_file
from .relocate import (
    Claim,
    RelocationError,
    RelocationTicket,
    Relocator,
    RuntimeState,
    build_ticket,
    free_slot_map,
    load_ticket,
    render_slot_map,
    save_ticket,
)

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
    "Claim",
    "RelocationError",
    "RelocationTicket",
    "Relocator",
    "RuntimeState",
    "build_ticket",
    "free_slot_map",
    "load_ticket",
    "render_slot_map",
    "save_ticket",
]
