import pytest

from security.roles import Role
from workflow.state_machine import TRANSITIONS, State, TransitionError, allowed_next, check_transition


def test_cannot_skip_steps():
    with pytest.raises(TransitionError, match="허용되지 않습니다"):
        check_transition(State.CONSULTING, State.CONTRACTED, Role.ADMIN, {})


@pytest.mark.parametrize("target", [State.APPROVED, State.REJECTED])
def test_only_admin_decides_approval(target):
    for role in (Role.AI, Role.SYSTEM, Role.CLIENT):
        with pytest.raises(TransitionError, match="역할이 할 수 없습니다"):
            check_transition(State.APPROVAL_PENDING, target, role, {"approval_approved": True})
    check_transition(State.APPROVAL_PENDING, target, Role.ADMIN, {"approval_approved": True})


def test_ai_has_no_admin_only_moves():
    admin_only = {State.APPROVED, State.REJECTED, State.PAID, State.FILED, State.RESULT_NOTIFIED, State.CANCELLED}
    for (frm, to), roles in TRANSITIONS.items():
        if to in admin_only:
            assert Role.AI not in roles, f"{frm.value}→{to.value}"


def test_guard_blocks_paid_without_confirmation():
    with pytest.raises(TransitionError, match="입금 기록"):
        check_transition(State.CONTRACTED, State.PAID, Role.ADMIN, {"payment_confirmed": False})
    check_transition(State.CONTRACTED, State.PAID, Role.ADMIN, {"payment_confirmed": True})


def test_terminal_states_are_final():
    with pytest.raises(TransitionError, match="더 이상"):
        check_transition(State.REJECTED, State.CONSULTING, Role.ADMIN, {})


def test_no_cancel_after_filing():
    with pytest.raises(TransitionError):
        check_transition(State.FILED, State.CANCELLED, Role.ADMIN, {})


def test_allowed_next():
    assert allowed_next(State.APPROVAL_PENDING, Role.AI) == []
    assert set(allowed_next(State.APPROVAL_PENDING, Role.ADMIN)) == {
        State.APPROVED, State.CONSULTING, State.REJECTED, State.CANCELLED}
