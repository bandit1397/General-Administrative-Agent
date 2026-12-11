"""신청 요건 사전 검토 (B등급: 결과는 초안).

결과는 '충족' / '미충족' / '확인 필요' 세 가지뿐입니다. 허가 여부를 단정하지 않습니다.
"""
from __future__ import annotations

from datetime import date

from tools.service_catalog import get_card

MET, NOT_MET, REVIEW = "충족", "미충족", "확인 필요"

DISCLAIMER = ("이 결과는 등록된 기준과 진술 내용을 비교한 사전 검토 초안입니다. "
              "허가 여부는 출입국·외국인관서가 판단하며, 행정사의 최종 검토가 필요합니다.")


def _compare(op: str, actual, expected) -> bool:
    if op == "==":
        return actual == expected
    if op == "!=":
        return actual != expected
    if op == ">=":
        return actual >= expected
    if op == "<=":
        return actual <= expected
    if op == ">":
        return actual > expected
    if op == "<":
        return actual < expected
    if op == "in":
        return actual in expected
    if op == "not_in":
        return actual not in expected
    if op == "prefix":
        return str(actual).upper().startswith(str(expected).upper())
    if op == "exists":
        return actual not in (None, "")
    raise ValueError(f"지원하지 않는 op: {op}")


def _derive(inputs: dict, today: date) -> dict:
    """입력값에서 계산되는 값 (예: 만료일까지 남은 일수)."""
    values = dict(inputs)
    exp = values.get("expiry_date")
    if exp:
        exp_date = exp if isinstance(exp, date) else date.fromisoformat(str(exp))
        values["days_to_expiry"] = (exp_date - today).days
    return values


def check_eligibility(service_code: str, inputs: dict, today: date | None = None) -> dict:
    card = get_card(service_code)
    today = today or date.today()
    values = _derive(inputs, today)

    missing = [i["label"] for i in card["required_inputs"] if values.get(i["field"]) in (None, "")]

    results = []
    for chk in card["checks"]:
        cond = chk.get("when")
        if cond:
            cv = values.get(cond["field"])
            if cv is None:
                results.append({"label": chk["label"], "result": REVIEW,
                                "reason": f"'{cond['field']}' 정보가 없어 적용 여부를 알 수 없습니다."})
                continue
            if not _compare(cond["op"], cv, cond["value"]):
                continue  # 이 고객에게는 해당 없는 검사
        actual = values.get(chk["field"])
        if chk["op"] == "review":
            results.append({"label": chk["label"], "result": REVIEW, "reason": "행정사 판단 항목입니다."})
        elif chk["op"] != "exists" and actual in (None, ""):
            results.append({"label": chk["label"], "result": REVIEW, "reason": "정보가 아직 없습니다."})
        elif chk["op"] != "exists" and chk.get("value") is None:
            results.append({"label": chk["label"], "result": REVIEW, "reason": "기준값이 등록되지 않았습니다."})
        else:
            try:
                ok = _compare(chk["op"], actual, chk.get("value"))
            except TypeError:
                results.append({"label": chk["label"], "result": REVIEW, "reason": "입력 형식을 확인해야 합니다."})
                continue
            results.append({"label": chk["label"], "result": MET if ok else NOT_MET, "reason": None})

    escalations = [e["label"] for e in card.get("escalate_if", [])
                   if e["field"] == "always" or values.get(e["field"]) is True]

    warnings = []
    if not card.get("verified", False):
        warnings.append("이 업무의 기준은 아직 행정사 확인을 거치지 않은 샘플입니다.")

    statuses = {r["result"] for r in results}
    if warnings or escalations or missing or REVIEW in statuses:
        # 검증되지 않은 기준이나 사람이 봐야 할 사안이 있으면 결론을 내리지 않습니다.
        overall = REVIEW
    elif NOT_MET in statuses:
        overall = NOT_MET
    else:
        overall = MET

    return {
        "service_code": card["code"],
        "service_name": card["name_ko"],
        "overall": overall,
        "checks": results,
        "missing_inputs": missing,
        "escalations": escalations,
        "required_documents": list(card["documents"]),
        "sources": list(card.get("sources", [])),
        "warnings": warnings,
        "disclaimer": DISCLAIMER,
        "is_draft": True,
    }
