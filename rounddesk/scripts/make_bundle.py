#!/usr/bin/env python3
"""把演示产物裁剪成可交给外部观察员的公开交付包。

严格排除：
  * 发布处私钥 secret.key、公告席私钥 desk-secret.key；
  * 稿库正文（bodies/，权限 0600）、公告席收件箱 inbox/；
  * 任何工作态临时文件。

保留：核验钥、签名令牌、正式/预览/公告席哈希链日志、轮次清单、
地点枚举、独立验证器与查看器源码。
"""
from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "deliverables"
BUNDLE = ROOT / "bundle"

COPY_FILES = {
    SRC / "summary.json": BUNDLE / "summary.json",
}
COPY_TREES = [
    (SRC / "tokens", BUNDLE / "tokens"),
]
# 机构目录里只带这些公开件，私钥与正文目录一律不带。
OFFICE_PUBLIC = ("office.json", "verify.key", "events.log",
                 "events-preview.log", "rounds", "groups")
DESK_PUBLIC = ("desk.json", "desk-verify.key", "desk-events.log",
               "locations.json", "announcements", "trust")

def _copy_tree(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst)


def _copy_office_globals(strategy: str) -> None:
    src = SRC / f"office-{strategy}"
    dst = BUNDLE / f"office-{strategy}"
    for name in OFFICE_PUBLIC:
        s = src / name
        if not s.exists():
            continue
        d = dst / name
        if s.is_dir():
            _copy_tree(s, d)
        else:
            d.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(s, d)


def main() -> int:
    if BUNDLE.exists():
        shutil.rmtree(BUNDLE)
    BUNDLE.mkdir(parents=True)
    for src, dst in COPY_FILES.items():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    for src, dst in COPY_TREES:
        _copy_tree(src, dst)
    for strategy in ("item", "group"):
        _copy_office_globals(strategy)
        desk_src = SRC / f"desk-{strategy}"
        desk_dst = BUNDLE / f"desk-{strategy}"
        _copy_tree(desk_src, desk_dst)
        # 收件箱、授权工作目录与公告席私钥不公开。
        for forbidden in (desk_dst / "inbox", desk_dst / "grants",
                          desk_dst / "desk-secret.key"):
            if forbidden.is_dir():
                shutil.rmtree(forbidden)
            elif forbidden.exists():
                forbidden.unlink()
    # 交付验证器与库源码（纯标准库）。
    shutil.copy2(ROOT / "verify_standalone.py",
                 BUNDLE / "verify_standalone.py")
    _copy_tree(ROOT / "rdlib", BUNDLE / "rdlib")
    # 安全自检：包内不得出现任何私钥/正文。
    leaked = []
    for path in BUNDLE.rglob("*"):
        if path.is_file() and (
                path.name in ("secret.key", "desk-secret.key")
                or path.parent.name in ("bodies", "inbox")):
            leaked.append(str(path.relative_to(BUNDLE)))
    if leaked:
        raise SystemExit(f"公开包混入私钥/正文: {leaked}")
    # 生成全包 SHA-256 清单。
    lines = []
    for path in sorted(BUNDLE.rglob("*")):
        if path.is_file() and path.name != "SHA256SUMS":
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            lines.append(f"{digest}  {path.relative_to(BUNDLE)}")
    (BUNDLE / "SHA256SUMS").write_text("\n".join(lines) + "\n",
                                       encoding="utf-8")
    print(f"公开交付包: {BUNDLE}")
    print(f"文件数: {len(lines) + 1}；私钥/正文泄漏检查: 0")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
