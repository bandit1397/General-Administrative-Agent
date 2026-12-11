import pytest

from security import crypto
from security.masking import mask_passport, mask_text
from security.roles import Actor, PermissionDenied, Role
from tools.client import create_client, get_client


def test_mask_text():
    s = "여권 M12345678, 등록번호 990101-5123456, 전화 010-1234-5678"
    out = mask_text(s)
    assert "12345678" not in out and "5123456" not in out and "1234-5678" not in out
    assert "M123*****" in out and "990101-5******" in out and "010-****-5678" in out


def test_mask_passport():
    assert mask_passport("C12345678") == "C1234****"


def test_encrypt_roundtrip():
    token = crypto.encrypt("C12345678")
    assert token != "C12345678" and crypto.decrypt(token) == "C12345678"


def test_client_stored_encrypted_and_shown_masked(conn, ai, minh):
    raw = conn.execute("SELECT passport_no_enc FROM clients WHERE id = ?", (minh,)).fetchone()[0]
    assert "C12345678" not in raw
    assert get_client(conn, ai, minh)["passport_no_masked"] == "C1234****"


def test_consent_required(conn, ai):
    with pytest.raises(ValueError, match="동의"):
        create_client(conn, ai, "Someone", consent=False)


def test_client_cannot_read_other_client(conn, ai, minh):
    other = create_client(conn, ai, "Other", consent=True)
    with pytest.raises(PermissionDenied):
        get_client(conn, Actor(Role.CLIENT, client_id=other), minh)


def test_client_actor_needs_session_id():
    with pytest.raises(ValueError):
        Actor(Role.CLIENT)
