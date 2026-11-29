"""学籍误并后的技能档案拆分（所选制度：持卡器具名见证封存）。

制度要点（题目二选一，本模块实现第一条）：

* 每次操作时，可请在场学员的持卡器封存一份**具名见证**，见证只绑定
  台次/工序/检查点与持卡器本人，平时不可读，**仅在拆分申诉案件受理期间可开启**。
* 代价是留存成本：每道工序一个封存信封，登记处要长期保存，绝大多数永远不会开启。
* 旧关联号、台次、当班私有持有人证明、检查点摘要都只能证明“这次操作发生过”，
  不能证明是哪一个人做的；只有开启后的具名见证能把工序归到自然人名下。
* 凭据仍不足的工序不硬判，交给实操认定席安排复做（见 ``AssessmentSeat``）。

并发约定：``JsonStore`` 的文件锁与打开的文件描述关联，同一进程不能在已持有
某存储的锁时再次对同一存储加锁。因此本模块每个公共方法对每个存储**至多开一层
事务**，跨存储操作（封存库/登记处/派送箱）一律先在事务外完成。

角色边界：

* ``WitnessVault``    封存库：封存/授权案件内开启/开启留痕。
* ``SplitOffice``     登记处拆分办理的正常入口：申请、订正关联、逐步归属、复做派工、复做入档、分校派送。
* ``CourseContract``  实操认定席持有的课程合同：规定整项资格所需工序与同一样件衔接要求。
* ``AssessmentSeat``  实操认定席：凭单交的逐步归属说明 + 真实样件衔接关系下判断。
"""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from .errors import AuthorizationDenied, BindingMismatch, InvalidStateError
from .identity import HolderDevice
from .store import JsonStore, canonical_digest, new_id, utc_now

# 本演示使用的两步课程合同。
TWO_STEP_CONTRACT: dict[str, Any] = {
    "course_id": "rotary-coupling-2step",
    "title": "联轴样件两道实操工序",
    "required_step_indices": [0, 1],
    "require_same_sample": True,
}

# 案件处于这些状态时，封存库才允许打开信封。
OPEN_CASE_STATUSES = {"accepted", "in_review"}


class WitnessVault:
    """具名见证封存库。

    封存后外部只能看到信封编号和不含人名的目标（台次/工序/检查点摘要），
    ``sealed_claim`` 中的具名内容在开启前不得对外暴露；开启必须持有一个已受理
    且未结案的拆分申诉案件编号，开启动作本身逐条留痕。
    """

    def __init__(self, root: str | Path):
        self.store = JsonStore(
            Path(root) / "split" / "witness_vault.json",
            {"envelopes": {}, "authorized_cases": [], "open_history": []},
        )

    def seal(
        self,
        *,
        holder: HolderDevice,
        step_ref: str,
        bench_id: str,
        sample_code: str,
        step_index: int,
        checkpoint_hash: str,
    ) -> str:
        """由在场学员本人的持卡器封存一份具名见证。"""
        # 必须持卡器解锁状态才能封存，模拟“学员本人当场操作”。
        holder._check_secret(holder.store.read())
        witness_id = new_id("witness")
        target = {
            "step_ref": step_ref,
            "bench_id": bench_id,
            "sample_code": sample_code,
            "step_index": step_index,
            "checkpoint_hash": checkpoint_hash,
        }
        claim = {"holder_id": holder.holder_id, "target": deepcopy(target)}

        def op(data: dict[str, Any]) -> str:
            data["envelopes"][witness_id] = {
                "witness_id": witness_id,
                "status": "sealed",
                "sealed_at": utc_now(),
                "holder_id": holder.holder_id,
                "target": deepcopy(target),
                # 模拟封存：具名内容与公开清单物理分节，未开启前只读接口不返回它。
                "sealed_claim": deepcopy(claim),
                "seal_digest": canonical_digest(claim),
                "opened_in_case": None,
                "opened_at": None,
            }
            return witness_id

        return self.store.update(op)

    def sealed_listing(self) -> list[dict[str, Any]]:
        """外部清单：刻意不含 holder_id / 人名等具名内容。"""
        data = self.store.read()
        return [
            {
                "witness_id": env["witness_id"],
                "status": env["status"],
                "sealed_at": env["sealed_at"],
                "opened_in_case": env.get("opened_in_case"),
                "target": deepcopy(env["target"]),
            }
            for env in data["envelopes"].values()
        ]

    def grant_case_access(self, case_id: str) -> None:
        def op(data: dict[str, Any]) -> None:
            if case_id not in data["authorized_cases"]:
                data["authorized_cases"].append(case_id)

        self.store.update(op)

    def revoke_case_access(self, case_id: str) -> None:
        def op(data: dict[str, Any]) -> None:
            data["authorized_cases"] = [c for c in data["authorized_cases"] if c != case_id]

        self.store.update(op)

    def open(self, witness_id: str, case_id: str) -> dict[str, Any]:
        """仅在拆分申诉案件受理期间开启，返回具名主张并全程留痕。"""

        def op(data: dict[str, Any]) -> dict[str, Any]:
            if case_id not in data.get("authorized_cases", []):
                raise AuthorizationDenied("具名见证只能在已受理的拆分申诉案件中开启")
            env = data["envelopes"].get(witness_id)
            if not env:
                raise BindingMismatch("封存见证不存在")
            claim = deepcopy(env["sealed_claim"])
            if canonical_digest(claim) != env["seal_digest"]:
                raise BindingMismatch("封存见证封记不符，内容可能被改动")
            if env["status"] == "sealed":
                env["status"] = "opened"
                env["opened_in_case"] = case_id
                env["opened_at"] = utc_now()
            data["open_history"].append(
                {
                    "at": utc_now(),
                    "case_id": case_id,
                    "witness_id": witness_id,
                    "target_step_ref": env["target"]["step_ref"],
                }
            )
            return claim

        return self.store.update(op)


class SplitOffice:
    """登记处拆分办理处：旧档拆分与复做入档的正常入口。"""

    def __init__(self, root: str | Path, *, receipt_book: Any):
        self.root = Path(root)
        self.receipt_book = receipt_book
        self.vault = WitnessVault(self.root)
        self.store = JsonStore(
            self.root / "split" / "split_cases.json",
            {
                "cases": {},
                # person_id -> 自然人目录（含其本校学籍与持卡器，不含另一校名单）。
                "persons": {},
                "holder_to_person": {},
                "step_records": {},
                "redo_orders": {},
                "redo_completions": {},
                # 分校派送箱：每个学校只收本校人员的入档/补做记录。
                "deliveries": {},
                "audit": [],
            },
        )

    # ---------------- 内部工具（只读写传入的 data，不另开事务） ----------------

    @staticmethod
    def _append_delivery(data: dict[str, Any], school_id: str, entry: dict[str, Any]) -> None:
        """在当前事务的数据上就地追加分校派送，不再另开同存储事务。"""
        box = data["deliveries"].setdefault(
            school_id, {"school_id": school_id, "filings": []}
        )
        box["filings"].append(deepcopy(entry))

    @staticmethod
    def _person_school(data: dict[str, Any], person_id: str) -> str:
        person = data["persons"][person_id]
        accounts = person["school_accounts"]
        if len(accounts) != 1:
            raise BindingMismatch("本拆分剧情中每个自然人只保留一所学校的学籍")
        return next(iter(accounts))

    # ---------------- 1. 拆分申请（正常入口） ----------------

    def open_application(
        self,
        *,
        mixed_link: dict[str, Any],
        persons: list[dict[str, Any]],
        registry: Any,
        related_case_id: str | None = None,
    ) -> dict[str, Any]:
        """受理拆分申请并订正旧关联。

        ``persons`` 每项：person_id / holder_id / school_id / student_local_id / card_id。
        第一次申请会把旧关联置为 ``split``（历史保留）；再次申请只做复核，不重复订正。
        """
        link_id = mixed_link["link_id"]
        link_accounts = mixed_link["school_accounts"]
        covered = {(p["school_id"], p["student_local_id"], p["card_id"]) for p in persons}
        expected = {
            (sid, acc["student_local_id"], acc["card_id"])
            for sid, acc in link_accounts.items()
        }
        if covered != expected:
            raise BindingMismatch("拆分申报必须覆盖旧关联上的全部两校账号，且不得夹带其他人")

        # 跨存储前置校验在事务外完成：只读持卡器文件，不碰本存储的锁。
        seen_holders: set[str] = set()
        for p in persons:
            holder_file = self.root / "holders" / f"{p['holder_id']}.json"
            if not holder_file.exists():
                raise BindingMismatch("申报的持卡器不存在")
            holder_obj = json.loads(holder_file.read_text(encoding="utf-8"))
            if holder_obj.get("holder_id") != p["holder_id"]:
                raise BindingMismatch("持卡器文件与申报持卡器不一致")
            if not holder_obj.get("secret_hash"):
                raise BindingMismatch("持卡器封记缺失，无法证明由本人掌握")
            if p["holder_id"] in seen_holders:
                raise BindingMismatch("两名自然人不能共用同一台持卡器")
            seen_holders.add(p["holder_id"])

        first_application = related_case_id is None
        case_id = new_id("case")

        # 登记处关联订正属于另一个存储，必须在 split_cases 事务之外完成。
        correction: str | None = None
        if first_application:
            if mixed_link.get("status") == "active":
                registry.split_link(link_id, case_id=case_id, persons=persons)
                correction = "split_merged_persons"
            elif mixed_link.get("status") != "split":
                raise InvalidStateError("旧关联状态不允许拆分订正")
        else:
            if mixed_link.get("status") != "split":
                raise InvalidStateError("复核申请对应的旧关联必须已是 split")
            correction = "review_only"

        def op(data: dict[str, Any]) -> dict[str, Any]:
            for p in persons:
                if p["holder_id"] in data["holder_to_person"]:
                    if data["holder_to_person"][p["holder_id"]] != p["person_id"]:
                        raise BindingMismatch("同一持卡器不能申报为两个自然人")
                data["holder_to_person"][p["holder_id"]] = p["person_id"]
                data["persons"].setdefault(
                    p["person_id"],
                    {
                        "person_id": p["person_id"],
                        "holder_id": p["holder_id"],
                        "school_accounts": {
                            p["school_id"]: {
                                "student_local_id": p["student_local_id"],
                                "card_id_at_split": p["card_id"],
                            }
                        },
                        "created_in_case": case_id,
                    },
                )
            case = {
                "case_id": case_id,
                "status": "accepted",
                "mixed_link_id": link_id,
                "related_case_id": related_case_id,
                "persons": [p["person_id"] for p in persons],
                "correction": correction,
                "step_refs": [],
                "created_at": utc_now(),
                "closed_at": None,
            }
            data["cases"][case_id] = case
            data["audit"].append(
                {
                    "at": utc_now(),
                    "action": "open_split_application",
                    "case_id": case_id,
                    "related_case_id": related_case_id,
                    "link_id": link_id,
                }
            )
            for p in persons:
                self._append_delivery(
                    data,
                    p["school_id"],
                    {
                        "at": utc_now(),
                        "case_id": case_id,
                        "kind": "split_application_accepted",
                        "person_id": p["person_id"],
                        "note": "旧关联已订正拆分；旧关联号不作为个人归属依据",
                    },
                )
            return deepcopy(case)

        case = self.store.update(op)
        # 案件受理期间才授权封存库开启；结案即收回。封存库是独立存储，事务外调用。
        self.vault.grant_case_access(case_id)
        self.receipt_book.issue("split.application", "accepted")
        return case

    def close_case(self, case_id: str) -> None:
        def op(data: dict[str, Any]) -> dict[str, Any]:
            case = data["cases"][case_id]
            case["status"] = "closed"
            case["closed_at"] = utc_now()
            data["audit"].append(
                {"at": utc_now(), "action": "close_case", "case_id": case_id}
            )
            return deepcopy(case)

        self.store.update(op)
        self.vault.revoke_case_access(case_id)
        self.receipt_book.issue("split.application", "closed")

    # ---------------- 2. 旧工序入档（四类绑定，均不自动判人） ----------------

    def import_historical_step(
        self,
        case_id: str,
        *,
        step_ref: str,
        course_id: str,
        step_index: int,
        session_ref: str,
        bench_id: str,
        seat_id: str,
        operation_id: str,
        card_ids_at_time: list[str],
        on_duty_proof_ids: list[str],
        legacy_link_id: str,
        sample_code: str,
        checkpoint_hash: str,
        prev_checkpoint_hash: str | None,
    ) -> dict[str, Any]:
        """登记一条旧工序。四类历史证物原样绑定，但初始归属只能到混合关联。"""

        def op(data: dict[str, Any]) -> dict[str, Any]:
            case = data["cases"].get(case_id)
            if not case or case["status"] not in OPEN_CASE_STATUSES:
                raise InvalidStateError("案件不存在或已结案，不能导入旧工序")
            if step_ref in data["step_records"]:
                raise BindingMismatch("工序编号重复导入")
            record = {
                "step_ref": step_ref,
                "case_id": case_id,
                "course_id": course_id,
                "step_index": step_index,
                "session_ref": session_ref,
                # 四类历史证物绑定：它们证明操作与衔接，不证明自然人。
                "bindings": {
                    "bench_session": {
                        "bench_id": bench_id,
                        "seat_id": seat_id,
                        "operation_id": operation_id,
                    },
                    "on_duty_holder_proofs": sorted(on_duty_proof_ids),
                    "checkpoint": {
                        "sample_code": sample_code,
                        "checkpoint_hash": checkpoint_hash,
                        "prev_checkpoint_hash": prev_checkpoint_hash,
                    },
                    "legacy_link": {
                        "link_id": legacy_link_id,
                        "link_status_now": "split",
                    },
                    "cards_at_time": sorted(card_ids_at_time),
                },
                "attribution": {"person_id": None, "basis": "mixed_link"},
                "attribution_history": [
                    {
                        "version": 1,
                        "at": utc_now(),
                        "basis": "mixed_link",
                        "person_id": None,
                        "note": "旧关联号、台次、当班证明与检查点均不能判定自然人",
                    }
                ],
            }
            data["step_records"][step_ref] = record
            case["step_refs"].append(step_ref)
            return deepcopy(record)

        return self.store.update(op)

    # ---------------- 3. 开启具名见证并作出逐步归属 ----------------

    def apply_witness(
        self, case_id: str, step_ref: str, witness_id: str
    ) -> dict[str, Any]:
        """在拆分案件中开启封存见证，把一道旧工序归到见证具名的自然人。

        再次调用即用新见证**取代**旧判断，历史版本全部保留；同一时刻一道工序
        只能有一个当前归属自然人，不可能同时记到两个人名下。
        """
        # 先在封存库（独立存储）事务里开启见证，拿到具名主张。
        claim = self.vault.open(witness_id, case_id)
        if claim["target"]["step_ref"] != step_ref:
            raise BindingMismatch("见证指向的工序与申请归属的工序不一致")

        def op(data: dict[str, Any]) -> dict[str, Any]:
            case = data["cases"].get(case_id)
            if not case or case["status"] not in OPEN_CASE_STATUSES:
                raise InvalidStateError("案件不存在或已结案，不能开启见证")
            step = data["step_records"].get(step_ref)
            if not step:
                raise BindingMismatch("工序记录不存在")
            person_id = data["holder_to_person"].get(claim["holder_id"])
            if not person_id or person_id not in case["persons"]:
                raise BindingMismatch("见证具名持卡器不属于本案件申报的自然人")

            next_version = len(step["attribution_history"]) + 1
            at = utc_now()
            determination = {
                "version": next_version,
                "at": at,
                "basis": "named_witness",
                "person_id": person_id,
                "witness_id": witness_id,
                "case_id": case_id,
            }
            step["attribution_history"].append(determination)
            step["attribution"] = {"person_id": person_id, "basis": "named_witness"}
            data["audit"].append(
                {
                    "at": at,
                    "action": "apply_named_witness",
                    "case_id": case_id,
                    "step_ref": step_ref,
                    "person_id": person_id,
                    "witness_id": witness_id,
                    "version": next_version,
                }
            )
            school_id = self._person_school(data, person_id)
            self._append_delivery(
                data,
                school_id,
                {
                    "at": at,
                    "case_id": case_id,
                    "kind": "step_attribution",
                    "person_id": person_id,
                    "step_ref": step_ref,
                    "step_index": step["step_index"],
                    "course_id": step["course_id"],
                    "sample_code": step["bindings"]["checkpoint"]["sample_code"],
                    "session_ref": step["session_ref"],
                    "basis": "named_witness",
                    "version": next_version,
                },
            )
            return deepcopy(step)

        return self.store.update(op)

    # ---------------- 4. 复做派工与复做入档 ----------------

    def order_redo(
        self, case_id: str, person_id: str, step_indices: list[int], reason: str
    ) -> dict[str, Any]:
        order_id = new_id("redo")

        def op(data: dict[str, Any]) -> dict[str, Any]:
            case = data["cases"].get(case_id)
            if not case or case["status"] not in OPEN_CASE_STATUSES:
                raise InvalidStateError("案件不存在或已结案，不能派工复做")
            if person_id not in case["persons"]:
                raise BindingMismatch("复做对象不是本案件自然人")
            at = utc_now()
            order = {
                "redo_order_id": order_id,
                "case_id": case_id,
                "person_id": person_id,
                "step_indices": sorted(step_indices),
                "reason": reason,
                "status": "open",
                "created_at": at,
                "completed_at": None,
            }
            data["redo_orders"][order_id] = order
            school_id = self._person_school(data, person_id)
            self._append_delivery(
                data,
                school_id,
                {
                    "at": at,
                    "case_id": case_id,
                    "kind": "redo_order",
                    "person_id": person_id,
                    "redo_order_id": order_id,
                    "step_indices": order["step_indices"],
                    "reason": reason,
                },
            )
            return deepcopy(order)

        return self.store.update(op)

    def file_redo_completion(
        self,
        *,
        case_id: str,
        redo_order_id: str,
        person_id: str,
        step_index: int,
        course_id: str,
        sample_code: str,
        checkpoint_hash: str,
        prev_checkpoint_hash: str | None,
        presence_proof_id: str,
    ) -> dict[str, Any]:
        completion_id = new_id("redodone")

        def op(data: dict[str, Any]) -> dict[str, Any]:
            order = data["redo_orders"].get(redo_order_id)
            if not order or order["person_id"] != person_id:
                raise BindingMismatch("复做回单与派工不一致")
            at = utc_now()
            completion = {
                "redo_completion_id": completion_id,
                "redo_order_id": redo_order_id,
                "case_id": case_id,
                "person_id": person_id,
                "step_index": step_index,
                "course_id": course_id,
                "sample_code": sample_code,
                "checkpoint_hash": checkpoint_hash,
                "prev_checkpoint_hash": prev_checkpoint_hash,
                # 复做是新工序：走正常入口，留本次到场证明，不回写旧工序记录。
                "fresh_presence_proof_id": presence_proof_id,
                "completed_at": at,
            }
            data["redo_completions"][completion_id] = completion
            done_indices = {
                c["step_index"]
                for c in data["redo_completions"].values()
                if c["redo_order_id"] == redo_order_id
            }
            if set(order["step_indices"]).issubset(done_indices):
                order["status"] = "completed"
                order["completed_at"] = at
            school_id = self._person_school(data, person_id)
            self._append_delivery(
                data,
                school_id,
                {
                    "at": at,
                    "case_id": case_id,
                    "kind": "redo_completion",
                    "person_id": person_id,
                    "redo_order_id": redo_order_id,
                    "step_index": step_index,
                    "course_id": course_id,
                    "sample_code": sample_code,
                },
            )
            return deepcopy(completion)

        return self.store.update(op)

    # ---------------- 5. 单交认定席的逐步归属说明 ----------------

    def statement_for_assessor(self, case_id: str, course_id: str) -> dict[str, Any]:
        """生成可**单交**实操认定席的逐步归属说明。

        刻意不含：姓名、学号、卡号、学校编号、持卡器编号、另一校人员对照名单。
        认定席只凭本件 + 真实样件衔接关系即可下判断。
        """
        data = self.store.read()
        case = data["cases"].get(case_id)
        if not case:
            raise BindingMismatch("案件不存在")
        steps = []
        for step_ref in case["step_refs"]:
            step = data["step_records"][step_ref]
            if step["course_id"] != course_id:
                continue
            cp = step["bindings"]["checkpoint"]
            steps.append(
                {
                    "step_ref": step_ref,
                    "step_index": step["step_index"],
                    "session_ref": step["session_ref"],
                    "bench_id": step["bindings"]["bench_session"]["bench_id"],
                    "sample_code": cp["sample_code"],
                    "checkpoint_hash": cp["checkpoint_hash"],
                    "prev_checkpoint_hash": cp["prev_checkpoint_hash"],
                    "attribution": deepcopy(step["attribution"]),
                }
            )
        steps.sort(key=lambda s: s["step_index"])
        completions = [
            deepcopy(c)
            for c in data["redo_completions"].values()
            if c["case_id"] == case_id and c["course_id"] == course_id
        ]
        return {
            "schema": "step-attribution-statement/v1",
            "case_id": case_id,
            "course_id": course_id,
            "issued_at": utc_now(),
            "notice": "本件可单交认定席；不含两校学籍名册、姓名、学号、卡号或持卡器编号",
            "steps": steps,
            "redo_completions": completions,
        }

    # ---------------- 6. 分校派送 ----------------

    def delivery_for_school(self, school_id: str) -> dict[str, Any]:
        data = self.store.read()
        # 防御性投影：即使派送箱构造有误，也绝不带出另一校人员句柄。
        own_persons = {
            p["person_id"]
            for p in data["persons"].values()
            if school_id in p["school_accounts"]
        }
        box = data["deliveries"].get(school_id, {"school_id": school_id, "filings": []})
        filings = [
            deepcopy(f)
            for f in box.get("filings", [])
            if f.get("person_id") in own_persons
        ]
        return {
            "school_id": school_id,
            "exported_at": utc_now(),
            "entitlement": "仅本校自然人的技能档案拆分入档、复做派工与补做记录",
            "filings": filings,
        }

    def get_case(self, case_id: str) -> dict[str, Any]:
        return deepcopy(self.store.read()["cases"][case_id])

    def get_step(self, step_ref: str) -> dict[str, Any]:
        return deepcopy(self.store.read()["step_records"][step_ref])

    def tamper_prev_checkpoint_for_demo(
        self, case_id: str, step_ref: str, foreign_prev_hash: str
    ) -> None:
        """演示专用：把第二步的前置摘要改指别件（真实衔接核对将因此失败）。"""

        def op(data: dict[str, Any]) -> dict[str, Any]:
            step = data["step_records"][step_ref]
            cp = step["bindings"]["checkpoint"]
            old = cp["prev_checkpoint_hash"]
            cp["prev_checkpoint_hash"] = foreign_prev_hash
            data["audit"].append(
                {
                    "at": utc_now(),
                    "action": "override_prev_checkpoint",
                    "case_id": case_id,
                    "step_ref": step_ref,
                    "before": old,
                    "after": foreign_prev_hash,
                }
            )
            return deepcopy(step)

        self.store.update(op)


class CourseContract:
    """实操认定席持有的课程合同。"""

    def __init__(self, spec: dict[str, Any]):
        self.course_id = spec["course_id"]
        self.title = spec["title"]
        self.required_step_indices = list(spec["required_step_indices"])
        self.require_same_sample = bool(spec["require_same_sample"])


class AssessmentSeat:
    """实操认定席：只认逐步归属说明 + 真实样件衔接关系。"""

    def __init__(self, seat_id: str, contract_spec: dict[str, Any], *, receipt_book: Any):
        self.seat_id = seat_id
        self.contract = CourseContract(contract_spec)
        self.receipt_book = receipt_book

    def create_challenge(self) -> str:
        # 复用全局随机号风格；复做也是正常入口，必须重新取号、重新示证。
        return new_id("nonce")

    def verify_presence(
        self, ticket: dict[str, Any], nonce: str, oracle: Any
    ) -> bool:
        presentation_id = ticket.get("presentation_id")
        return oracle.verify_one(
            ticket,
            proof_type="presence",
            bench_id=self.seat_id,
            nonce=nonce,
            claims={"presentation_id": presentation_id},
        )

    def adjudicate(
        self,
        statement: dict[str, Any],
        real_chain: dict[str, Any],
        person_ids: list[str],
    ) -> dict[str, dict[str, Any]]:
        """返回每个自然人的认定结论。

        结论种类：
        * ``grant_full``     整项资格：合同工序全部归属本人且检查点首尾相接、同一样件；
        * ``partial_segment`` 只承认一段：有本人工序但不足整项；
        * ``redo_required``   须补做：明确列出要复做的工序编号。
        同一样件课程的整项资格最多只能授给一个自然人，双授直接报错。
        """
        if statement["course_id"] != self.contract.course_id:
            raise BindingMismatch("归属说明不属于本认定席持有的课程合同")
        real_index = {cp["step_index"]: cp for cp in real_chain["checkpoints"]}
        steps_by_person: dict[str, list[dict[str, Any]]] = {pid: [] for pid in person_ids}
        for step in statement["steps"]:
            pid = step["attribution"].get("person_id")
            if pid is not None:
                if pid not in steps_by_person:
                    raise BindingMismatch("归属说明出现案件外自然人")
                steps_by_person[pid].append(step)

        completions_by_person: dict[str, list[dict[str, Any]]] = {pid: [] for pid in person_ids}
        for done in statement.get("redo_completions", []):
            completions_by_person.setdefault(done["person_id"], []).append(done)

        decisions: dict[str, dict[str, Any]] = {}
        for pid in person_ids:
            owned = sorted(steps_by_person[pid], key=lambda s: s["step_index"])
            recognized = [s["step_index"] for s in owned]
            missing = [i for i in self.contract.required_step_indices if i not in recognized]
            chain_ok = True
            broken: list[int] = []
            samples = {s["sample_code"] for s in owned}
            if self.contract.require_same_sample and len(samples) > 1:
                chain_ok = False
                broken.extend(recognized)
            for s in owned:
                real = real_index.get(s["step_index"])
                if not real:
                    chain_ok = False
                    broken.append(s["step_index"])
                    continue
                if (
                    real["sample_code"] != s["sample_code"]
                    or real["checkpoint_hash"] != s["checkpoint_hash"]
                ):
                    chain_ok = False
                    broken.append(s["step_index"])
                    continue
                # 首尾相接：本步前置摘要必须等于真实链条中上一步的收尾摘要。
                if s["prev_checkpoint_hash"] != real["prev_checkpoint_hash"]:
                    chain_ok = False
                    broken.append(s["step_index"])

            redo_steps = sorted(set(missing) | set(broken))
            # 复做完成且与真实链条吻合的工序，视为已重新接续。
            reconnected = set()
            for done in completions_by_person.get(pid, []):
                real = real_index.get(done["step_index"])
                if (
                    real
                    and real["sample_code"] == done["sample_code"]
                    and real["checkpoint_hash"] == done["checkpoint_hash"]
                    and real["prev_checkpoint_hash"] == done["prev_checkpoint_hash"]
                ):
                    reconnected.add(done["step_index"])
            remaining_redo = sorted(i for i in redo_steps if i not in reconnected)

            if not remaining_redo:
                # 无缺口、无断裂：全部必需工序都由本人完成（或经复做重新接续）。
                outcome = "grant_full"
            elif recognized:
                # 本人有可承认的操作记录，但整项不足或原样件衔接断裂；只承认已有段落，
                # 断裂/缺口工序按 redo_steps 安排复做。
                outcome = "partial_segment"
            else:
                # 名下没有任何可承认工序，整项均须复做。
                outcome = "redo_required"

            decisions[pid] = {
                "person_id": pid,
                "course_id": self.contract.course_id,
                "outcome": outcome,
                "recognized_steps": recognized,
                "redo_steps": remaining_redo,
                "chain_ok": chain_ok,
                "reconnected_steps": sorted(reconnected),
            }

        full = [pid for pid, d in decisions.items() if d["outcome"] == "grant_full"]
        if len(full) > 1:
            raise BindingMismatch(
                "同一样件课程的整项资格不能同时授予两个自然人：" + ",".join(sorted(full))
            )
        self.receipt_book.issue("assessment.adjudicate", "decided")
        return decisions
