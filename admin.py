"""행정사 관리 화면 실행.

  .venv/Scripts/python admin.py --set-password    # 비밀번호 해시 만들기 (처음 한 번)
  .venv/Scripts/python admin.py                   # http://127.0.0.1:5001
  .venv/Scripts/python admin.py --demo            # 가상 데이터로 화면 확인 (비밀번호: demo, 고객 창구 데모와 같은 DB)

필요한 환경변수: GAA_SECRET_KEY, GAA_ADMIN_PASSWORD_HASH.
선택: GAA_ADMIN_ID(감사 기록에 남을 행정사 이름), GAA_OFFICE_NAME, GAA_DB, GAA_FLASK_SECRET.
사무소 정보는 office.env 파일에 적어 둘 수 있습니다(office.env.example 참고).
관리자 화면은 이 PC에서만 열도록 기본 주소가 127.0.0.1 입니다. 인터넷에 공개하지 마세요.
"""
from __future__ import annotations

import argparse
import getpass
import ipaddress
import os
import sys

from werkzeug.security import generate_password_hash

from tools import office_config


def seed_demo(db_path: str) -> None:
    """화면 확인용 가상 사건 몇 개를 만듭니다."""
    from datetime import date, timedelta

    from db.database import connect
    from security.roles import Actor, Role
    from tools import approval, case, contract, portal
    from tools.client import create_client

    conn = connect(db_path)
    if conn.execute("SELECT COUNT(*) FROM clients WHERE name = 'Nguyen Van Minh'").fetchone()[0]:
        return   # 이미 예시 사건이 있음
    ai = Actor(Role.AI, "agent")
    portal.submit_inquiry(conn, name="Tran Thi Lan", phone="010-0000-0001", language="vi",
                          service_code="STAY_EXTENSION", nationality="Vietnam",
                          message="Visa D-2 của tôi hết hạn tháng sau. Tôi cần gia hạn.", consent=True,
                          transcript=[("client", "gia hạn visa?"), ("ai", "(데모) 체류기간 연장 안내")])
    minh = create_client(conn, ai, "Nguyen Van Minh", nationality="Vietnam", language="vi",
                         phone="010-0000-0002", passport_no="C00000000", consent=True)
    cid = case.open_case(conn, ai, minh, "D2_PARTTIME")["case_id"]
    case.save_intake(conn, ai, cid, {"visa": "D-2-2", "year": 3, "topik": 4, "gpa": 3.5, "workplace_type": "음식점"})
    contract.create_quotation(conn, ai, cid)
    approval.request_approval(conn, ai, cid, "(가상) 인천대 3학년, 방학 중 음식점 근무 희망. 근로계약 확인 필요.")
    wang = create_client(conn, ai, "Wang Wei", nationality="China", language="zh", phone="010-0000-0003", consent=True)
    cid2 = case.open_case(conn, ai, wang, "D10_TO_E7")["case_id"]
    case.save_intake(conn, ai, cid2, {"visa": "D-10"})
    from tools import schedule
    admin = Actor(Role.ADMIN, "demo")
    schedule.add_deadline(conn, admin, wang, "체류기간 만료(가상)", (date.today() + timedelta(days=25)).isoformat())
    schedule.add_deadline(conn, admin, minh, "체류기간 만료(가상)", (date.today() + timedelta(days=75)).isoformat())
    conn.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="행정사 관리 화면")
    ap.add_argument("--set-password", action="store_true", help="비밀번호 해시를 만들어 출력")
    ap.add_argument("--demo", action="store_true", help="가상 데이터·가짜 AI로 실행 (비밀번호 demo)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5001)
    args = ap.parse_args()
    office_config.load()              # 사무소 설정 파일(office.env)

    if args.set_password:
        pw = getpass.getpass("새 관리자 비밀번호 (12자 이상): ")
        if len(pw) < 12 or pw != getpass.getpass("한 번 더: "):
            sys.exit("비밀번호가 12자 미만이거나 서로 다릅니다.")
        print("\n아래 값을 환경변수 GAA_ADMIN_PASSWORD_HASH 로 설정하세요 (비밀번호 자체는 저장되지 않습니다):\n")
        print(generate_password_hash(pw))
        return

    try:
        loopback = ipaddress.ip_address(args.host).is_loopback
    except ValueError:
        loopback = args.host == "localhost"
    if not loopback:
        print("⚠ 관리자 화면을 이 PC 밖에서 접속할 수 있게 엽니다. 사무실 내부망·VPN·HTTPS 뒤에서만 쓰세요.")

    from web.admin import create_admin_app
    if args.demo:
        from app import demo_llm_factory, prepare_demo
        db = prepare_demo()          # 고객 창구 데모와 같은 DB를 씁니다
        seed_demo(db)
        app = create_admin_app(db_path=db, password_hash=generate_password_hash("demo"),
                               llm_factory=demo_llm_factory, admin_id="데모 행정사")
    else:
        if not os.environ.get("GAA_SECRET_KEY"):
            sys.exit("환경변수 GAA_SECRET_KEY 가 필요합니다. README 의 '실행'을 참고하세요.")
        if not os.environ.get("GAA_ADMIN_PASSWORD_HASH"):
            sys.exit("관리자 비밀번호가 없습니다. 먼저 `python admin.py --set-password` 를 실행하세요.")
        app = create_admin_app()
    app.run(host=args.host, port=args.port, debug=False)


if __name__ == "__main__":
    main()
