"""수임료 계산. 금액은 규칙 카드의 요금표에서만 나옵니다 (A등급 조회 도구)."""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from tools.service_catalog import get_card


def get_fee(service_code: str) -> dict:
    card = get_card(service_code)
    fee = card["fee"]
    service_fee = int(fee["service_fee"])
    vat = int((Decimal(service_fee) * Decimal(str(fee["vat_rate"]))).quantize(Decimal("1"), ROUND_HALF_UP))
    return {
        "service_code": card["code"],
        "service_name": card["name_ko"],
        "service_fee": service_fee,      # 대행 보수
        "vat": vat,
        "total": service_fee + vat,      # 고객이 사무소에 내는 금액
        "gov_fee_note": fee["gov_fee_note"],  # 정부 수수료는 별도
        "scope": list(card.get("scope", [])),
        "sample_pricing": not card.get("verified", False),
    }


def format_won(amount: int) -> str:
    return f"{amount:,}원"
