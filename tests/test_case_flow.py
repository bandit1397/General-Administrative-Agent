"""가상 사례 전체 흐름과, AI·고객이 규칙을 건너뛰려 할 때 막히는지 검사합니다."""
from datetime import date, timedelta

import pytest

from security.roles import Actor, PermissionDenied, Role
from tools import approval, case, contract, document, payment, schedule
from tools.client import create_client
from tools.service_catalog import get_card
from workflow.state_machine import State, TransitionError

from .conftest import NGUYEN_INTAKE


def _state(conn, case_id):
    return conn.execute("SELECT state FROM cases WHERE id = ?", (case_id,)).fetchone()[0]


@pytest.fixture
def quoted(conn, ai, minh):
    c = case.open_case(conn, ai, minh, "D2_PARTTIME")
    case.save_intake(conn, ai, c["case_id"], NGUYEN_INTAKE)
    contract.create_quotation(conn, ai, c["case_id"])
    return c["case_id"]


@pytest.fixture
def approved(conn, ai, admin, quoted):
    a = approval.request_approval(conn, ai, quoted, "인천대 3학년 D-2-2, TOPIK 4급, 음식점 희망")
    approval.decide(conn, admin, a["approval_id"], "approve")
    return quoted


def test_full_flow_to_aftercare(conn, ai, admin, minh, approved):
    cid = approved
    me = Actor(Role.CLIENT, client_id=minh)
    ct = contract.generate_contract(conn, ai, cid, "○○ 이민행정사 사무실")
    assert "보장하지 않습니다" in ct["body"] and "110,000원" in ct["body"]
    contract.sign_contract(conn, me, ct["contract_id"])
    assert _state(conn, cid) == State.CONTRACTED.value

    p = payment.report_payment(conn, me, cid, 110000, "계좌이체")
    assert payment.check_payment(conn, me, cid)["status"] == "확인 대기"
    assert _state(conn, cid) == State.CONTRACTED.value          # 고객 말만으로는 안 바뀜
    status = payment.confirm_payment(conn, admin, p["payment_id"])
    assert status["state"] == State.COLLECTING_DOCS.value
    assert status["case_no"] == f"IM-{date.today().year}-001"

    docs = get_card("D2_PARTTIME")["documents"]
    for d in docs[:-1]:
        document.submit_document(conn, me, cid, d)
    assert _state(conn, cid) == State.COLLECTING_DOCS.value
    final = document.submit_document(conn, me, cid, docs[-1])
    assert final["percent"] == 100 and _state(conn, cid) == State.REVIEW.value

    case.file_case(conn, admin, cid, "R-2026-12345")
    assert _state(conn, cid) == State.UNDER_EXAMINATION.value
    permit_until = (date.today() + timedelta(days=60)).isoformat()
    done = case.record_result(conn, admin, cid, "허가", permit_until=permit_until)
    assert done["state"] == State.AFTERCARE.value

    due = schedule.due_within(conn, admin, 90)
    assert due[0]["client_name"] == "Nguyen Van Minh" and due[0]["alert_bucket"] == 60

    view = case.get_case_status(conn, me, cid)
    assert [t["state"] for t in view["timeline"]][:3] == ["문의", "상담중", "견적발송"]
    assert "actor_id" not in view["timeline"][0]                # 고객에게 내부 정보 숨김
    assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] > 15


def test_ai_cannot_approve_or_confirm(conn, ai, quoted):
    a = approval.request_approval(conn, ai, quoted, "요약")
    with pytest.raises(PermissionDenied):
        approval.decide(conn, ai, a["approval_id"], "approve")
    with pytest.raises(PermissionDenied):
        payment.confirm_payment(conn, ai, 1)
    with pytest.raises(PermissionDenied):
        case.file_case(conn, ai, quoted, "R-1")
    with pytest.raises(TransitionError):
        case.transition(conn, ai, quoted, State.APPROVED)
    assert _state(conn, quoted) == State.APPROVAL_PENDING.value


def test_no_contract_before_approval(conn, ai, quoted):
    with pytest.raises(TransitionError, match="승인 전"):
        contract.generate_contract(conn, ai, quoted, "사무실")


def test_revise_returns_to_consulting(conn, ai, admin, quoted):
    a = approval.request_approval(conn, ai, quoted, "요약")
    approval.decide(conn, admin, a["approval_id"], "revise", "근무처 업종 확인 필요")
    assert _state(conn, quoted) == State.CONSULTING.value
    with pytest.raises(TransitionError, match="이미 처리"):
        approval.decide(conn, admin, a["approval_id"], "approve")


def test_wrong_amount_not_confirmed_and_rolled_back(conn, ai, admin, minh, approved):
    me = Actor(Role.CLIENT, client_id=minh)
    ct = contract.generate_contract(conn, ai, approved, "사무실")
    contract.sign_contract(conn, me, ct["contract_id"])
    p = payment.report_payment(conn, me, approved, 100000, "계좌이체")
    with pytest.raises(ValueError, match="견적 합계"):
        payment.confirm_payment(conn, admin, p["payment_id"])
    assert _state(conn, approved) == State.CONTRACTED.value
    assert payment.check_payment(conn, admin, approved)["confirmed"] == 0


def test_client_isolation(conn, ai, minh, quoted):
    other = create_client(conn, ai, "Other", consent=True)
    intruder = Actor(Role.CLIENT, client_id=other)
    with pytest.raises(PermissionDenied):
        case.get_case_status(conn, intruder, quoted)
    with pytest.raises(PermissionDenied):
        case.open_case(conn, intruder, minh, "D2_PARTTIME")


def test_rejected_document_sends_back(conn, ai, admin, minh, approved):
    me = Actor(Role.CLIENT, client_id=minh)
    ct = contract.generate_contract(conn, ai, approved, "사무실")
    contract.sign_contract(conn, me, ct["contract_id"])
    p = payment.report_payment(conn, me, approved, 110000, "계좌이체")
    payment.confirm_payment(conn, admin, p["payment_id"])
    for d in get_card("D2_PARTTIME")["documents"]:
        document.submit_document(conn, me, approved, d)
    assert _state(conn, approved) == State.REVIEW.value
    r = document.reject_document(conn, admin, approved, "표준근로계약서", "서명 누락")
    assert r["missing"] == ["표준근로계약서"] and _state(conn, approved) == State.COLLECTING_DOCS.value
    with pytest.raises(ValueError, match="필요 서류가 아닙니다"):
        document.submit_document(conn, me, approved, "가족관계증명서")


def test_reject_is_terminal(conn, ai, admin, quoted):
    a = approval.request_approval(conn, ai, quoted, "요약")
    approval.decide(conn, admin, a["approval_id"], "reject", "업무 범위 밖")
    with pytest.raises(TransitionError):
        case.transition(conn, admin, quoted, State.CONSULTING)
