"""사무소 설정 파일(office.env): 사무소 항목만 읽고, 비밀 값은 무시하고, 환경변수가 우선."""
from tools import office_config


def test_load_office_env(tmp_path, monkeypatch):
    for k in office_config.ALLOWED:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GAA_OFFICE_NAME", "환경변수 사무소")
    monkeypatch.delenv("GAA_SECRET_KEY", raising=False)
    f = tmp_path / "office.env"
    f.write_text("﻿# 설명\nGAA_IMMIGRATION_OFFICE=인천출입국·외국인청\nGAA_OFFICE_NAME=파일 사무소\n"
                 "GAA_OFFICE_PHONE=\nGAA_SECRET_KEY=abc\n이상한 줄\n", encoding="utf-8")
    r = office_config.load(f)
    import os
    assert os.environ["GAA_IMMIGRATION_OFFICE"] == "인천출입국·외국인청"
    assert os.environ["GAA_OFFICE_NAME"] == "환경변수 사무소"            # 환경변수 우선
    assert "GAA_SECRET_KEY" not in os.environ and r["ignored"] == ["GAA_SECRET_KEY"]   # 비밀 값은 읽지 않음
    assert r["applied"] == ["GAA_IMMIGRATION_OFFICE"]
    assert office_config.load(tmp_path / "none.env") == {"applied": [], "ignored": []}
