"""사건 상태머신.

업무 순서는 AI가 아니라 이 표가 정합니다. 표에 없는 이동, 허용되지 않은 역할의 이동,
가드 조건을 만족하지 못한 이동은 모두 TransitionError 로 거부됩니다.
"""
from __future__ import annotations

from enum import Enum
from typing import Callable, Mapping

from security.roles import Role


class State(str, Enum):
    INQUIRY = "문의"
    CONSULTING = "상담중"
    QUOTED = "견적발송"
    APPROVAL_PENDING = "승인대기"
    APPROVED = "수임승인"
    CONTRACTED = "계약완료"
    PAID = "입금확인"
    COLLECTING_DOCS = "서류수집"
    REVIEW = "행정사검토"
    FILED = "접수완료"
    UNDER_EXAMINATION = "심사중"
    RESULT_NOTIFIED = "결과통보"
    AFTERCARE = "사후관리"
    # 종료 상태
    REJECTED = "수임거절"
    CANCELLED = "취소"


TERMINAL = {State.REJECTED, State.CANCELLED}

A, S, C, AD = Role.AI, Role.SYSTEM, Role.CLIENT, Role.ADMIN

# (현재 상태, 다음 상태) -> 이동을 실행할 수 있는 역할
TRANSITIONS: dict[tuple[State, State], frozenset[Role]] = {
    # 상담·견적·승인 요청은 AI 직원이 준비하지만, AI 없이 행정사가 직접 진행할 수도 있습니다.
    (State.INQUIRY, State.CONSULTING): frozenset({A, S, AD}),
    (State.CONSULTING, State.QUOTED): frozenset({A, S, AD}),
    (State.QUOTED, State.APPROVAL_PENDING): frozenset({A, S, C, AD}),
    (State.QUOTED, State.CONSULTING): frozenset({A, S, AD}),           # 고객 추가 질문·견적 다시 하기
    # 행정사 환승역: 승인 · 보완요청 · 거절
    (State.APPROVAL_PENDING, State.APPROVED): frozenset({AD}),
    (State.APPROVAL_PENDING, State.CONSULTING): frozenset({AD}),
    (State.APPROVAL_PENDING, State.REJECTED): frozenset({AD}),
    (State.APPROVED, State.CONTRACTED): frozenset({S}),                # 서명 완료 시 시스템이 이동
    (State.CONTRACTED, State.PAID): frozenset({AD}),                   # 실제 입금 확인은 행정사
    (State.PAID, State.COLLECTING_DOCS): frozenset({A, S}),
    (State.COLLECTING_DOCS, State.REVIEW): frozenset({S, AD}),
    (State.REVIEW, State.COLLECTING_DOCS): frozenset({AD}),            # 서류 보완 요청
    (State.REVIEW, State.FILED): frozenset({AD}),
    (State.FILED, State.UNDER_EXAMINATION): frozenset({S, AD}),
    (State.UNDER_EXAMINATION, State.RESULT_NOTIFIED): frozenset({AD}),
    (State.RESULT_NOTIFIED, State.AFTERCARE): frozenset({S, AD}),
}

# 접수 전까지는 행정사가 취소할 수 있습니다.
for _s in (State.INQUIRY, State.CONSULTING, State.QUOTED, State.APPROVAL_PENDING,
           State.APPROVED, State.CONTRACTED, State.PAID, State.COLLECTING_DOCS, State.REVIEW):
    TRANSITIONS[(_s, State.CANCELLED)] = frozenset({AD})

# 가드: 이동 직전에 사건 정보(ctx)로 검사합니다. 실패 이유 문자열을 돌려주면 거부됩니다.
Guard = Callable[[Mapping], "str | None"]


def _need(key: str, message: str) -> Guard:
    return lambda ctx: None if ctx.get(key) else message


GUARDS: dict[State, Guard] = {
    State.CONSULTING: lambda ctx: None,
    State.QUOTED: _need("has_quotation", "견적이 없습니다."),
    State.APPROVAL_PENDING: _need("has_pending_approval", "승인 요청이 등록되지 않았습니다."),
    State.APPROVED: _need("approval_approved", "행정사 승인 기록이 없습니다."),
    State.CONTRACTED: _need("contract_signed", "서명된 계약서가 없습니다."),
    State.PAID: _need("payment_confirmed", "행정사가 확인한 입금 기록이 없습니다."),
    State.REVIEW: _need("documents_complete", "필수 서류가 모두 제출되지 않았습니다."),
    State.FILED: _need("receipt_no", "출입국 접수번호가 입력되지 않았습니다."),
    State.RESULT_NOTIFIED: _need("result", "허가 결과가 입력되지 않았습니다."),
}


class TransitionError(Exception):
    pass


def allowed_next(current: State, role: Role) -> list[State]:
    """이 역할이 지금 상태에서 갈 수 있는 다음 상태들 (가드 검사 전)."""
    return [to for (frm, to), roles in TRANSITIONS.items() if frm is current and role in roles]


def check_transition(current: State, target: State, role: Role, ctx: Mapping | None = None) -> None:
    if current in TERMINAL:
        raise TransitionError(f"'{current.value}' 상태의 사건은 더 이상 진행할 수 없습니다.")
    roles = TRANSITIONS.get((current, target))
    if roles is None:
        raise TransitionError(f"'{current.value}' → '{target.value}' 이동은 허용되지 않습니다.")
    if role not in roles:
        raise TransitionError(
            f"'{current.value}' → '{target.value}' 이동은 {role.value} 역할이 할 수 없습니다.")
    guard = GUARDS.get(target)
    if guard is not None:
        reason = guard(ctx or {})
        if reason:
            raise TransitionError(f"'{target.value}' 단계로 갈 수 없습니다: {reason}")
