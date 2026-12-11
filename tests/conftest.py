import pytest
from cryptography.fernet import Fernet

from db.database import connect
from security.roles import Actor, Role
from tools.client import create_client


@pytest.fixture(autouse=True)
def secret_key(monkeypatch):
    monkeypatch.setenv("GAA_SECRET_KEY", Fernet.generate_key().decode())


@pytest.fixture
def conn():
    c = connect(":memory:")
    yield c
    c.close()


AI = Actor(Role.AI, "agent")
ADMIN = Actor(Role.ADMIN, "admin-1")


@pytest.fixture
def ai():
    return AI


@pytest.fixture
def admin():
    return ADMIN


@pytest.fixture
def minh(conn, ai):
    """가상 고객: 인천대 3학년 베트남 유학생."""
    return create_client(conn, ai, "Nguyen Van Minh", nationality="Vietnam", language="vi",
                         passport_no="C12345678", consent=True)


NGUYEN_INTAKE = {"visa": "D-2-2", "year": 3, "topik": 4, "gpa": 3.5, "workplace_type": "음식점"}
