"""设备事件接入与人工协助请求接管。

规则落点：
1. 只接受设备已核定事件，按设备任务号登记终态标签；
2. 两处合法设备迟到上传同一尝试/同一协助请求只处理一次——按
   设备任务号去重，按 (账户, 请求号) 合并来源回执；
3. 账号只在本发行域有效：请求身份引用另域发行事件时拒绝该单；
4. 两个登录渠道同日共用一次用户主动申请的人工协助——同账户同日
   只保留一个待办工单，后续来源并为回执；
5. 已办人工协助之后原设备报告的旧失败不得把已办事件重新排上
   第二辆支持车（success_of_prior_help / 已关闭工单双重防护）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .events import (
    AssistanceCase,
    CaseStatus,
    DeviceOutcome,
    IngestionStatus,
    RawRequest,
)
from .identity import AccountId


@dataclass(frozen=True)
class CompletedHelp:
    """一笔已完成的人工协助（如样本中的 April-closed 覆盖 M0）。"""

    help_id: str
    person: str
    done_minute: int
    covers_request: str


@dataclass(frozen=True)
class IngestionResult:
    status: IngestionStatus
    case: AssistanceCase | None
    detail: str


@dataclass
class IntakeService:
    """本地接入服务，持有设备事件台账与当日工单。"""

    date: str
    _outcomes: dict[str, DeviceOutcome] = field(default_factory=dict)
    _completed_helps: dict[str, CompletedHelp] = field(default_factory=dict)
    _cases_by_request: dict[str, AssistanceCase] = field(default_factory=dict)
    _open_case_by_account: dict[AccountId, AssistanceCase] = field(default_factory=dict)
    # 来源回执幂等键：(来源, 请求号) 只接收一次
    _seen_receipts: set[tuple[str, str]] = field(default_factory=set)
    _seq: int = 0

    # ---- 设备侧注册 -------------------------------------------------

    def register_outcome(self, outcome: DeviceOutcome) -> None:
        """登记一个设备已核定的终态事件（重复任务号忽略）。"""

        if outcome.event_id in self._outcomes:
            return
        self._outcomes[outcome.event_id] = outcome

    def register_completed_help(self, help_record: CompletedHelp) -> None:
        """登记一笔已完成人工协助。"""

        self._completed_helps[help_record.help_id] = help_record

    @property
    def outcomes(self) -> dict[str, DeviceOutcome]:
        return dict(self._outcomes)

    @property
    def completed_helps(self) -> dict[str, CompletedHelp]:
        return dict(self._completed_helps)

    # ---- 现场回执接入 -----------------------------------------------

    def ingest(self, raw: RawRequest) -> IngestionResult:
        """对齐来源回执与设备任务号，返回处置结果。"""

        # 规则 2：同一来源的同一请求号是迟到副本，只处理一次。
        receipt_key = (raw.origin, raw.request_id)
        if receipt_key in self._seen_receipts:
            return IngestionResult(
                IngestionStatus.DUPLICATE,
                self._cases_by_request.get(raw.request_id),
                f"{raw.origin} 的 {raw.request_id} 为已处理回执的迟到副本",
            )
        self._seen_receipts.add(receipt_key)

        # 规则 1：必须能对齐到设备已核定的任务号。
        outcome = self._outcomes.get(raw.auth_event_id)
        if outcome is None:
            return IngestionResult(
                IngestionStatus.UNKNOWN_EVENT,
                None,
                f"设备任务号 {raw.auth_event_id} 未登记，拒绝接入",
            )

        # 规则 3：账号只在本发行域有效；另域发行事件不派该单。
        if outcome.account != raw.account:
            return IngestionResult(
                IngestionStatus.FOREIGN_DOMAIN,
                None,
                (
                    f"请求身份 {raw.account} 引用了另域发行事件 "
                    f"{outcome.event_id}（归属 {outcome.account}）"
                ),
            )

        # 规则 5a：该请求已被一笔已完成人工协助覆盖（如 M0）。
        covered = self._find_covering_help(raw)
        if covered is not None:
            case = self._close_request(raw, covered)
            return IngestionResult(
                IngestionStatus.CLOSED,
                case,
                f"{raw.request_id} 已由已办协助 {covered.help_id} 覆盖，绝不重排",
            )

        # 规则 5b：设备事件本身印证早前已办协助，其后的旧失败不再立单。
        if self._is_stale_failure(outcome, raw):
            closed_case = self._cases_by_request.get(raw.request_id)
            note = (
                f"设备事件 {outcome.event_id} 印证已办协助 "
                f"{outcome.success_of_prior_help}，旧失败不重排"
            )
            if closed_case is not None and note not in closed_case.notes:
                closed_case.notes.append(note)
            return IngestionResult(
                IngestionStatus.CLOSED,
                closed_case,
                note,
            )

        # 本人未表达协助意愿：只留记录，不占名额、不立待办。
        if not raw.want_support:
            return IngestionResult(
                IngestionStatus.NO_WILLINGNESS,
                None,
                f"{raw.person} 未表达协助意愿，仅登记请求记录",
            )

        existing = self._cases_by_request.get(raw.request_id)
        if existing is not None:
            # 规则 2：同请求号的第二个合法来源（J2 之于 J）并入同单。
            if existing.status == CaseStatus.OPEN:
                existing.origins.add(raw.origin)
                existing.latest_minute = max(existing.latest_minute, raw.minute)
                existing.merged_requests.append(raw.origin)
                return IngestionResult(
                    IngestionStatus.MERGED,
                    existing,
                    f"{raw.origin} 并入既有工单 {raw.request_id}，不重复占上门容量",
                )
            return IngestionResult(
                IngestionStatus.CLOSED,
                existing,
                f"{raw.request_id} 已关闭（{existing.status.value}），不重排",
            )

        # 规则 4：同账户同日第二个请求号（另一登录渠道）共用一次协助。
        open_case = self._open_case_by_account.get(raw.account)
        if open_case is not None:
            open_case.merged_requests.append(raw.request_id)
            open_case.origins.add(raw.origin)
            open_case.latest_minute = max(open_case.latest_minute, raw.minute)
            self._cases_by_request[raw.request_id] = open_case
            return IngestionResult(
                IngestionStatus.MERGED,
                open_case,
                (
                    f"账户 {raw.account} 当日已在协助中，{raw.request_id} 经 "
                    f"{raw.origin} 并入同一趟人工协助"
                ),
            )

        # 规则 1+4：立一个真实待办工单。
        self._seq += 1
        case = AssistanceCase(
            request_id=raw.request_id,
            account=raw.account,
            person=raw.person,
            auth_event_id=raw.auth_event_id,
            origins={raw.origin},
            latest_minute=raw.minute,
            want_support=True,
            status=CaseStatus.OPEN,
            sequence=self._seq,
            language=raw.language,
            location=raw.location,
            window=raw.window,
            ticket=raw.ticket,
        )
        self._cases_by_request[raw.request_id] = case
        self._open_case_by_account[raw.account] = case
        return IngestionResult(
            IngestionStatus.ACCEPTED,
            case,
            f"{raw.request_id} 经 {raw.origin} 立为待办工单",
        )

    # ---- 查询 -------------------------------------------------------

    @property
    def cases(self) -> list[AssistanceCase]:
        """按立单顺序返回全部工单（含已关闭/并入项）。"""

        seen: set[int] = set()
        ordered = sorted(
            self._cases_by_request.values(),
            key=lambda c: (c.sequence, c.request_id),
        )
        unique: list[AssistanceCase] = []
        for case in ordered:
            if id(case) not in seen:
                seen.add(id(case))
                unique.append(case)
        return unique

    def open_cases(self) -> list[AssistanceCase]:
        return [c for c in self.cases if c.status == CaseStatus.OPEN]

    # ---- 内部规则 ---------------------------------------------------

    def _find_covering_help(self, raw: RawRequest) -> CompletedHelp | None:
        for help_record in self._completed_helps.values():
            if help_record.covers_request == raw.request_id:
                return help_record
        return None

    def _is_stale_failure(self, outcome: DeviceOutcome, raw: RawRequest) -> bool:
        """设备事件印证已办协助，且旧失败指向的正是被覆盖的那个请求。

        同一设备事件上之后产生的新申请（如 X1 上的 M1）不受影响：
        已办协助 April-closed 只覆盖 M0，旧失败只能“复活”M0，而 M0
        已在覆盖检查中关单，绝不会被排上第二辆车。
        """

        if not outcome.success_of_prior_help:
            return False
        help_record = self._completed_helps.get(outcome.success_of_prior_help)
        if help_record is None:
            return False
        return help_record.covers_request == raw.request_id

    def _close_request(
        self, raw: RawRequest, help_record: CompletedHelp
    ) -> AssistanceCase:
        existing = self._cases_by_request.get(raw.request_id)
        if existing is not None:
            existing.status = CaseStatus.CLOSED
            existing.closed_under = help_record.help_id
            existing.origins.add(raw.origin)
            self._open_case_by_account.pop(raw.account, None)
            return existing

        self._seq += 1
        case = AssistanceCase(
            request_id=raw.request_id,
            account=raw.account,
            person=raw.person,
            auth_event_id=raw.auth_event_id,
            origins={raw.origin},
            latest_minute=raw.minute,
            want_support=raw.want_support,
            status=CaseStatus.CLOSED,
            sequence=self._seq,
            language=raw.language,
            location=raw.location,
            window=raw.window,
            ticket=raw.ticket,
            closed_under=help_record.help_id,
        )
        self._cases_by_request[raw.request_id] = case
        self._open_case_by_account.pop(raw.account, None)
        return case
