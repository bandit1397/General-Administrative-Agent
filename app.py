"""고객 창구 웹 서버 실행.

  .venv/Scripts/python app.py                # http://127.0.0.1:5000 (Claude API 사용)
  .venv/Scripts/python app.py --demo         # 가짜 AI로 화면만 확인 (API 불필요)

필요한 환경변수: GAA_SECRET_KEY(고유식별정보 암호화 키). 선택: GAA_FLASK_SECRET(세션 서명 키,
없으면 재시작할 때마다 새로 만들어 로그인이 풀림), GAA_OFFICE_NAME(사무소 이름), GAA_DB(DB 경로).
인터넷에 공개할 때는 HTTPS 뒤(리버스 프록시)에서 실행하고 GAA_HTTPS=1 을 설정하세요.
"""
from __future__ import annotations

import argparse
import os
import sys

from web.app import create_app


def demo_llm_factory():
    """API 없이 화면을 확인하기 위한 가짜 AI: 질문에 정해진 안내를 돌려줍니다."""
    from agent.llm import LLMReply, parse_content

    class EchoLLM:
        def reply(self, system, messages, tools) -> LLMReply:
            return parse_content([{"type": "text", "text": (
                "(데모 모드) 실제 AI 대신 정해진 답을 보여 줍니다.\n"
                "**유학생 시간제취업**은 체류자격 외 활동허가가 필요합니다(출입국관리법 제20조, 시행 2026-10-02).\n"
                "정부 수수료는 2만원입니다(시행규칙 제72조 제2호). 자세한 검토는 '상담 신청'을 눌러 주세요.")}],
                "end_turn")
    return EchoLLM()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true", help="가짜 AI로 실행")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5000)
    args = ap.parse_args()
    if not os.environ.get("GAA_SECRET_KEY"):
        if not args.demo:
            sys.exit("환경변수 GAA_SECRET_KEY 가 필요합니다. README 의 '실행'을 참고하세요.")
        from cryptography.fernet import Fernet
        os.environ["GAA_SECRET_KEY"] = Fernet.generate_key().decode()   # 데모 전용 임시 키
    db = os.path.join(os.path.dirname(__file__), "db", "demo.db") if args.demo else None
    app = create_app(db_path=db, llm_factory=demo_llm_factory if args.demo else None)
    app.run(host=args.host, port=args.port, debug=False)


if __name__ == "__main__":
    main()
