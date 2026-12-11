"""0단계 데모: 가상 고객(베트남 유학생)의 시간제취업 허가 사건을 처음부터 끝까지 진행합니다.

AI 없이 Python 업무 엔진만 사용합니다. 각 단계에서 누가(역할) 어떤 도구를 호출했는지 보여 주고,
중간에 일부러 규칙을 어겨 거부되는 장면도 보여 줍니다. 모든 데이터는 가상이며 메모리 DB를 씁니다.

실행:  .venv/Scripts/python scripts/demo_stage0.py
"""
from __future__ import annotations

import os
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from cryptography.fernet import Fernet  # noqa: E402

os.environ.setdefault("GAA_SECRET_KEY", Fernet.generate_key().decode())  # 데모 전용 임시 키

from db.database import connect  # noqa: E402
from security.roles import Actor, PermissionDenied, Role  # noqa: E402
from tools import approval, case, contract, document, payment, schedule  # noqa: E402
from tools.client import create_client, get_client  # noqa: E402
from tools.fee import format_won  # noqa: E402
from tools.service_catalog import get_card  # noqa: E402
from tools.visa_check import check_eligibility  # noqa: E402
from workflow.state_machine import State, TransitionError  # noqa: E402

AI = Actor(Role.AI, "agent")
ADMIN = Actor(Role.ADMIN, "행정사")


def step(n, title):
    print(f"\n━━ STEP {n}. {title}")


def call(who, tool, result=""):
    print(f"  [{who}] {tool}" + (f"  →  {result}" if result else ""))


def blocked(who, tool, fn):
    try:
        fn()
    except (TransitionError, PermissionDenied, ValueError) as e:
        print(f"  [{who}] {tool}  ✖ 거부: {e}")
    else:
        raise SystemExit("규칙 위반이 막히지 않았습니다!")


def main():
    conn = connect(":memory:")

    step(1, "최초 상담 · 고객 등록")
    minh = create_client(conn, AI, "Nguyen Van Minh", nationality="Vietnam", language="vi",
                         passport_no="C12345678", consent=True)
    me = Actor(Role.CLIENT, client_id=minh)
    call("AI", "create_client()", f"여권번호는 암호화 저장, 조회 시 {get_client(conn, AI, minh)['passport_no_masked']}")
    c = case.open_case(conn, AI, minh, "D2_PARTTIME")
    cid = c["case_id"]
    call("AI", "open_case()", f"{c['request_no']} · {c['state']}")

    step(2, "정보 수집")
    intake = {"visa": "D-2-2", "year": 3, "topik": 4, "gpa": 3.5, "workplace_type": "음식점"}
    case.save_intake(conn, AI, cid, intake)
    call("AI", "save_intake()", str(intake))

    step(3, "자격 사전 검토 (초안)")
    r = check_eligibility("D2_PARTTIME", intake)
    for chk in r["checks"]:
        print(f"      - {chk['label']}: {chk['result']}")
    call("Python", "check_eligibility()", f"종합: {r['overall']}  ({r['warnings'][0]})")

    step(4, "견적 안내")
    q = contract.create_quotation(conn, AI, cid)
    call("Python", "create_quotation()",
         f"대행 보수 {format_won(q['service_fee'])} + 부가세 {format_won(q['vat'])} = {format_won(q['total'])}"
         f" / {q['gov_fee_note']}")
    blocked("AI", "generate_contract()  (승인 전 계약 시도)",
            lambda: contract.generate_contract(conn, AI, cid, "○○ 이민행정사 사무실"))

    step(5, "행정사 수임 승인")
    a = approval.request_approval(conn, AI, cid, "인천대 3학년 D-2-2, TOPIK 4급, 성적 3.5, 방학 중 음식점 근무 희망")
    call("AI", "request_approval()", f"승인함 등록 (AI 검토: {a['eligibility_overall']})")
    blocked("AI", "decide(approve)  (AI가 스스로 승인 시도)",
            lambda: approval.decide(conn, AI, a["approval_id"], "approve"))
    s = approval.decide(conn, ADMIN, a["approval_id"], "approve", "수임 승인")
    call("행정사", "decide(approve)", s["state"])

    step(6, "계약 · 결제")
    ct = contract.generate_contract(conn, AI, cid, "○○ 이민행정사 사무실")
    call("Python", "generate_contract()", "위임계약서 생성 (허가 결과 비보장 문구 포함)")
    s = contract.sign_contract(conn, me, ct["contract_id"])
    call("고객", "sign_contract()", s["state"])
    p = payment.report_payment(conn, me, cid, 110000, "계좌이체")
    call("고객", '"수임료를 입금했습니다" → report_payment()', payment.check_payment(conn, me, cid)["status"])
    blocked("AI", "confirm_payment()  (AI가 입금 확정 시도)",
            lambda: payment.confirm_payment(conn, AI, p["payment_id"]))
    s = payment.confirm_payment(conn, ADMIN, p["payment_id"])
    call("행정사", "confirm_payment()", f"사건번호 {s['case_no']} 부여 → {s['state']}")

    step(7, "서류 수집")
    docs = get_card("D2_PARTTIME")["documents"]
    for d in docs[:4]:
        st = document.submit_document(conn, me, cid, d)
    call("고객", "submit_document() ×4", f"{st['submitted']}/{st['required']} ({st['percent']}%) · 미제출 {st['missing']}")
    for d in docs[4:]:
        st = document.submit_document(conn, me, cid, d)
    call("Python", "check_documents()", f"{st['percent']}% → 사건 상태 {case.get_case_status(conn, ADMIN, cid)['state']}")

    step(8, "행정사 최종 검토 · 보완")
    st = document.reject_document(conn, ADMIN, cid, "표준근로계약서", "고용주 서명 누락")
    call("행정사", "reject_document()", f"미제출 {st['missing']} → {case.get_case_status(conn, ADMIN, cid)['state']}")
    document.submit_document(conn, me, cid, "표준근로계약서")
    call("고객", "submit_document(표준근로계약서)", case.get_case_status(conn, ADMIN, cid)["state"])

    step(9, "출입국 신청 · 사건 관리")
    blocked("AI", "file_case()  (AI가 접수 시도)", lambda: case.file_case(conn, AI, cid, "R-1"))
    s = case.file_case(conn, ADMIN, cid, "R-2026-0012345")
    call("행정사", "file_case()", f"접수번호 {s['receipt_no']} → {s['state']}")
    view = case.get_case_status(conn, me, cid)
    call("AI", "get_case_status()  (고객 조회)", f"{view['state']}, 이력 {len(view['timeline'])}건")

    step(10, "결과 통보 · 사후관리")
    permit_until = (date.today() + timedelta(days=60)).isoformat()
    s = case.record_result(conn, ADMIN, cid, "허가", permit_until=permit_until)
    call("행정사", "record_result(허가)", s["state"])
    for d in schedule.due_within(conn, ADMIN, 90):
        call("Python", "due_within(90)", f"{d['client_name']} · {d['kind']} {d['due_date']} (D-{d['days_left']}, {d['alert_bucket']}일 알림 구간)")

    print("\n━━ 사건 이력 (행정사 화면)")
    for t in case.get_case_status(conn, ADMIN, cid)["timeline"]:
        print(f"  {t['state']:<6}  {t['actor_role']:<7} {t['note'] or ''}")
    n = conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
    print(f"\n감사 기록 {n}건 저장됨. 모든 데이터는 가상입니다.")


if __name__ == "__main__":
    main()
