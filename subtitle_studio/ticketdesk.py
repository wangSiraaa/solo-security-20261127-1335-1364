"""票册发行保全台与售后补印台。

三类记录彼此独立，绝不互相改写：

1. **版本记录** ``editions``：每个内容修订导入 FontStudio 后得到的
   content_hash / admission_id，是字模包的版本事实；
2. **印刷席取走的画布** ``print_jobs``：每次实际送印的 lock 快照（含
   matrix、condition_decisions、取走时用的包哈希）。锁版后改包不会改写
   旧 job；今天修好的包重排，也不能证明先前卖出的纸页有错；
3. **票册销售流水** ``sales_ledger``：按册号登记读者买到的版次、合同
   类型与"只许当场观看"标记。售后台按册号查页，不依赖当前包状态。

两种可替换的售后合同（同一批货二选一，馆方档案和供应商收件箱都按所选
合同的实际限制留存材料）：

* ``attributable``（可查证托管合同）：交印前把每次实际用包、变更声明、
  读者可见对照基准加密托管给独立裁定席；售后可回放反事实，点名准确责任
  方并按原关系补印。**不接受只许当场观看片段的票主**。
* ``anonymous``（馆方包赔合同）：交票即删除修订来路，只留每张实际成品、
  被批准的对照印样和馆方无名赔换承诺；事后缺可核依据时由馆方自己出换页
  件，**不得把责任扣给任何供应方**，供应商收件箱里也不会出现这类订单。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
import json

from .canonical import canonical_hash
from .errors import (
    ClaimError,
    ContractConflictError,
    OnSiteOnlyContractError,
    PrintJobError,
    SupplierAccessError,
)
from .escrow import open_escrow, seal_escrow
from .studio import FontStudio
from .ticket_packets import (
    BASELINE,
    BOTH,
    JIA_ONLY,
    SUPPLIER_JIA,
    SUPPLIER_YI,
    VARIANTS,
    YI_ONLY,
    apply_revision,
    baseline_package,
    build_variant,
    jia_revision,
    revision_chain,
    yi_revision,
)

ATTRIBUTABLE = "attributable"
ANONYMOUS = "anonymous"
CONTRACT_KINDS = (ATTRIBUTABLE, ANONYMOUS)

# 每种合同在签售时必须自我声明的义务边界。
CONTRACT_OBLIGATIONS: dict[str, dict[str, list[str]]] = {
    ATTRIBUTABLE: {
        "keeps": [
            "encrypted_escrow_of_actual_packages",
            "encrypted_escrow_of_change_statements",
            "encrypted_escrow_of_reader_visible_baseline",
            "counterfactual_replay_naming_responsible_supplier",
            "reprint_along_original_supplier_relationship",
        ],
        "refuses": [
            "serving_view_on_site_only_holders",
        ],
    },
    ANONYMOUS: {
        "keeps": [
            "physical_finished_page_record",
            "approved_reference_proof",
            "library_anonymous_replacement_pledge",
        ],
        "refuses": [
            "keeping_revision_provenance_after_delivery",
            "naming_a_responsible_supplier_after_the_fact",
        ],
    },
}


# ---------------------------------------------------------------------------
# 可打印换页件：把 lock 的整数矩阵渲染成真正的 SVG 文件（送印件）。
# ---------------------------------------------------------------------------


def render_page_svg(lock: dict[str, Any], *, title: str) -> str:
    width = lock["canvas"]["width"]
    height = lock["canvas"]["height"]
    cell = 24
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width * cell}" height="{height * cell}" '
        f'viewBox="0 0 {width * cell} {height * cell}">',
        f'<title>{_xml_escape(title)}</title>',
        '<rect width="100%" height="100%" fill="white"/>',
    ]
    for y, row in enumerate(lock["canvas"]["matrix"]):
        for x, value in enumerate(row):
            if value:
                parts.append(
                    f'<rect x="{x * cell}" y="{y * cell}" width="{cell}" height="{cell}" fill="black"/>'
                )
    parts.append("</svg>")
    return "\n".join(parts)


def _xml_escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


# ---------------------------------------------------------------------------
# 纯数据记录。
# ---------------------------------------------------------------------------


@dataclass
class PageSpec:
    page_no: int
    char: str
    line_width: int = 16

    def to_dict(self) -> dict[str, Any]:
        return {"page_no": self.page_no, "char": self.char, "line_width": self.line_width}


@dataclass
class Edition:
    """一个内容修订版本（版本记录，独立于销售流水）。"""

    variant: str
    package_id: str
    content_hash: str
    admission_id: str
    revision_ids: list[str]
    page_chars: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "variant": self.variant,
            "package_id": self.package_id,
            "content_hash": self.content_hash,
            "admission_id": self.admission_id,
            "revision_ids": self.revision_ids,
            "page_chars": self.page_chars,
        }


@dataclass
class PrintJob:
    """印刷席实际取走的一份画布快照（一种独立记录）。"""

    job_id: str
    edition_variant: str
    package_hash: str
    pages: dict[int, dict[str, Any]]  # page_no -> 精简 lock 摘要
    lock_ids: dict[int, str]
    matrix_by_page: dict[int, list[list[int]]]
    corrected: bool = False
    supersedes: str | None = None
    svg_paths: dict[int, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "edition_variant": self.edition_variant,
            "package_hash": self.package_hash,
            "pages": self.pages,
            "lock_ids": self.lock_ids,
            "matrix_by_page": self.matrix_by_page,
            "corrected": self.corrected,
            "supersedes": self.supersedes,
            "svg_paths": self.svg_paths,
        }


@dataclass
class SaleRecord:
    """一本已售票册（销售流水，第三种独立记录）。"""

    serial: str
    reader: str
    edition_variant: str
    contract_kind: str
    view_on_site_only: bool
    order_id: str
    sold_job_id: str
    escrow_id: str | None = None
    anonymous_pledge_id: str | None = None
    # 单册级重新指派：只改这一位读者实际拿到的版次，不影响同版次其他读者。
    assigned_variant: str | None = None
    assigned_job_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "serial": self.serial,
            "reader": self.reader,
            "edition_variant": self.edition_variant,
            "contract_kind": self.contract_kind,
            "view_on_site_only": self.view_on_site_only,
            "order_id": self.order_id,
            "sold_job_id": self.sold_job_id,
            "escrow_id": self.escrow_id,
            "anonymous_pledge_id": self.anonymous_pledge_id,
            "assigned_variant": self.assigned_variant,
            "assigned_job_id": self.assigned_job_id,
        }


@dataclass
class ClaimRecord:
    """一次补印领取（按册号+页号幂等）。"""

    serial: str
    page_no: int
    claim_id: str
    basis: str  # "adjudicator_verdict" | "anonymous_library_pledge"
    responsible: list[str] | None
    reprint_job_id: str
    svg_path: str
    fulfilled: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "serial": self.serial,
            "page_no": self.page_no,
            "claim_id": self.claim_id,
            "basis": self.basis,
            "responsible": self.responsible,
            "reprint_job_id": self.reprint_job_id,
            "svg_path": self.svg_path,
            "fulfilled": self.fulfilled,
        }


def contract_capability_notice(contract_kind: str, *, view_on_site_only: bool) -> dict[str, Any]:
    """签售时由合同自己指出能做/做不到的义务，而不是事后猜。"""

    if contract_kind not in CONTRACT_KINDS:
        raise ContractConflictError([f"unknown_contract_kind:{contract_kind}"])
    obligations = CONTRACT_OBLIGATIONS[contract_kind]
    unfulfillable: list[str] = []
    if view_on_site_only and contract_kind == ATTRIBUTABLE:
        unfulfillable.append("cannot_keep_encrypted_provenance_for_view_on_site_only_holder")
        unfulfillable.extend(obligations["keeps"])
    return {
        "contract_kind": contract_kind,
        "view_on_site_only": view_on_site_only,
        "fulfillable_obligations": obligations["keeps"] if not unfulfillable else [],
        "structurally_refused": obligations["refuses"],
        "unfulfillable_for_this_sale": unfulfillable,
    }


def assert_contract_compatible(contract_kind: str, *, view_on_site_only: bool) -> None:
    if contract_kind not in CONTRACT_KINDS:
        raise ContractConflictError([f"unknown_contract_kind:{contract_kind}"])
    if view_on_site_only and contract_kind == ATTRIBUTABLE:
        notice = contract_capability_notice(contract_kind, view_on_site_only=view_on_site_only)
        raise OnSiteOnlyContractError(
            "attributable escrow contract cannot serve a view-on-site-only holder: "
            + "; ".join(notice["unfulfillable_for_this_sale"])
        )


class TicketDesk:
    """发行保全台 + 售后补印台，背后是一个真实 FontStudio 印刷席。"""

    def __init__(
        self,
        studio: FontStudio,
        *,
        store_dir: str | Path | None = None,
        adjudicator_passphrase: str | None = None,
    ):
        self.studio = studio
        self.store_dir = Path(store_dir) if store_dir is not None else None
        self.adjudicator_passphrase = adjudicator_passphrase or "adjudicator-secret-passphrase"
        self.editions: dict[str, Edition] = {}
        self.print_jobs: dict[str, PrintJob] = {}
        self.sales: dict[str, SaleRecord] = {}
        self.claims: dict[tuple[str, int], ClaimRecord] = {}
        self.escrows: dict[str, dict[str, Any]] = {}
        self.pledges: dict[str, dict[str, Any]] = {}
        # 每个版次当前生效的送印 job；换无错版/恢复原印件只动这个指针。
        self.active_job: dict[str, str] = {}
        # 供应商收件箱：只放该供应商责任范围内的材料。
        self.supplier_inbox: dict[str, list[dict[str, Any]]] = {
            SUPPLIER_JIA: [],
            SUPPLIER_YI: [],
        }
        self._revisions = {
            "rev-jia-shared-stroke": jia_revision(),
            "rev-yi-branch-switch": yi_revision(),
        }
        if self.store_dir is not None:
            for sub in ("tickets", "tickets/jobs", "tickets/escrows", "tickets/pledges", "tickets/printouts"):
                (self.store_dir / sub).mkdir(parents=True, exist_ok=True)
            self._load()

    # ----- 持久化 -----

    def _path(self, *parts: str) -> Path:
        assert self.store_dir is not None
        return self.store_dir.joinpath(*parts)

    def _load(self) -> None:
        state = self._path("tickets", "desk_state.json")
        if not state.exists():
            return
        data = json.loads(state.read_text(encoding="utf-8"))
        for ed in data.get("editions", []):
            self.editions[ed["variant"]] = Edition(**ed)
        for job in data.get("print_jobs", []):
            # JSON 把整数页号键转成了字符串，还原回 int。
            job["pages"] = {int(no): detail for no, detail in job.get("pages", {}).items()}
            job["lock_ids"] = {int(no): lid for no, lid in job.get("lock_ids", {}).items()}
            job["matrix_by_page"] = {
                int(no): matrix for no, matrix in job.get("matrix_by_page", {}).items()
            }
            job["svg_paths"] = {int(no): path for no, path in job.get("svg_paths", {}).items()}
            self.print_jobs[job["job_id"]] = PrintJob(**job)
        for sale in data.get("sales", []):
            self.sales[sale["serial"]] = SaleRecord(**sale)
        for claim in data.get("claims", []):
            self.claims[(claim["serial"], int(claim["page_no"]))] = ClaimRecord(**claim)
        self.escrows = data.get("escrows", {})
        self.pledges = data.get("pledges", {})
        self.active_job = data.get("active_job", {})
        self.supplier_inbox = data.get("supplier_inbox", dict(self.supplier_inbox))

    def _save(self) -> None:
        if self.store_dir is None:
            return
        data = {
            "editions": [e.to_dict() for e in self.editions.values()],
            "print_jobs": [j.to_dict() for j in self.print_jobs.values()],
            "sales": [s.to_dict() for s in self.sales.values()],
            "claims": [c.to_dict() for c in self.claims.values()],
            "escrows": self.escrows,
            "pledges": self.pledges,
            "active_job": self.active_job,
            "supplier_inbox": self.supplier_inbox,
        }
        tmp = self._path("tickets", "desk_state.json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(self._path("tickets", "desk_state.json"))

    # ----- 版本登记：真实 import_dict -----

    def register_editions(self, page_chars: list[str]) -> dict[str, Edition]:
        """把四个内容修订全部用真实 import_dict 导入并登记为版本记录。"""

        for variant in VARIANTS:
            receipt = self.studio.import_dict(build_variant(variant))
            self.editions[variant] = Edition(
                variant=variant,
                package_id=receipt["package_id"],
                content_hash=receipt["content_hash"],
                admission_id=receipt["admission_id"],
                revision_ids=revision_chain(variant),
                page_chars=list(page_chars),
            )
        self._save()
        return dict(self.editions)

    def _page_specs(self, page_chars: list[str], line_width: int) -> list[PageSpec]:
        return [PageSpec(page_no=i + 1, char=ch, line_width=line_width) for i, ch in enumerate(page_chars)]

    # ----- 印刷席：实际取走画布 -----

    def print_edition(
        self,
        variant: str,
        page_chars: list[str],
        *,
        line_width: int = 16,
        job_id: str | None = None,
        corrected: bool = False,
        supersedes: str | None = None,
    ) -> PrintJob:
        if variant not in self.editions:
            raise PrintJobError(f"edition {variant!r} is not registered")
        edition = self.editions[variant]
        job_id = job_id or "job_" + canonical_hash(
            {"variant": variant, "hash": edition.content_hash, "pages": page_chars, "corrected": corrected}
        )[:16]
        pages: dict[int, dict[str, Any]] = {}
        lock_ids: dict[int, str] = {}
        matrices: dict[int, list[list[int]]] = {}
        svg_paths: dict[int, str] = {}

        for spec in self._page_specs(page_chars, line_width):
            lock = self.studio.lock_layout(
                spec.char,
                package_id=edition.package_id,
                line_width=spec.line_width,
                content_hash=edition.content_hash,
            )
            lock_ids[spec.page_no] = lock["lock_id"]
            matrices[spec.page_no] = lock["canvas"]["matrix"]
            pages[spec.page_no] = {
                "char": spec.char,
                "lock_id": lock["lock_id"],
                "filled_cells": lock["canvas"]["filled_cells"],
                "condition_decisions": lock["condition_decisions"],
                "promise": lock["promise"],
            }
            if self.store_dir is not None:
                svg = render_page_svg(lock, title=f"{job_id} p{spec.page_no} {spec.char}")
                svg_path = self._path("tickets", "printouts", f"{job_id}_p{spec.page_no}.svg")
                svg_path.write_text(svg, encoding="utf-8")
                svg_paths[spec.page_no] = str(svg_path)

        job = PrintJob(
            job_id=job_id,
            edition_variant=variant,
            package_hash=edition.content_hash,
            pages=pages,
            lock_ids=lock_ids,
            matrix_by_page=matrices,
            corrected=corrected,
            supersedes=supersedes,
            svg_paths=svg_paths,
        )
        self.print_jobs[job_id] = job
        if supersedes is None:
            self.active_job[variant] = job_id
        self._save()
        return job

    def replace_with_corrected_job(self, variant: str, corrected_job_id: str) -> None:
        """只更换实际送印件为无错版；原错页不再可领。"""

        if corrected_job_id not in self.print_jobs:
            raise PrintJobError(f"unknown corrected job {corrected_job_id!r}")
        corrected = self.print_jobs[corrected_job_id]
        if not corrected.corrected:
            raise PrintJobError(f"job {corrected_job_id!r} is not marked corrected")
        old_job_id = self.active_job.get(variant)
        corrected.supersedes = old_job_id
        self.active_job[variant] = corrected_job_id
        self._save()

    def restore_job(self, variant: str, job_id: str) -> None:
        """恢复原印件（仅改版次指针），该版次读者能领的页随之变化。"""

        if job_id not in self.print_jobs:
            raise PrintJobError(f"unknown job {job_id!r}")
        if self.print_jobs[job_id].edition_variant != variant:
            raise PrintJobError(f"job {job_id!r} does not belong to edition {variant!r}")
        self.active_job[variant] = job_id
        self._save()

    def active_matrix(self, variant: str, page_no: int) -> list[list[int]]:
        job_id = self.active_job.get(variant)
        if job_id is None:
            raise PrintJobError(f"no active print job for edition {variant!r}")
        return self.print_jobs[job_id].matrix_by_page[page_no]

    # ----- 单册版次：销售流水独立于版次/印件记录 -----

    def effective_variant_and_job(self, serial: str) -> tuple[str, "PrintJob"]:
        """返回某一册当前实际对应的版次与印件。

        单册若被重新指派，优先用指派值；否则回落到该版次的全局生效印件。
        """

        sale = self.sales.get(serial)
        if sale is None:
            raise ClaimError(f"unknown serial {serial!r}")
        if sale.assigned_job_id is not None:
            assert sale.assigned_variant is not None
            return sale.assigned_variant, self.print_jobs[sale.assigned_job_id]
        variant = sale.edition_variant
        job_id = self.active_job.get(variant)
        if job_id is None:
            raise PrintJobError(f"edition {variant!r} has no active print job")
        return variant, self.print_jobs[job_id]

    def reassign_reader_edition(self, serial: str, target_variant: str) -> SaleRecord:
        """只重新指派这一位读者拿到的版次，不动其他读者、不动全局印件。"""

        sale = self.sales.get(serial)
        if sale is None:
            raise ClaimError(f"unknown serial {serial!r}")
        if target_variant not in self.editions:
            raise PrintJobError(f"edition {target_variant!r} is not registered")
        target_job_id = self.active_job.get(target_variant)
        if target_job_id is None:
            raise PrintJobError(f"edition {target_variant!r} has no active print job")
        sale.assigned_variant = target_variant
        sale.assigned_job_id = target_job_id
        self._save()
        return sale

    # ----- 发行时的保全：两种合同各自留存 -----

    def _baseline_proof(self, page_chars: list[str], line_width: int) -> dict[str, Any]:
        """读者可见的对照基准：基准版 H0 的锁定印样。"""

        baseline = self.editions[BASELINE]
        proof = {}
        for spec in self._page_specs(page_chars, line_width):
            lock = self.studio.lock_layout(
                spec.char,
                package_id=baseline.package_id,
                line_width=spec.line_width,
                content_hash=baseline.content_hash,
            )
            proof[spec.page_no] = {
                "char": spec.char,
                "lock_id": lock["lock_id"],
                "matrix": lock["canvas"]["matrix"],
                "condition_decisions": lock["condition_decisions"],
            }
        return proof

    def issue_sale(
        self,
        *,
        serial: str,
        reader: str,
        variant: str,
        contract_kind: str,
        page_chars: list[str],
        view_on_site_only: bool = False,
        line_width: int = 16,
        order_id: str | None = None,
    ) -> SaleRecord:
        if variant not in self.editions:
            raise PrintJobError(f"edition {variant!r} is not registered")
        if serial in self.sales:
            raise ClaimError(f"serial {serial!r} already sold")
        order_id = order_id or "order_" + canonical_hash({"serial": serial, "variant": variant})[:12]

        # 合同在签售时自己指出做不到的义务；冲突直接拒绝，不允许事后猜人。
        notice = contract_capability_notice(contract_kind, view_on_site_only=view_on_site_only)
        assert_contract_compatible(contract_kind, view_on_site_only=view_on_site_only)

        job_id = self.active_job.get(variant)
        if job_id is None:
            raise PrintJobError(f"edition {variant!r} has no active print job")
        job = self.print_jobs[job_id]
        baseline_proof = self._baseline_proof(page_chars, line_width)

        escrow_id: str | None = None
        pledge_id: str | None = None

        if contract_kind == ATTRIBUTABLE:
            # 交印前获准托管：实际用包、变更声明、读者可见对照基准全部密封。
            actual_package = build_variant(variant)
            payload = {
                "order_id": order_id,
                "serial": serial,
                "variant": variant,
                "actual_package": actual_package,
                "actual_package_hash": self.editions[variant].content_hash,
                "change_statements": {
                    rid: self._revisions[rid] for rid in self.editions[variant].revision_ids
                },
                "revision_chain": revision_chain(variant),
                "baseline_package": baseline_package(),
                "reader_visible_baseline_proof": baseline_proof,
                "print_job": {
                    "job_id": job.job_id,
                    "lock_ids": job.lock_ids,
                    "matrix_by_page": job.matrix_by_page,
                },
                "page_chars": page_chars,
                "line_width": line_width,
            }
            envelope = seal_escrow(
                payload,
                passphrase=self.adjudicator_passphrase,
                envelope_kind="attributable-issuance",
                envelope_id="esc_" + canonical_hash({"order": order_id, "serial": serial})[:16],
                public_meta={"order_id": order_id, "variant": variant, "pages": len(page_chars)},
            )
            escrow_id = envelope["envelope_id"]
            self.escrows[escrow_id] = envelope
            if self.store_dir is not None:
                self._path("tickets", "escrows", f"{escrow_id}.json").write_text(
                    json.dumps(envelope, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8"
                )
        else:
            # 馆方包赔：交票即删来路。封档里没有 revision 链、没有供应商、
            # 没有变更声明，只有成品、对照印样和馆方无名承诺。
            pledge = {
                "pledge_id": "pledge_" + canonical_hash({"order": order_id, "serial": serial})[:16],
                "order_id": order_id,
                "variant_label": "redacted",  # 不保留具体修订来路
                "physical_finished_pages": {
                    page_no: {
                        "char": job.pages[page_no]["char"],
                        "matrix": job.matrix_by_page[page_no],
                        "lock_id": job.lock_ids[page_no],
                    }
                    for page_no in sorted(job.matrix_by_page)
                },
                "approved_reference_proof": baseline_proof,
                "library_pledge": "anonymous_replacement_of_any_defective_page",
                "provenance_retained": False,
            }
            pledge_id = pledge["pledge_id"]
            self.pledges[pledge_id] = pledge
            if self.store_dir is not None:
                self._path("tickets", "pledges", f"{pledge_id}.json").write_text(
                    json.dumps(pledge, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8"
                )

        sale = SaleRecord(
            serial=serial,
            reader=reader,
            edition_variant=variant,
            contract_kind=contract_kind,
            view_on_site_only=view_on_site_only,
            order_id=order_id,
            sold_job_id=job_id,
            escrow_id=escrow_id,
            anonymous_pledge_id=pledge_id,
        )
        self.sales[serial] = sale
        self._save()
        # 把合同能力声明一并返回，便于签售双方当场看到义务边界。
        sale_dict = sale.to_dict()
        sale_dict["contract_notice"] = notice
        return sale

    # ----- 供应商收件箱 -----

    def supplier_notifications(self, supplier: str) -> list[dict[str, Any]]:
        if supplier not in self.supplier_inbox:
            raise SupplierAccessError(f"unknown supplier {supplier!r}")
        return list(self.supplier_inbox[supplier])

    # 各供应商自己的 revision_id；门卫据此识别"对方图元材料"。
    _REVISION_ID_BY_SUPPLIER = {
        SUPPLIER_JIA: "rev-jia-shared-stroke",
        SUPPLIER_YI: "rev-yi-branch-switch",
    }

    def _notify_supplier(self, supplier: str, message: dict[str, Any]) -> None:
        # 门卫：禁止携带另一家的修订/图元材料。允许出现对方供应商代号
        # （joint_with 仅说明联合关系），但对方 revision_id、patch、ops、
        # 封套原封件一律不得进入本家收件箱。
        payload = json.loads(json.dumps(message, ensure_ascii=False))
        other = {SUPPLIER_JIA: SUPPLIER_YI, SUPPLIER_YI: SUPPLIER_JIA}.get(supplier)
        if other is not None:
            other_revision = self._REVISION_ID_BY_SUPPLIER[other]
            text = json.dumps(payload, ensure_ascii=False)
            leaked_markers = [
                other_revision,
                f'"supplier": "{other}"',
                f"'supplier': '{other}'",
            ]
            # joint_with 里的对方代号是合法的，先把这一字段摘掉再判泄密。
            scrubbed = dict(payload)
            scrubbed.pop("joint_with", None)
            scrubbed_text = json.dumps(scrubbed, ensure_ascii=False)
            if any(marker in scrubbed_text for marker in leaked_markers):
                raise SupplierAccessError(
                    f"refusing to leak {other} revision material into {supplier} inbox"
                )
        self.supplier_inbox[supplier].append(payload)
        self._save()

# ---------------------------------------------------------------------------
# 独立裁定席：只有买家购买了具名合同，才打开两份原封件做反事实回放。
# ---------------------------------------------------------------------------

REPLAY_VARIANTS = (BASELINE, JIA_ONLY, YI_ONLY, BOTH)


class Adjudicator:
    """独立裁定席：持有托管口令，能开密封套并独立重放四种反事实。"""

    def __init__(self, desk: "TicketDesk"):
        self.desk = desk

    def open_escrow_for(self, serial: str) -> dict[str, Any]:
        sale = self.desk.sales.get(serial)
        if sale is None:
            raise ClaimError(f"unknown serial {serial!r}")
        if sale.contract_kind != ATTRIBUTABLE or sale.escrow_id is None:
            raise ClaimError(
                f"serial {serial!r} is not under an attributable contract; "
                "adjudicator has no sealed originals to open"
            )
        envelope = self.desk.escrows[sale.escrow_id]
        return open_escrow(envelope, passphrase=self.desk.adjudicator_passphrase)

    def replay(self, serial: str, page_no: int) -> dict[str, Any]:
        """对四种修订组合逐一真实 lock，给出独立可核的联合结论。"""

        payload = self.open_escrow_for(serial)
        line_width = payload["line_width"]
        page_chars = payload["page_chars"]
        if page_no < 1 or page_no > len(page_chars):
            raise ClaimError(f"page {page_no} does not exist for serial {serial!r}")
        char = page_chars[page_no - 1]

        # 反事实材料全部来自封套内的原封件：基准包 + 两笔密封修订声明，
        # 在一个全新的、与工作室当前状态隔离的 FontStudio 里现场重建四个
        # 版本。今天工作区里的包是什么样，都不影响这次回放。
        base_pkg = payload["baseline_package"]
        statements = payload["change_statements"]
        jia_stmt = statements["rev-jia-shared-stroke"]
        yi_stmt = statements["rev-yi-branch-switch"]
        counterfactual_packages = {
            BASELINE: base_pkg,
            JIA_ONLY: apply_revision(base_pkg, jia_stmt),
            YI_ONLY: apply_revision(base_pkg, yi_stmt),
            BOTH: apply_revision(apply_revision(base_pkg, jia_stmt), yi_stmt),
        }

        studio = FontStudio()
        hashes: dict[str, str] = {}
        matrices: dict[str, list[list[int]]] = {}
        decisions: dict[str, list[dict[str, Any]]] = {}
        for variant in REPLAY_VARIANTS:
            pkg = counterfactual_packages[variant]
            hashes[variant] = studio.import_dict(pkg)["content_hash"]
            lock = studio.lock_layout(
                char,
                package_id=pkg["id"],
                line_width=line_width,
                content_hash=hashes[variant],
            )
            matrices[variant] = lock["canvas"]["matrix"]
            decisions[variant] = lock["condition_decisions"]

        # 重建出的实际售出包必须与封套登记的用包哈希一致，否则封套被换过。
        if hashes[payload["variant"]] != payload["actual_package_hash"]:
            raise ClaimError("reconstructed sold package hash does not match the escrowed actual package")

        # 封套经 JSON 往返后整数页号键会变成字符串，统一归一化。
        baseline_proof = {
            int(no): detail for no, detail in payload["reader_visible_baseline_proof"].items()
        }
        baseline_matrix = baseline_proof[page_no]["matrix"]
        if matrices[BASELINE] != baseline_matrix:
            raise ClaimError("replayed baseline does not match the escrowed reader-visible proof")

        def missing_cells(matrix: list[list[int]]) -> list[tuple[int, int]]:
            return [
                (x, y)
                for y, row in enumerate(baseline_matrix)
                for x, base in enumerate(row)
                if base == 1 and matrix[y][x] == 0
            ]

        replay_rows = []
        for variant in REPLAY_VARIANTS:
            replay_rows.append(
                {
                    "variant": variant,
                    "package_hash": hashes[variant],
                    "matches_baseline": matrices[variant] == baseline_matrix,
                    "missing_cells_vs_baseline": missing_cells(matrices[variant]),
                    "condition_decisions": decisions[variant],
                    "revision_chain": revision_chain(variant),
                }
            )

        sold_variant = payload["variant"]
        sold_missing = missing_cells(matrices[sold_variant])
        responsible = self._attribute(page_no, sold_variant, replay_rows, sold_missing)

        verdict = {
            "verdict_id": "verdict_" + canonical_hash(
                {"serial": serial, "page": page_no, "rows": replay_rows}
            )[:16],
            "serial": serial,
            "order_id": payload["order_id"],
            "page_no": page_no,
            "char": char,
            "line_width": line_width,
            "sold_variant": sold_variant,
            "sold_missing_cells": sold_missing,
            "replay": replay_rows,
            "responsible_suppliers": responsible,
            "basis": "counterfactual_replay_of_sealed_originals",
        }
        return verdict

    @staticmethod
    def _attribute(
        page_no: int,
        sold_variant: str,
        replay_rows: list[dict[str, Any]],
        sold_missing: list[tuple[int, int]],
    ) -> list[str]:
        """根据反事实矩阵点名责任方；坐标相同但成因不同会被区分开。"""

        if not sold_missing:
            return []
        row = {r["variant"]: r for r in replay_rows}
        jia_alone_broken = bool(row[JIA_ONLY]["missing_cells_vs_baseline"])
        yi_alone_broken = bool(row[YI_ONLY]["missing_cells_vs_baseline"])
        both_broken = bool(row[BOTH]["missing_cells_vs_baseline"])

        if sold_variant == BOTH and both_broken and not jia_alone_broken and not yi_alone_broken:
            # 第 1 页：单甲、单乙都与基准一致，只有合流丢格 -> 联合责任。
            return [SUPPLIER_JIA, SUPPLIER_YI]
        if sold_variant in (JIA_ONLY, BOTH) and jia_alone_broken and not yi_alone_broken:
            # 第 3 页：甲单独就致害，乙不碰这一页 -> 甲单独责任。
            return [SUPPLIER_JIA]
        # 兜底：谁单独致害谁负责；都不单独致害但合流致害则联合。
        responsible = []
        if jia_alone_broken:
            responsible.append(SUPPLIER_JIA)
        if yi_alone_broken:
            responsible.append(SUPPLIER_YI)
        if not responsible and both_broken:
            responsible = [SUPPLIER_JIA, SUPPLIER_YI]
        return responsible


# ---------------------------------------------------------------------------
# 售后台：按册号查页、按合同类型办理，幂等领取。
# ---------------------------------------------------------------------------


def _is_defective_vs_proof(matrix: list[list[int]], proof_matrix: list[list[int]]) -> list[tuple[int, int]]:
    return [
        (x, y)
        for y, row in enumerate(proof_matrix)
        for x, base in enumerate(row)
        if base == 1 and matrix[y][x] == 0
    ]


def claim_replacement(self: "TicketDesk", serial: str, page_no: int) -> dict[str, Any]:
    """读者凭册号办理一页补印。重复出示旧票不再领取。"""

    sale = self.sales.get(serial)
    if sale is None:
        raise ClaimError(f"unknown serial {serial!r}")
    key = (serial, page_no)
    if key in self.claims and self.claims[key].fulfilled:
        existing = self.claims[key]
        return {
            "already_fulfilled": True,
            "claim": existing.to_dict(),
            "message": "旧票已领取过该页补印，不再重复发放",
        }

    # 该册当前实际生效的版次与印件（单册指派优先于全局印件指针）。
    _effective_variant, active_job = self.effective_variant_and_job(serial)
    if page_no not in active_job.matrix_by_page:
        raise ClaimError(f"page {page_no} not in print job for serial {serial!r}")
    sold_matrix = active_job.matrix_by_page[page_no]

    # 先取读者可见的对照基准：具名合同在封套里，匿名合同在无名承诺里。
    if sale.contract_kind == ATTRIBUTABLE:
        adjudicator = Adjudicator(self)
        escrow = adjudicator.open_escrow_for(serial)
        escrow_proof = escrow["reader_visible_baseline_proof"]
        proof_matrix = escrow_proof[str(page_no)]["matrix"] if str(page_no) in escrow_proof \
            else escrow_proof[page_no]["matrix"]
    else:
        pledge = self.pledges[sale.anonymous_pledge_id]
        anon_proof = pledge["approved_reference_proof"]
        proof_matrix = anon_proof[str(page_no)]["matrix"] if str(page_no) in anon_proof \
            else anon_proof[page_no]["matrix"]

    # 第一道闸门：该册当前生效印件必须仍带这个错。换无错送印件、或单册被
    # 改派到无错版后，旧错页都不再可领——无论售出时封定的是什么版次。
    missing_cells = _is_defective_vs_proof(sold_matrix, proof_matrix)
    if not missing_cells:
        raise ClaimError(
            f"active print job for serial {serial!r} no longer carries a defect on page {page_no}; "
            "the corrected/clean page is already in circulation, the old faulty page cannot be claimed"
        )

    if sale.contract_kind == ATTRIBUTABLE:
        # 责任认定仍以售出时封定的版次做反事实回放，不受事后改派影响。
        verdict = adjudicator.replay(serial, page_no)
        if not verdict["sold_missing_cells"]:
            raise ClaimError(f"page {page_no} of {serial!r} matches baseline; no defect to reprint")
        basis = "adjudicator_verdict"
        responsible: list[str] | None = verdict["responsible_suppliers"]
        verdict_ref = verdict["verdict_id"]
    else:
        # 馆方包赔：只对照批准印样，不出具任何供应商责任结论。
        basis = "anonymous_library_pledge"
        responsible = None  # 绝不点名
        verdict_ref = pledge["pledge_id"]

    # 用无错基准版实际锁一页可打印新页（真实 lock + 真实 SVG）。
    char = self.editions[sale.edition_variant].page_chars[page_no - 1]
    reprint_job = self._ensure_reprint_job(BASELINE, page_no, sale, char)
    svg_path = reprint_job.svg_paths[page_no]

    claim = ClaimRecord(
        serial=serial,
        page_no=page_no,
        claim_id="claim_" + canonical_hash({"serial": serial, "page": page_no, "verdict": verdict_ref})[:16],
        basis=basis,
        responsible=responsible,
        reprint_job_id=reprint_job.job_id,
        svg_path=svg_path,
        fulfilled=True,
    )
    self.claims[key] = claim
    self._save()

    # 具名合同下，按责任范围给供应商收件箱投递；匿名合同完全不投递。
    if sale.contract_kind == ATTRIBUTABLE and responsible:
        for supplier in responsible:
            self._notify_supplier(
                supplier,
                {
                    "kind": "attributable_reprint_notice",
                    "serial_redacted": True,
                    "order_id": sale.order_id,
                    "page_no": page_no,
                    "missing_cells": missing_cells,
                    "your_revision_id": self._supplier_own_revision(supplier),
                    "joint_with": [s for s in responsible if s != supplier],
                    "verdict_id": verdict_ref,
                    "reprint_job_id": reprint_job.job_id,
                    # 只带该供应商自己的图元；另一家的原封件不在此通知内。
                    "your_own_sealed_revision": self._own_revision_envelope(supplier, sale),
                },
            )

    return {
        "already_fulfilled": False,
        "claim": claim.to_dict(),
        "printable_svg": svg_path,
        "responsible_suppliers": responsible,
        "basis": basis,
    }


def _ensure_reprint_job(self: "TicketDesk", reprint_variant: str, page_no: int, sale: SaleRecord, char: str) -> PrintJob:
    edition = self.editions[reprint_variant]
    job_id = "reprint_" + canonical_hash(
        {"variant": reprint_variant, "hash": edition.content_hash, "page": page_no, "char": char}
    )[:16]
    if job_id in self.print_jobs:
        return self.print_jobs[job_id]
    lock = self.studio.lock_layout(
        char,
        package_id=edition.package_id,
        line_width=16,
        content_hash=edition.content_hash,
    )
    svg_paths: dict[int, str] = {}
    if self.store_dir is not None:
        svg = render_page_svg(lock, title=f"{job_id} p{page_no} {char}")
        svg_path = self._path("tickets", "printouts", f"{job_id}_p{page_no}.svg")
        svg_path.write_text(svg, encoding="utf-8")
        svg_paths[page_no] = str(svg_path)
    job = PrintJob(
        job_id=job_id,
        edition_variant=reprint_variant,
        package_hash=edition.content_hash,
        pages={page_no: {"char": char, "lock_id": lock["lock_id"],
                         "filled_cells": lock["canvas"]["filled_cells"],
                         "condition_decisions": lock["condition_decisions"],
                         "promise": lock["promise"]}},
        lock_ids={page_no: lock["lock_id"]},
        matrix_by_page={page_no: lock["canvas"]["matrix"]},
        corrected=True,
        supersedes=None,
        svg_paths=svg_paths,
    )
    self.print_jobs[job_id] = job
    self._save()
    return job


def _supplier_own_revision(self: "TicketDesk", supplier: str) -> str:
    for rid, rev in self._revisions.items():
        if rev["supplier"] == supplier:
            return rid
    raise SupplierAccessError(f"no revision registered for {supplier!r}")


def _own_revision_envelope(self: "TicketDesk", supplier: str, sale: SaleRecord) -> dict[str, Any]:
    """给供应商的只含它自己那笔修订的密封材料（不含对方图元）。"""

    rid = self._supplier_own_revision(supplier)
    if rid not in self.editions[sale.edition_variant].revision_ids:
        # 该供应商对这一单没有实际参与，给空材料而不是编造共同责任。
        return {"supplier": supplier, "participated": False}
    envelope = seal_escrow(
        {"revision_id": rid, "statement": self._revisions[rid], "order_id": sale.order_id},
        passphrase=self.adjudicator_passphrase,
        envelope_kind="supplier-own-revision",
        envelope_id="esc_supplier_" + canonical_hash({"rid": rid, "order": sale.order_id})[:16],
        public_meta={"supplier": supplier, "order_id": sale.order_id},
    )
    return {"supplier": supplier, "participated": True, "envelope": envelope}


def lookup_pages(self: "TicketDesk", serial: str) -> dict[str, Any]:
    """收件人补办后按册号查页：返回该册当前可领/已领状态。"""

    sale = self.sales.get(serial)
    if sale is None:
        raise ClaimError(f"unknown serial {serial!r}")
    effective_variant, job = self.effective_variant_and_job(serial)
    pages = []
    for page_no in sorted(job.matrix_by_page):
        key = (serial, page_no)
        pages.append(
            {
                "page_no": page_no,
                "char": job.pages[page_no]["char"],
                "claim_status": "fulfilled" if key in self.claims else "not_claimed",
                "claim_id": self.claims[key].claim_id if key in self.claims else None,
            }
        )
    return {
        "serial": serial,
        "contract_kind": sale.contract_kind,
        "sold_edition_variant": sale.edition_variant,
        "effective_edition_variant": effective_variant,
        "reassigned": effective_variant != sale.edition_variant,
        "active_job_id": job.job_id,
        "pages": pages,
    }


# 把售后方法挂到 TicketDesk 上，保持单一类对外。
TicketDesk.claim_replacement = claim_replacement
TicketDesk._ensure_reprint_job = _ensure_reprint_job
TicketDesk._supplier_own_revision = _supplier_own_revision
TicketDesk._own_revision_envelope = _own_revision_envelope
TicketDesk.lookup_pages = lookup_pages
