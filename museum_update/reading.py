"""读档域：一份源底片、两阅览室、具名可断开许可与可读材料边界。

术语对照（题面隐喻 -> 本模拟实现）：

- 底片 / 馆内读档字节 -> 一份捐赠包（donation）里的若干材料文件；
- 阅览室（甲馆/乙馆）-> ``libraries`` 里的具名受托方；
- 第六代终端 -> ``machines`` 里的模拟设备，设备目录下的读档槽就是
  ``readings/<machine>/<slot>``；
- 具名可断开许可（副本模式）-> 带 ``read_epoch`` 的 HMAC 许可，馆退出时
  单调提高 epoch，旧许可立即失效；
- 共享许可现场连接（共享模式）-> 只有一台设备持有可读原件，其余设备槽内
  无字节，必须凭有效共享许可现场连原件读取。

所有结论都以本地介质的**实际可访问性**为准：文件存在、摘要与登记一致、
且出示的许可仍有效，才算“读得到”。
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

from .errors import StateError, VerificationError
from .security import sha256_bytes, sha256_file, sign_payload, verify_signature
from .store import Store, new_device_secret, utc_now

# 安装阶段可选的两种可读资料边界。
MODE_INDEPENDENT = "independent_copies"  # 各馆独立持有具名、可断开许可的副本
MODE_SHARED = "single_readable_master"  # 只保一个可读原件，其余仅共享许可现场连接

READING_MODES = (MODE_INDEPENDENT, MODE_SHARED)

# 读档介质（登记介质）生命周期。
MEDIA_STATUS = (
    "registered",       # 已登记，材料在资料室/库内
    "loaded",           # 已装入某设备读档槽，设备可离线读
    "returned",         # 设备归库后介质回到报废库/资料室
    "destroyed",        # 实际字节已清除
    "missing",          # 送验时少件，待按申请号追查
)


class ReadingStore:
    """与 :class:`Store` 并列的持久存储：读档状态、日志和模拟介质字节。"""

    def __init__(self, store: Store):
        self.store = store
        self.root = store.root
        self.state_path = self.root / "reading-state.json"
        self.journal_path = self.root / "reading-journal.jsonl"
        self.media_root = self.root / "reading-media"
        self.slots_root = self.root / "readings"

    def ensure_dirs(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.media_root.mkdir(parents=True, exist_ok=True)
        self.slots_root.mkdir(parents=True, exist_ok=True)

    def exists(self) -> bool:
        return self.state_path.is_file()

    def load(self) -> Dict[str, Any]:
        if not self.exists():
            raise FileNotFoundError(
                f"读档域尚未初始化: {self.state_path}；请先运行 `reading-init`"
            )
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def save(self, state: Dict[str, Any]) -> None:
        self.ensure_dirs()
        state["saved_at"] = utc_now()
        tmp = self.state_path.with_name(self.state_path.name + ".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.state_path)

    def append_journal(self, event: Dict[str, Any]) -> None:
        self.ensure_dirs()
        with self.journal_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")

    # -- 介质与读档槽的实际字节 ---------------------------------------------

    def media_path(self, media_id: str) -> Path:
        return self.media_root / media_id

    def slot_dir(self, machine_id: str, slot: str) -> Path:
        return self.slots_root / machine_id / slot

    def material_slot_path(self, machine_id: str, slot: str, rel_path: str) -> Path:
        root = self.slot_dir(machine_id, slot).resolve()
        target = (root / rel_path).resolve()
        if not target.is_relative_to(root):
            raise StateError(f"读档路径越出读档槽: {rel_path!r}")
        return target

    def write_media_bytes(self, media_id: str, data: bytes) -> str:
        self.ensure_dirs()
        path = self.media_path(media_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("wb") as fh:
            fh.write(data)
        return sha256_bytes(data)

    def media_is_accessible(self, media_id: str, expected_digest: Optional[str] = None) -> bool:
        path = self.media_path(media_id)
        if not path.is_file():
            return False
        if expected_digest is not None and sha256_file(path) != expected_digest:
            return False
        return True

    def remove_media_bytes(self, media_id: str) -> None:
        path = self.media_path(media_id)
        if path.exists():
            path.unlink()

    def remove_slot_dir(self, machine_id: str, slot: str) -> None:
        target = self.slot_dir(machine_id, slot)
        if target.exists():
            shutil.rmtree(target)

    def slot_material_digests(self, machine_id: str, slot: str) -> Dict[str, str]:
        root = self.slot_dir(machine_id, slot)
        found: Dict[str, str] = {}
        if not root.exists():
            return found
        # 本地模拟器可能与沙箱扫描在新建目录上瞬时竞争；对暂时性的访问错误
        # 做有限重试，结论仍只取重试后稳定的实际文件集合。
        import time

        for attempt in range(3):
            try:
                for path in sorted(root.rglob("*")):
                    if path.is_file():
                        rel = str(path.relative_to(root)).replace("\\", "/")
                        found[rel] = sha256_file(path)
                return found
            except PermissionError:
                if attempt == 2:
                    raise
                time.sleep(0.05)
        return found


def reading_event(
    rstore: ReadingStore,
    state: Dict[str, Any],
    kind: str,
    message: str,
    *,
    machine_id: Optional[str] = None,
    library_id: Optional[str] = None,
    **details: Any,
) -> Dict[str, Any]:
    seq = int(state.get("next_event_seq", 1))
    event = {
        "seq": seq,
        "at": utc_now(),
        "kind": kind,
        "machine": machine_id,
        "library": library_id,
        "message": message,
        "details": details,
    }
    state["next_event_seq"] = seq + 1
    state.setdefault("events", []).append(event)
    rstore.append_journal(event)
    return event


# ---------------------------------------------------------------------------
# 初始化：一份底片、两馆、设备库存和登记介质
# ---------------------------------------------------------------------------

def initialize_reading(
    rstore: ReadingStore,
    *,
    donation_id: str = "DON-0001",
    libraries: Optional[List[Dict[str, str]]] = None,
    materials: Optional[Dict[str, bytes]] = None,
    force: bool = False,
) -> Dict[str, Any]:
    """建立读档域：一份源底片、两间阅览室、登记介质和设备读档槽。"""
    if rstore.exists() and not force:
        raise StateError(f"读档状态已存在: {rstore.state_path}（重放请用 force=True）")
    rstore.ensure_dirs()
    if force:
        shutil.rmtree(rstore.media_root, ignore_errors=True)
        shutil.rmtree(rstore.slots_root, ignore_errors=True)
        rstore.ensure_dirs()

    if libraries is None:
        libraries = [
            {"id": "LIB-A", "name": "甲阅览室"},
            {"id": "LIB-B", "name": "乙阅览室"},
        ]
    if materials is None:
        materials = {
            "archive/negative-master.dat": (
                b"single source negative for donation " + donation_id.encode() + b"\n"
            ),
            "archive/reading-card-01.dat": b"shared in-house reading bytes, card 01\n",
        }

    # 一份底片：每份材料登记为一件可独立送验/销毁的登记介质。
    media: Dict[str, Dict[str, Any]] = {}
    material_digests: Dict[str, str] = {}
    for index, (rel_path, data) in enumerate(sorted(materials.items()), start=1):
        media_id = f"MED-{index:03d}"
        digest = rstore.write_media_bytes(media_id, data)
        material_digests[rel_path] = digest
        media[media_id] = {
            "id": media_id,
            "donation_id": donation_id,
            "rel_path": rel_path,
            "digest": digest,
            "status": "registered",
            "holder": "vault",  # vault=资料室/报废库；或 machine:<id>
            "loaded_machine": None,
            "loaded_slot": None,
            "application_id": None,
            "history": [
                {"at": utc_now(), "status": "registered", "note": "随源底片登记入库"}
            ],
        }

    state: Dict[str, Any] = {
        "schema": "museum-reading-state/v1",
        "donation": {
            "id": donation_id,
            "source_negative": "single",  # 房里只有一份源底片
            "materials": dict(sorted(material_digests.items())),
            "custody_terms": (
                "捐赠保管条件：两馆共用同一批馆内读档字节；各馆可独立退出；"
                "所有受托凭据结束且设备全部归库后，方可对源底片作最终处置。"
            ),
            "custody_active": True,
        },
        "libraries": {
            lib["id"]: {
                "id": lib["id"],
                "name": lib["name"],
                "read_epoch": 1,
                "status": "active",  # active / exited
                "exit_application": None,
                "exit_shift": None,
                "licenses": [],
            }
            for lib in libraries
        },
        "machines": {},
        "media": media,
        "installations": {},
        "handoffs": [],
        "next_event_seq": 1,
        "next_license_seq": 1,
        "next_handoff_seq": 1,
    }
    reading_event(
        rstore,
        state,
        "reading_init",
        f"捐赠 {donation_id} 建立：一份源底片、{len(libraries)} 间阅览室、{len(media)} 件登记介质。",
        donation_id=donation_id,
    )
    rstore.save(state)
    return state


def ensure_machine(state: Dict[str, Any], machine_id: str, *, serial: Optional[str] = None) -> Dict[str, Any]:
    machines = state.setdefault("machines", {})
    if machine_id not in machines:
        machines[machine_id] = {
            "id": machine_id,
            "serial": serial or f"SN-{machine_id}",
            "device_secret": new_device_secret(),
            "location": "in_house",  # in_house / dispatched / returned
            "dispatched_to": None,
            "reading_slots": {},
            "licenses": [],
            "application_id": None,
            "return_note": None,
        }
    return machines[machine_id]


# ---------------------------------------------------------------------------
# 许可：具名、带 epoch、HMAC 签名；退出即断
# ---------------------------------------------------------------------------

def issue_license(
    rstore: ReadingStore,
    state: Dict[str, Any],
    *,
    library_id: str,
    machine_id: str,
    mode: str,
    scope: str,
    application_id: str,
    materials: Optional[List[str]] = None,
    offline: bool = False,
) -> Dict[str, Any]:
    if mode not in READING_MODES:
        raise StateError(f"未知读档边界模式: {mode}")
    if library_id not in state["libraries"]:
        raise StateError(f"未知阅览室: {library_id}")
    library = state["libraries"][library_id]
    if library["status"] != "active":
        raise StateError(f"{library_id} 已退出，不能再签发新许可")
    machine = ensure_machine(state, machine_id)

    license_no = int(state["next_license_seq"])
    state["next_license_seq"] = license_no + 1
    payload = {
        "schema": "museum-reading-license/v1",
        "license_id": f"LIC-{license_no:04d}",
        "donation_id": state["donation"]["id"],
        "library": library_id,
        "machine": machine_id,
        "device_serial": machine["serial"],
        "mode": mode,
        "scope": scope,  # named-copy / shared-on-site / offline-copy
        "materials": sorted(materials or list(state["donation"]["materials"])),
        "read_epoch": int(library["read_epoch"]),
        "offline": bool(offline),
        "application_id": application_id,
        "issued_at": utc_now(),
    }
    # 许可对象签发后不可变；撤销状态由 state["revocations"] 登记册单独维护，
    # 这样旧许可上的设备签名始终可验，失效原因由 epoch/登记册给出。
    payload["signature"] = sign_payload(machine["device_secret"], payload)
    library.setdefault("licenses", []).append(payload["license_id"])
    machine.setdefault("licenses", []).append(payload["license_id"])
    state.setdefault("licenses", {})[payload["license_id"]] = payload
    reading_event(
        rstore,
        state,
        "license_issued",
        f"向 {library_id} 的 {machine_id} 签发{('离线' if offline else '')}读档许可 {payload['license_id']}（epoch {payload['read_epoch']}，{mode}）。",
        machine_id=machine_id,
        library_id=library_id,
        license_id=payload["license_id"],
        application_id=application_id,
    )
    return payload


def _license_record(state: Dict[str, Any], license_id: str) -> Dict[str, Any]:
    lic = state.get("licenses", {}).get(license_id)
    if not lic:
        raise VerificationError(f"未知许可: {license_id}")
    return lic


def verify_license(
    state: Dict[str, Any],
    license_id: str,
    *,
    machine_id: str,
    library_id: Optional[str] = None,
) -> Dict[str, Any]:
    """按签名、epoch、退出状态和具名绑定核对许可；旧保留凭据在此被拒。"""
    lic = _license_record(state, license_id)
    machine = state["machines"].get(lic["machine"])
    if not machine:
        raise VerificationError("许可指向未知设备")
    if not verify_signature(machine["device_secret"], lic):
        raise VerificationError("读档许可签名无效（凭据可能被改写）")
    if lic["machine"] != machine_id:
        raise VerificationError("许可与出示设备不绑定")
    if library_id and lic["library"] != library_id:
        raise VerificationError("许可与阅览室不绑定")
    library = state["libraries"][lic["library"]]
    if library["status"] != "active":
        raise VerificationError(f"{lic['library']} 已退出，该许可随受托关系终止")
    if int(lic["read_epoch"]) != int(library["read_epoch"]):
        raise VerificationError(
            f"许可 epoch {lic['read_epoch']} 已过期；当前 epoch {library['read_epoch']}，"
            "旧保留凭据不得重新领取材料"
        )
    if state.get("revocations", {}).get(lic["license_id"]):
        raise VerificationError("许可已在撤销登记册中注销")
    return lic


# ---------------------------------------------------------------------------
# 安装阶段：决定可读资料边界
# ---------------------------------------------------------------------------

def _write_reading_slot(
    rstore: ReadingStore,
    state: Dict[str, Any],
    *,
    machine_id: str,
    slot: str,
    media_ids: List[str],
) -> Dict[str, str]:
    """把登记介质的实际字节复制进设备读档槽，返回 材料路径->实际摘要。"""
    rstore.remove_slot_dir(machine_id, slot)
    placed: Dict[str, str] = {}
    for media_id in media_ids:
        media = state["media"][media_id]
        if not rstore.media_is_accessible(media_id, media["digest"]):
            raise StateError(f"登记介质 {media_id} 当前不可访问，不能预装读档材料")
        rel_path = media["rel_path"]
        source = rstore.media_path(media_id)
        target = rstore.material_slot_path(machine_id, slot, rel_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        actual = sha256_file(target)
        if actual != media["digest"]:
            raise StateError(f"预装材料 {rel_path} 写入后摘要不符")
        placed[rel_path] = actual
    return dict(sorted(placed.items()))


def install_reading(
    rstore: ReadingStore,
    state: Dict[str, Any],
    order: Dict[str, Any],
) -> Dict[str, Any]:
    """按安装单配置某台终端的可读资料边界。

    安装单字段（``reading`` 段）::

        {
          "application_id": "APP-...",
          "machine": "M1",
          "library": "LIB-A",
          "mode": "independent_copies" | "single_readable_master",
          "slot": "r",
          "offline": true,
          "dispatched_to": "外村服务点"   # 可选：外派机
        }
    """
    application_id = str(order.get("application_id") or "")
    machine_id = str(order.get("machine") or "")
    library_id = str(order.get("library") or "")
    mode = str(order.get("mode") or "")
    slot = str(order.get("slot") or "r")
    offline = bool(order.get("offline", False))
    if not application_id or not machine_id or not library_id:
        raise StateError("读档安装单必须包含 application_id、machine、library")
    if mode not in READING_MODES:
        raise StateError(f"mode 必须是 {READING_MODES} 之一")
    if library_id not in state["libraries"]:
        raise StateError(f"未知阅览室: {library_id}")
    machine = ensure_machine(state, machine_id, serial=order.get("serial"))

    # 同一申请号在同一设备上只能安装一次（防止重领）；不同设备各留一条边界。
    install_key = f"{application_id}@{machine_id}"
    if install_key in state["installations"]:
        raise StateError(
            f"申请 {application_id} 已在 {machine_id} 安装，不能重复领取材料"
        )

    media_ids = sorted(state["media"])
    installed: Dict[str, str] = {}
    scope = "shared-on-site"
    master_loaded = False
    if mode == MODE_INDEPENDENT:
        # 每馆独立持有具名可断开许可的副本：槽内真有字节。
        # 注意：这是从库位原件复制出的副本，登记介质本体仍留在资料室库位，
        # 不因预装而改变其持有关系；副本的去向由安装边界和核库交接件追踪。
        installed = _write_reading_slot(
            rstore, state, machine_id=machine_id, slot=slot, media_ids=media_ids
        )
        scope = "offline-copy" if offline else "named-copy"
    else:
        # 共享模式：只允许一台设备持有可读原件，原件介质随槽移动。
        holder = _shared_master_holder(state)
        if holder is None:
            installed = _write_reading_slot(
                rstore, state, machine_id=machine_id, slot=slot, media_ids=media_ids
            )
            holder = {"machine": machine_id, "slot": slot}
            master_loaded = True
            for media_id in media_ids:
                _bind_media_to_slot(
                    state,
                    media_id,
                    machine_id=machine_id,
                    slot=slot,
                    application_id=application_id,
                    loaded=True,
                )
        elif holder["machine"] != machine_id:
            # 其余终端槽内不放任何可读字节，仅登记共享许可。
            rstore.remove_slot_dir(machine_id, slot)
            scope = "shared-on-site"
        else:
            installed = rstore.slot_material_digests(machine_id, slot)

    license_ = issue_license(
        rstore,
        state,
        library_id=library_id,
        machine_id=machine_id,
        mode=mode,
        scope=scope,
        application_id=application_id,
        materials=list(installed) or list(state["donation"]["materials"]),
        offline=offline,
    )

    machine["reading_slots"][slot] = {
        "slot": slot,
        "mode": mode,
        "application_id": application_id,
        "library": library_id,
        "license_id": license_["license_id"],
        "installed_digests": installed,
        # 不可变安装边界：擦除槽位后仍能证明哪些组件曾真实写入。
        "ever_installed_digests": dict(installed),
        "offline_capable": bool(installed),
    }
    if order.get("dispatched_to"):
        machine["location"] = "dispatched"
        machine["dispatched_to"] = str(order["dispatched_to"])
        machine["application_id"] = application_id

    record = {
        "application_id": application_id,
        "machine": machine_id,
        "library": library_id,
        "mode": mode,
        "slot": slot,
        "offline": offline,
        "scope": scope,
        "license_id": license_["license_id"],
        "installed_digests": installed,
        # 历史事实：安装那一刻是否真的写入过可读字节；后续擦除不改写本字段，
        # 供两馆都退后从历次安装边界证明真实复制范围。
        "readable_copy_present": bool(installed),
        "copy_present_at_install": bool(installed),
        "installed_materials_at_install": sorted(installed),
        "dispatched_to": order.get("dispatched_to"),
        "at": utc_now(),
    }
    state["installations"][install_key] = record
    reading_event(
        rstore,
        state,
        "reading_installed",
        f"申请 {application_id} 在 {machine_id} 按 {mode} 配置读档边界；"
        f"槽内可读材料 {len(installed)} 件，许可 {license_['license_id']}。",
        machine_id=machine_id,
        library_id=library_id,
        application_id=application_id,
        readable_copy_present=bool(installed),
    )
    rstore.save(state)
    return record


def _shared_master_holder(state: Dict[str, Any]) -> Optional[Dict[str, str]]:
    for mid, machine in state["machines"].items():
        for slot, info in machine.get("reading_slots", {}).items():
            if info.get("mode") == MODE_SHARED and info.get("installed_digests"):
                return {"machine": mid, "slot": slot}
    return None


def _bind_media_to_slot(
    state: Dict[str, Any],
    media_id: str,
    *,
    machine_id: str,
    slot: str,
    application_id: str,
    loaded: bool,
) -> None:
    media = state["media"][media_id]
    media["status"] = "loaded" if loaded else "registered"
    media["holder"] = f"machine:{machine_id}" if loaded else "vault"
    media["loaded_machine"] = machine_id if loaded else None
    media["loaded_slot"] = slot if loaded else None
    media["application_id"] = application_id
    media["history"].append(
        {
            "at": utc_now(),
            "status": media["status"],
            "machine": machine_id,
            "slot": slot,
            "application_id": application_id,
        }
    )


# ---------------------------------------------------------------------------
# 开机后读档：实际可访问性 + 有效许可，缺一不可
# ---------------------------------------------------------------------------

def read_archive(
    rstore: ReadingStore,
    state: Dict[str, Any],
    *,
    machine_id: str,
    slot: str,
    rel_path: str,
    license_id: str,
    library_id: Optional[str] = None,
) -> Dict[str, Any]:
    machine = state["machines"].get(machine_id)
    if not machine:
        raise StateError(f"未知设备: {machine_id}")
    slot_info = machine.get("reading_slots", {}).get(slot)
    if not slot_info:
        raise StateError(f"{machine_id} 没有读档槽 {slot}")
    lic = verify_license(state, license_id, machine_id=machine_id, library_id=library_id)

    local_path = rstore.material_slot_path(machine_id, slot, rel_path)
    local_present = local_path.is_file()
    expected_digest = state["donation"]["materials"].get(rel_path)

    if local_present:
        actual_digest = sha256_file(local_path)
        if expected_digest is None or actual_digest != expected_digest:
            raise VerificationError(f"槽内 {rel_path} 摘要与源底片登记不符，拒绝读档")
        source = "local-slot"
    else:
        # 共享模式：槽内无字节，必须凭有效共享许可现场连可读原件。
        if lic["mode"] != MODE_SHARED or lic["scope"] != "shared-on-site":
            raise VerificationError("本机槽内无可读材料，且许可不允许现场共享连接")
        holder = _shared_master_holder(state)
        if not holder:
            raise VerificationError("共享原件当前没有可读持有者，无法现场连接")
        master_path = rstore.material_slot_path(holder["machine"], holder["slot"], rel_path)
        if not master_path.is_file() or sha256_file(master_path) != expected_digest:
            raise VerificationError("共享原件不可访问或摘要不符")
        actual_digest = expected_digest
        source = f"shared-master:{holder['machine']}/{holder['slot']}"

    result = {
        "ok": True,
        "machine": machine_id,
        "slot": slot,
        "rel_path": rel_path,
        "digest": actual_digest,
        "source": source,
        "license_id": license_id,
        "library": lic["library"],
        "at": utc_now(),
    }
    reading_event(
        rstore,
        state,
        "archive_read",
        f"{machine_id} 经 {source} 实际读到 {rel_path}（许可 {license_id}）。",
        machine_id=machine_id,
        library_id=lic["library"],
        license_id=license_id,
        source=source,
    )
    rstore.save(state)
    return result


# ---------------------------------------------------------------------------
# 退出：具名许可立即断开；共享件不能冒充单独撤读
# ---------------------------------------------------------------------------

def exit_library(
    rstore: ReadingStore,
    state: Dict[str, Any],
    *,
    library_id: str,
    application_id: str,
) -> Dict[str, Any]:
    if library_id not in state["libraries"]:
        raise StateError(f"未知阅览室: {library_id}")
    library = state["libraries"][library_id]
    if library["status"] == "exited":
        raise StateError(f"{library_id} 已退出，申请 {application_id} 不得重复退馆")

    old_epoch = int(library["read_epoch"])
    library["read_epoch"] = old_epoch + 1  # 单调提高：旧许可全部即时失效
    library["status"] = "exited"
    library["exit_application"] = application_id
    library["exit_shift"] = application_id

    affected_machines = [
        mid
        for mid, m in state["machines"].items()
        for info in m.get("reading_slots", {}).values()
        if info.get("library") == library_id
    ]
    revocations = state.setdefault("revocations", {})
    revoked_now = []
    for lic_id in list(library.get("licenses", [])):
        lic = state["licenses"][lic_id]
        if int(lic["read_epoch"]) == old_epoch and lic_id not in revocations:
            revocations[lic_id] = {
                "license_id": lic_id,
                "library": library_id,
                "epoch_at_revocation": old_epoch,
                "application_id": application_id,
                "at": utc_now(),
            }
            revoked_now.append(lic_id)

    result = {
        "library": library_id,
        "application_id": application_id,
        "old_epoch": old_epoch,
        "new_epoch": old_epoch + 1,
        "revoked_licenses": sorted(revoked_now),
        "affected_machines": sorted(set(affected_machines)),
        "at": utc_now(),
    }
    reading_event(
        rstore,
        state,
        "library_exited",
        f"{library_id} 退出：读档 epoch {old_epoch}->{old_epoch + 1}，"
        f"{len(result['revoked_licenses'])} 张旧许可即时失效；旧保留凭据再出示会被拒。",
        library_id=library_id,
        application_id=application_id,
        **{k: v for k, v in result.items() if k not in ("at", "application_id")},
    )
    rstore.save(state)
    return result


def dispatch_machine(
    rstore: ReadingStore,
    state: Dict[str, Any],
    *,
    machine_id: str,
    destination: str,
    application_id: str,
) -> Dict[str, Any]:
    machine = ensure_machine(state, machine_id)
    if machine["location"] == "dispatched":
        raise StateError(f"{machine_id} 已外派至 {machine['dispatched_to']}，尚未归库")
    machine["location"] = "dispatched"
    machine["dispatched_to"] = destination
    machine["application_id"] = application_id
    reading_event(
        rstore,
        state,
        "machine_dispatched",
        f"{machine_id} 外派至 {destination}（申请 {application_id}）。",
        machine_id=machine_id,
        application_id=application_id,
        destination=destination,
    )
    rstore.save(state)
    return machine


def return_machine(
    rstore: ReadingStore,
    state: Dict[str, Any],
    *,
    machine_id: str,
    note: str = "",
) -> Dict[str, Any]:
    machine = ensure_machine(state, machine_id)
    if machine["location"] != "dispatched":
        raise StateError(f"{machine_id} 当前不在外派状态")
    machine["location"] = "returned"
    machine["dispatched_to"] = None
    machine["return_note"] = note or "设备已归库，待核库席逐槽核对"
    reading_event(
        rstore,
        state,
        "machine_returned",
        f"{machine_id} 已归库：{machine['return_note']}。",
        machine_id=machine_id,
        note=machine["return_note"],
    )
    rstore.save(state)
    return machine


def wipe_reading_slot(
    rstore: ReadingStore,
    state: Dict[str, Any],
    *,
    machine_id: str,
    slot: str,
    application_id: str,
    by: str = "核库席",
) -> Dict[str, Any]:
    """实际清除设备读档槽字节，并把对应登记介质从 loaded 改回库内。"""
    machine = state["machines"].get(machine_id)
    if not machine:
        raise StateError(f"未知设备: {machine_id}")
    info = machine.get("reading_slots", {}).get(slot)
    before = rstore.slot_material_digests(machine_id, slot)
    if not before:
        raise StateError(f"{machine_id}/{slot} 读档槽已无可读材料，无需清除")

    rstore.remove_slot_dir(machine_id, slot)
    after = rstore.slot_material_digests(machine_id, slot)
    if after:
        raise StateError("清除后仍读到字节，清除失败")

    freed_media = []
    for media_id, media in state["media"].items():
        # 只有共享模式随槽移动的原件介质需要回库；独立副本模式下登记介质
        # 本体始终在资料室/报废库库位，擦除的是设备槽内副本。
        if media.get("loaded_machine") == machine_id and media.get("loaded_slot") == slot:
            media["status"] = "returned"
            media["holder"] = "vault"
            media["loaded_machine"] = None
            media["loaded_slot"] = None
            media["history"].append(
                {"at": utc_now(), "status": "returned", "application_id": application_id, "by": by}
            )
            freed_media.append(media_id)

    info["installed_digests"] = {}
    info["offline_capable"] = False
    info["wiped_application"] = application_id
    # ever_installed_digests 故意保留：清除事实与“曾预装”事实都要可核。
    record = {
        "machine": machine_id,
        "slot": slot,
        "application_id": application_id,
        "removed": before,
        "remaining": after,
        "freed_media": sorted(freed_media),
        "by": by,
        "at": utc_now(),
    }
    reading_event(
        rstore,
        state,
        "reading_slot_wiped",
        f"{machine_id}/{slot} 读档槽实际清除 {len(before)} 件材料，复核槽内已无字节；"
        f"介质 {sorted(freed_media)} 回库待报废库处置。",
        machine_id=machine_id,
        application_id=application_id,
        removed_count=len(before),
    )
    rstore.save(state)
    return record
