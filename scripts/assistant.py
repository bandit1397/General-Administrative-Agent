"""1단계: 행정사 전용 내부 비서 (터미널).

행정사가 상담 메모나 질문을 입력하면 AI 직원이 업무 도구로 사전 검토·견적·사건 등록 초안을 만듭니다.
수임 승인 같은 행정사 전용 기능은 AI가 아니라 아래 '/' 명령으로 행정사가 직접 실행합니다.

실행:
  .venv/Scripts/python scripts/assistant.py            # Claude API 사용 (자격 증명 필요)
  .venv/Scripts/python scripts/assistant.py --demo     # 가짜 LLM으로 연결만 시연 (API 불필요)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
for stream in (sys.stdout, sys.stdin):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8")

from agent.core import Assistant, TurnResult  # noqa: E402
from agent.llm import ScriptedLLM, text_reply, tool_reply  # noqa: E402
from db.database import DEFAULT_DB_PATH, connect  # noqa: E402
from security.crypto import ENV_KEY  # noqa: E402
from security.roles import Actor, Role  # noqa: E402
from tools import approval, case, portal  # noqa: E402
from tools.fee import format_won  # noqa: E402

HELP = """\
명령 (행정사 전용, AI를 거치지 않습니다)
  /approvals                 승인함 보기
  /approve <번호> [메모]      수임 승인
  /revise <번호> <메모>       보완 요청 (상담중으로 되돌림)
  /reject <번호> <메모>       수임 거절
  /cases                     진행 중 사건 목록
  /inquiries                 웹으로 들어온 새 상담 신청
  /token <고객ID>            고객 포털 접속 코드 재발급 (이전 코드는 폐기)
  /case <사건ID>             사건 이력 보기
  /new                       새 대화 시작 (AI 기억 지우기)
  /help  /quit
그 밖의 입력은 AI 직원에게 전달됩니다. 여권번호 등은 자동으로 가려서 보냅니다."""


def show_turn(r: TurnResult) -> None:
    for t in r.tools:
        mark = "✖" if t.is_error else "·"
        args = json.dumps(t.args, ensure_ascii=False)
        print(f"  {mark} 도구 {t.name}({args[:80]}{'…' if len(args) > 80 else ''})"
              + (f"  → {t.result_preview}" if t.is_error else ""))
    print("\n" + r.text.strip() + "\n")
    for w in r.warnings:
        print(f"  ⚠ {w}")


def show_approvals(conn, admin: Actor) -> None:
    items = approval.pending(conn, admin)
    if not items:
        print("  승인함이 비어 있습니다.")
    for a in items:
        e = a["eligibility"] or {}
        print(f"  [{a['id']}] {a['request_no']} · {a['client_name']} · {a['service_code']}"
              f" · AI 검토: {e.get('overall', '-')}\n      {a['summary']}")


def handle_command(line: str, conn, admin: Actor, bot: Assistant) -> bool:
    """명령을 처리했으면 True. /quit 이면 SystemExit."""
    parts = line.split(maxsplit=2)
    cmd = parts[0]
    try:
        if cmd in ("/quit", "/exit"):
            raise SystemExit
        if cmd == "/help":
            print(HELP)
        elif cmd == "/approvals":
            show_approvals(conn, admin)
        elif cmd in ("/approve", "/revise", "/reject"):
            if len(parts) < 2 or (cmd != "/approve" and len(parts) < 3):
                print("  사용법: " + {"/approve": "/approve <번호> [메모]", "/revise": "/revise <번호> <메모>",
                                   "/reject": "/reject <번호> <메모>"}[cmd])
                return True
            s = approval.decide(conn, admin, int(parts[1]), cmd[1:], parts[2] if len(parts) > 2 else None)
            print(f"  처리됨 → 사건 {s['request_no']} 현재 단계: {s['state']}")
        elif cmd == "/cases":
            rows = conn.execute("SELECT c.id, c.request_no, c.state, c.service_code, cl.name FROM cases c"
                                " JOIN clients cl ON cl.id = c.client_id ORDER BY c.id").fetchall()
            for r in rows:
                print(f"  {r['id']:>3}  {r['request_no']}  {r['state']:<6} {r['service_code']:<18} {r['name']}")
            if not rows:
                print("  사건이 없습니다.")
        elif cmd == "/case" and len(parts) > 1:
            s = case.get_case_status(conn, admin, int(parts[1]))
            print(f"  {s['request_no']} {s['case_no'] or ''} · {s['state']}")
            for t in s["timeline"]:
                print(f"    {t['at']}  {t['state']:<6} {t['actor_role']:<7} {t['note'] or ''}")
        elif cmd == "/inquiries":
            items = portal.web_inquiries(conn, admin)
            for r in items:
                print(f"  사건 {r['case_id']:>3}  {r['request_no']}  {r['name']} ({r['language']}, {r['phone']})"
                      f"  {r['service_code']}\n        {(r['first_message'] or '')[:120]}")
            if not items:
                print("  새 상담 신청이 없습니다.")
        elif cmd == "/token" and len(parts) > 1:
            code = portal.issue_token(conn, admin, int(parts[1]))
            print(f"  새 접속 코드: {code}  (고객에게 전달하세요. 다시 볼 수 없습니다)")
        elif cmd == "/new":
            bot.reset()
            print("  새 대화를 시작합니다.")
        else:
            print("  알 수 없는 명령입니다. /help 를 입력하세요.")
    except SystemExit:
        raise
    except Exception as e:  # 행정사 명령의 오류는 화면에 보여 주고 계속합니다.
        print(f"  ✖ {e}")
    return True


# ── 오프라인 데모 ────────────────────────────────────────────────────────

DEMO_MEMO = """\
베트남 유학생 Nguyen Van Minh, 인천대 3학년, D-2-2. TOPIK 4급, 직전 학기 3.5.
방학 중 음식점 아르바이트 희망. 시간제취업 허가 수임 희망함. 여권 C12345678.
개인정보 수집·이용 동의서 받음. 연락처 010-1234-5678."""

DEMO_INTAKE = {"visa": "D-2-2", "year": 3, "topik": 4, "gpa": 3.5, "workplace_type": "음식점"}

DEMO_REPORT = """\
**상담 요약** 인천대 3학년 베트남 유학생(D-2-2)이 방학 중 음식점 아르바이트를 위해 시간제취업 허가 대행을 원합니다. TOPIK 4급, 직전 학기 3.5라고 진술했습니다.

**요건 사전 검토** 종합: 확인 필요
- 유학(D-2) 체류자격 보유: 충족
- 3학년 이상 한국어 능력 기준: 충족
- 직전 학기 성적 기준: 충족
- 허용되지 않는 업종이 아님: 충족
TOPIK·성적·업종 기준은 법무부 매뉴얼에 있는데 아직 자료에 없고, 규칙 카드의 값은 행정사 확인 전 샘플이라 종합 결과는 '확인 필요'입니다.

**필요 서류** 여권, 외국인등록증, 표준근로계약서, 사업자등록증 사본, 성적증명서, TOPIK 성적표, 시간제취업 확인서

**견적** 대행 보수 100,000원 + 부가세 10,000원 = 110,000원. 정부 수수료(체류자격 외 활동허가) 2만원은 별도입니다(출입국관리법 시행규칙 제72조 제2호 단서).

**법적 근거** 출입국관리법 제20조(체류자격 외 활동), 시행 2026-10-02 / 같은 법 시행령 제25조(체류자격 외 활동허가), 시행 2026-12-03

**행정사 확인이 필요한 사항** 근무처 세부 업종과 주당 근무시간, 근로계약서 체결 여부, 대학 담당자 확인

**다음 단계** 고객 등록 후 사건 REQ-2026-001을 만들어 승인함에 올렸습니다."""


def demo_llm() -> ScriptedLLM:
    """실제 Claude가 할 법한 도구 호출 순서를 흉내 내는 가짜 LLM (연결 확인용)."""
    return ScriptedLLM([
        tool_reply(("get_service_info", {"service_code": "D2_PARTTIME"}),
                   ("get_article", {"law": "출입국관리법", "article": "제20조"})),
        tool_reply(("check_eligibility", {"service_code": "D2_PARTTIME", "inputs": DEMO_INTAKE}),
                   ("find_clients", {"name_query": "Nguyen Van Minh"})),
        tool_reply(("register_client", {"name": "Nguyen Van Minh", "nationality": "Vietnam", "language": "vi",
                                        "consent_confirmed": True})),
        tool_reply(("open_case", {"client_id": 1, "service_code": "D2_PARTTIME"})),
        tool_reply(("save_intake", {"case_id": 1, "values": DEMO_INTAKE})),
        tool_reply(("create_quotation", {"case_id": 1})),
        tool_reply(("request_approval", {"case_id": 1, "summary": "인천대 3학년 D-2-2, TOPIK 4급, 성적 3.5. "
                                         "방학 중 음식점 근무 희망. 근무처 업종·근로계약 확인 필요."})),
        text_reply(DEMO_REPORT),
    ])


def run_demo() -> None:
    from cryptography.fernet import Fernet
    os.environ.setdefault(ENV_KEY, Fernet.generate_key().decode())   # 데모 전용 임시 키
    conn = connect(":memory:")
    llm = demo_llm()
    bot = Assistant(conn, llm)
    admin = Actor(Role.ADMIN, "행정사")
    print("※ 가짜 LLM(정해진 순서)으로 도구 연결만 보여 주는 데모입니다. 모든 데이터는 가상입니다.\n")
    print("행정사> " + DEMO_MEMO.replace("\n", "\n        ") + "\n")
    show_turn(bot.ask(DEMO_MEMO))
    sent = llm.calls[0]["messages"][0]["content"]
    print("  ✔ LLM에 보낸 메모(가린 뒤):", sent.splitlines()[1])
    print("\n행정사> /approvals")
    show_approvals(conn, admin)
    print("\n행정사> /approve 1 수임 승인")
    handle_command("/approve 1 수임 승인", conn, admin, bot)
    q = conn.execute("SELECT total FROM quotations WHERE case_id = 1").fetchone()
    print(f"\n데모 끝. 다음은 계약서 생성과 입금 확인({format_won(q['total'])}) 단계입니다.")


def main() -> None:
    ap = argparse.ArgumentParser(description="이민행정사 사무실 내부 비서")
    ap.add_argument("--demo", action="store_true", help="가짜 LLM으로 연결 시연 (API 불필요)")
    ap.add_argument("--db", default=str(DEFAULT_DB_PATH), help="업무 DB 경로")
    ap.add_argument("--model", default=None, help="Claude 모델 ID (기본 claude-opus-5-5)")
    args = ap.parse_args()

    if args.demo:
        run_demo()
        return
    if not os.environ.get(ENV_KEY):
        sys.exit(f"환경변수 {ENV_KEY} 가 필요합니다(고유식별정보 암호화 키). README 의 '실행'을 참고하세요.")

    from agent.llm import ClaudeLLM
    import anthropic

    conn = connect(args.db)
    bot = Assistant(conn, ClaudeLLM(**({"model": args.model} if args.model else {})))
    admin = Actor(Role.ADMIN, os.environ.get("GAA_ADMIN_ID", "행정사"))
    print("내부 비서를 시작합니다. /help 로 명령을 볼 수 있습니다.\n")
    while True:
        try:
            line = input("행정사> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not line:
            continue
        if line.startswith("/"):
            try:
                handle_command(line, conn, admin, bot)
            except SystemExit:
                break
            continue
        try:
            show_turn(bot.ask(line))
        except anthropic.AuthenticationError:
            print("  ✖ Claude API 인증에 실패했습니다. `ant auth login` 또는 ANTHROPIC_API_KEY 를 확인하세요.")
            bot.reset()
        except anthropic.RateLimitError:
            print("  ✖ 요청 한도를 넘었습니다. 잠시 후 다시 시도하세요.")
            bot.reset()
        except anthropic.APIConnectionError:
            print("  ✖ 네트워크에 연결할 수 없습니다.")
            bot.reset()
        except anthropic.APIStatusError as e:
            print(f"  ✖ API 오류 ({e.status_code}): {e.message}")
            bot.reset()
    conn.close()


if __name__ == "__main__":
    main()
