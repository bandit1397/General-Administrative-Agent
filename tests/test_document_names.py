"""서류 이름 번역이 모든 업무 카드의 서류를 빠짐없이 덮는지 검사."""
from tools.service_catalog import load_all
from web.i18n import doc_label, doc_names


def test_every_document_has_all_translations():
    names = doc_names()
    missing = []
    for code, card in load_all().items():
        for doc in card["documents"]:
            for lang in ("en", "vi", "zh"):
                if not (names.get(doc) or {}).get(lang, "").strip():
                    missing.append(f"{code}: {doc} [{lang}]")
    assert not missing, "번역 없는 서류: " + ", ".join(missing)


def test_no_orphan_translations():
    used = {d for card in load_all().values() for d in card["documents"]}
    assert set(doc_names()) <= used


def test_doc_label_format():
    assert doc_label("여권", "ko") == "여권"
    assert doc_label("여권", "en") == "Passport (여권)"
    assert doc_label("여권", "zh") == "护照 (여권)"
    assert doc_label("없는 서류", "vi") == "없는 서류"
