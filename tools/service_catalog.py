"""업무 규칙 카드(knowledge/services/*.yaml)를 읽고 형식을 검사합니다."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

SERVICES_DIR = Path(__file__).resolve().parent.parent / "knowledge" / "services"

OPS = {"==", "!=", ">=", "<=", ">", "<", "in", "not_in", "prefix", "exists", "review"}
INPUT_TYPES = {"str", "int", "float", "bool", "date"}
REQUIRED_KEYS = {"code", "name_ko", "verified", "fee", "required_inputs", "checks", "documents"}


class CardError(ValueError):
    pass


def validate_card(card: dict, source: str = "") -> None:
    where = f"{source}: " if source else ""
    missing = REQUIRED_KEYS - card.keys()
    if missing:
        raise CardError(f"{where}필수 항목 누락 {sorted(missing)}")
    fee = card["fee"]
    if not isinstance(fee.get("service_fee"), int) or fee["service_fee"] < 0:
        raise CardError(f"{where}fee.service_fee 는 0 이상의 정수(원)여야 합니다.")
    if not 0 <= float(fee.get("vat_rate", -1)) <= 1:
        raise CardError(f"{where}fee.vat_rate 는 0~1 사이여야 합니다.")
    if not fee.get("gov_fee_note"):
        raise CardError(f"{where}fee.gov_fee_note 가 필요합니다(정부 수수료와 대행 보수 분리).")
    for item in card["required_inputs"]:
        if item.get("type") not in INPUT_TYPES:
            raise CardError(f"{where}입력 '{item.get('field')}'의 type 이 올바르지 않습니다.")
    for chk in card["checks"]:
        for c in (chk, chk.get("when")):
            if c is not None and c.get("op") not in OPS:
                raise CardError(f"{where}검사 '{chk.get('label')}'의 op '{c.get('op')}'는 지원하지 않습니다.")
        if not chk.get("label"):
            raise CardError(f"{where}모든 검사에는 label 이 필요합니다.")


@lru_cache(maxsize=None)
def load_all(directory: str | None = None) -> dict[str, dict]:
    base = Path(directory) if directory else SERVICES_DIR
    cards: dict[str, dict] = {}
    for path in sorted(base.glob("*.yaml")):
        card = yaml.safe_load(path.read_text(encoding="utf-8"))
        validate_card(card, path.name)
        if card["code"] in cards:
            raise CardError(f"{path.name}: 업무 코드 '{card['code']}'가 중복됩니다.")
        cards[card["code"]] = card
    return cards


def get_card(code: str) -> dict:
    cards = load_all()
    if code not in cards:
        raise KeyError(f"등록되지 않은 업무 코드입니다: {code}")
    return cards[code]


def list_services() -> list[dict]:
    """고객 안내용 업무 목록 (A등급 조회 도구)."""
    return [{"code": c["code"], "name_ko": c["name_ko"], "name_en": c.get("name_en")}
            for c in load_all().values()]
