from datetime import date

import pytest

from tools import service_catalog
from tools.fee import format_won, get_fee
from tools.visa_check import MET, NOT_MET, REVIEW, check_eligibility

from .conftest import NGUYEN_INTAKE


def test_all_cards_load_and_validate():
    cards = service_catalog.load_all()
    assert {"D2_PARTTIME", "STAY_EXTENSION", "D10_TO_E7", "EXPLANATION_LETTER"} <= set(cards)


def test_invalid_card_rejected():
    bad = {"code": "X", "name_ko": "x", "verified": False, "required_inputs": [], "documents": [],
           "checks": [{"field": "a", "op": "~=", "value": 1, "label": "x"}],
           "fee": {"service_fee": 1000, "vat_rate": 0.1, "gov_fee_note": "별도"}}
    with pytest.raises(service_catalog.CardError, match="op"):
        service_catalog.validate_card(bad)
    bad["checks"] = []
    bad["fee"].pop("gov_fee_note")
    with pytest.raises(service_catalog.CardError, match="gov_fee_note"):
        service_catalog.validate_card(bad)


def test_fee_from_table_with_vat_and_gov_fee_separate():
    fee = get_fee("D2_PARTTIME")
    assert (fee["service_fee"], fee["vat"], fee["total"]) == (100000, 10000, 110000)
    assert "별도" in fee["gov_fee_note"]
    assert fee["sample_pricing"] is True
    assert format_won(110000) == "110,000원"


def test_nguyen_all_checks_met_but_unverified_card_needs_review():
    r = check_eligibility("D2_PARTTIME", NGUYEN_INTAKE)
    assert [c["result"] for c in r["checks"]] == [MET, MET, MET, MET]   # 1~2학년 기준은 해당 없음
    assert r["overall"] == REVIEW
    assert r["warnings"] and r["is_draft"]
    assert "허가 여부는" in r["disclaimer"]


@pytest.fixture
def verified(monkeypatch):
    card = dict(service_catalog.get_card("D2_PARTTIME"), verified=True)
    monkeypatch.setitem(service_catalog.load_all(), "D2_PARTTIME", card)


def test_verified_card_can_say_met(verified):
    assert check_eligibility("D2_PARTTIME", NGUYEN_INTAKE)["overall"] == MET


def test_year_condition_and_not_met(verified):
    r = check_eligibility("D2_PARTTIME", {**NGUYEN_INTAKE, "topik": 3})
    assert r["overall"] == NOT_MET
    r = check_eligibility("D2_PARTTIME", {**NGUYEN_INTAKE, "year": 2, "topik": 3})
    assert r["overall"] == MET


def test_missing_input_and_escalation(verified):
    r = check_eligibility("D2_PARTTIME", {k: v for k, v in NGUYEN_INTAKE.items() if k != "gpa"})
    assert r["overall"] == REVIEW and r["missing_inputs"] == ["직전 학기 평균 성적"]
    r = check_eligibility("D2_PARTTIME", {**NGUYEN_INTAKE, "has_overstay_history": True})
    assert r["overall"] == REVIEW and r["escalations"] == ["불법체류 이력"]


def test_unset_threshold_and_review_op():
    r = check_eligibility("D10_TO_E7", {"visa": "D-10-1", "has_job_offer": True, "occupation_code": "2211",
                                        "degree": "학사", "annual_salary": 40000000})
    by_label = {c["label"]: c for c in r["checks"]}
    assert by_label["임금 요건 (연도별 기준 확인 필요)"]["result"] == REVIEW
    assert by_label["E-7 허용 직종 해당 여부 (행정사 확인)"]["result"] == REVIEW
    assert by_label["구직(D-10) 체류자격 보유"]["result"] == MET


def test_days_to_expiry_derived():
    r = check_eligibility("STAY_EXTENSION", {"visa": "D-2", "expiry_date": "2026-12-01", "purpose_continues": True},
                          today=date(2026, 12, 11))
    assert {"label": "체류기간이 아직 만료되지 않음", "result": NOT_MET, "reason": None} in r["checks"]


def test_explanation_letter_always_escalates():
    r = check_eligibility("EXPLANATION_LETTER", {"visa": "E-9", "issue_summary": "주소 변경 신고 지연"})
    assert r["overall"] == REVIEW and r["escalations"]
