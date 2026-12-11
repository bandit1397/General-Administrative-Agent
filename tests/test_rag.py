"""2단계 RAG: 법령 조각, 검색 품질, 인용 정확성."""
import re

import pytest

from agent.core import Assistant
from agent.llm import ScriptedLLM, text_reply, tool_reply
from rag.chunker import load_chunks
from rag.search import tokenize
from tools import service_catalog
from tools.law_search import get_article, search_law


def test_all_laws_loaded_with_metadata():
    chunks = load_chunks()
    docs = {c.doc for c in chunks}
    assert {"출입국관리법", "출입국관리법 시행령", "출입국관리법 시행규칙", "국적법"} <= docs
    for c in chunks:
        assert c.effective and c.source, c.citation
    assert not any("부칙" in c.context for c in chunks)


def test_tokenizer_handles_visa_codes_and_particles():
    assert "d2" in tokenize("유학(D-2) 체류자격") and "d22" in tokenize("D-2-2")
    assert set(tokenize("체류자격을")) & set(tokenize("체류자격의"))


@pytest.mark.parametrize("query, expected", [
    ("유학생 시간제 취업 수수료", "출입국관리법 시행규칙 제72조"),
    ("체류자격 변경허가", "출입국관리법 제24조"),
    ("체류지 변경 신고", "출입국관리법 제36조"),
    ("일반귀화 요건", "국적법 제5조"),
])
def test_search_finds_expected_article(query, expected):
    top = [r["citation"] for r in search_law(query, 3)]
    assert any(c.startswith(expected) for c in top), top


def test_result_has_citation_and_date():
    r = search_law("체류기간 연장", 1)[0]
    assert r["effective"] and r["source"].startswith("https://www.law.go.kr/") and r["citation"]


def test_law_filter():
    assert all(r["citation"].startswith("국적법") for r in search_law("요건", 5, law="국적법"))


def test_get_article_exact_and_short_forms():
    a = get_article("출입국관리법 시행규칙", "제72조")
    assert "체류자격 외 활동허가: 12만원" in a["text"] and a["effective"] == "2026-10-23"
    assert get_article("출입국관리법", "20")["citation"] == "출입국관리법 제20조(체류자격 외 활동)"
    assert get_article("출입국관리법", "10의2")["citation"].startswith("출입국관리법 제10조의2")
    with pytest.raises(LookupError):
        get_article("출입국관리법", "제999조")


def test_rule_card_citations_exist_in_laws():
    """규칙 카드의 sources 에 적은 조문이 실제 법령에 있는지 (잘못된 인용 방지)."""
    pattern = re.compile(r"^((?:출입국관리법|국적법)(?: 시행령| 시행규칙)?) (제\d+조(?:의\d+)?)(?: 제\d+호)?\((.*?)\)")
    checked = 0
    for card in service_catalog.load_all().values():
        for src in card.get("sources", []):
            m = pattern.match(src)
            if m:
                art = get_article(m.group(1), m.group(2))
                assert m.group(3) in art["citation"] or m.group(3) == "수수료", src
                assert art["effective"] in src, f"시행일 불일치: {src} / {art['effective']}"
                checked += 1
    assert checked >= 9


def test_gov_fee_in_cards_matches_statute():
    text = get_article("출입국관리법 시행규칙", "제72조")["text"]
    assert "2만원" in service_catalog.get_card("D2_PARTTIME")["fee"]["gov_fee_note"]
    assert "시간제 취업 허용 등 법무부장관이 인정하는 경우에는 2만원" in text
    assert "6만원" in service_catalog.get_card("STAY_EXTENSION")["fee"]["gov_fee_note"]
    assert "체류기간 연장 허가: 6만원" in text


def test_agent_can_search_law(conn):
    llm = ScriptedLLM([tool_reply(("search_law", {"query": "체류자격 외 활동", "k": 2}),
                                  ("get_article", {"law": "출입국관리법", "article": "제20조"})),
                       text_reply("**법적 근거** 출입국관리법 제20조(체류자격 외 활동), 시행 2026-10-02")])
    r = Assistant(conn, llm).ask("시간제취업 근거 조문 알려줘")
    assert not any(t.is_error for t in r.tools)
    results = llm.calls[1]["messages"][-1]["content"]
    assert "2026-10-02" in results[1]["content"] and "미리 법무부장관의" in results[1]["content"]
