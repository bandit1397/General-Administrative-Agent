# General Administrative Agent

이민행정사 사무실용 **단일 AI Agent + Python 업무 도구** 시스템입니다.
설계는 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)를, 구조도는 `docs/architecture.html`을 브라우저로 열어 보세요.

## 현재 단계

### 0단계: 업무 엔진 (완료)

AI가 호출할 업무 도구와, AI가 어길 수 없는 규칙입니다.

| 구성 | 파일 | 내용 |
|---|---|---|
| 사건 상태머신 | `workflow/state_machine.py` | 13단계 순서, 역할별 이동 권한, 가드 조건 |
| 업무 DB | `db/schema.sql` | 고객·사건·승인·견적·계약·결제·서류·기한·감사기록 |
| 규칙 카드 | `knowledge/services/*.yaml` | 업무 4종의 요금표, 필요 입력, 검사 기준, 서류 목록 |
| 업무 도구 | `tools/` | 요건 검토, 수임료, 고객, 사건, 승인, 계약, 결제, 서류, 기한 |
| 보안 | `security/` | 역할·권한, 고유식별정보 암호화와 마스킹, 감사기록, 금지 표현 검사 |

### 1단계: 행정사 전용 내부 비서 (완료)

행정사가 상담 메모를 입력하면 AI 직원이 도구를 골라 요건 사전 검토, 필요 서류, 견적을 정리합니다.
요청하면 고객 등록부터 승인함 등록까지 진행합니다. 수임 승인은 행정사가 `/approve` 명령으로 직접 합니다.

| 구성 | 파일 | 내용 |
|---|---|---|
| Agent 루프 | `agent/core.py` | LLM ↔ 도구 호출 루프, 메모 마스킹, 금지 표현 경고 |
| LLM 계층 | `agent/llm.py` | Claude API(기본, `claude-opus-5-5`), 테스트용 가짜 LLM |
| 업무 지침 | `agent/prompts.py` | 직원 모드 지침과 보고 형식 |
| 도구 목록 | `agent/toolsets.py` | AI에게 주는 도구 12개 (A 조회 · B 초안 · C 상태 변경) |
| 터미널 화면 | `scripts/assistant.py` | 대화 + 행정사 전용 명령 (`/approvals`, `/approve` 등) |

- AI에게는 행정사 전용 기능(수임 승인, 입금 확정, 접수, 결과 입력)을 도구로 주지 않습니다.
- 여권번호·외국인등록번호·전화번호는 LLM으로 보내기 전에 가립니다.
- AI의 모든 도구 호출은 `audit_log`에 남습니다.
- 안전 분류기가 요청을 거절하면 서버가 다른 Claude 모델로 다시 시도하도록 설정했습니다(server-side fallback).

> 규칙 카드의 금액과 기준값은 **가상 샘플**입니다(`verified: false`).
> 행정사가 최신 체류자격별 안내매뉴얼로 확인하고 고친 뒤 `verified: true` 로 바꿔야 합니다.
> 확인 전 카드의 요건 검토 종합 결과는 항상 "확인 필요"로 나옵니다.

### 2단계: 법령 검색 RAG (완료)

AI가 `search_law`(검색)와 `get_article`(조문 전문) 도구로 법령을 찾아 근거를 인용합니다. 결과마다 인용 표기, 시행일, 원문 출처가 붙습니다.

| 구성 | 파일 | 내용 |
|---|---|---|
| 법령 원문 | `knowledge/laws/` | 출입국관리법·국적법의 법률·시행령·시행규칙 (636개 조문) |
| 안내 문서 | `knowledge/guides/` | 정부 수수료, 체류기간 연장 안내 |
| 검색 엔진 | `rag/` | 조문 단위로 나눠 한국어 BM25 검색 (외부 모델 불필요) |
| 법령 갱신 | `scripts/update_laws.py` | 개정된 법령을 내려받고 시행일 변경을 알림 |

- 규칙 카드에 실제 정부 수수료(시행규칙 제72조)와 근거 조문을 넣었고, 인용한 조문·시행일이 실제 법령과 맞는지 테스트로 검사합니다.
- 체류자격별 세부 기준(TOPIK, 허용 시간 등)이 있는 법무부 '체류자격별 통합 안내 매뉴얼'은 아직 들어 있지 않습니다. 자세한 내용은 [`knowledge/README.md`](knowledge/README.md)를 보세요.

## 실행

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt   # macOS/Linux: .venv/bin/python
.venv/Scripts/python -m pytest -q                         # 테스트
.venv/Scripts/python scripts/demo_stage0.py               # 0단계: 업무 엔진 데모
.venv/Scripts/python scripts/assistant.py --demo          # 1단계: 가짜 LLM으로 연결 시연 (API 불필요)
.venv/Scripts/python scripts/update_laws.py --check        # 2단계: 법령 개정 여부 확인
```

### 실제 Claude로 내부 비서 실행

1. Claude API 자격 증명을 준비합니다.
   ```bash
   ant auth login        # Claude Console 계정으로 브라우저 로그인 (또는 ANTHROPIC_API_KEY 설정)
   ```
   Claude Code 를 쓰는 중에 Claude Code 자체의 `/login` 이 만료됐다는 경고가 나오면, 먼저 `/login` 을 다시 하세요.
   그렇지 않으면 Claude Code 가 이 Console 로그인으로 바뀌어 대화 내용이 Console 조직으로 전송되고 그쪽에 요금이 청구될 수 있습니다.
2. 고유식별정보 암호화 키를 만들어 환경변수로 설정합니다. 키는 저장소에 넣지 마세요. 키를 잃으면 저장된 여권번호를 복호화할 수 없습니다.
   ```bash
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   # 출력된 값을 환경변수 GAA_SECRET_KEY 로 설정
   ```
3. 실행합니다. 업무 DB는 `db/office.db` 에 저장됩니다.
   ```bash
   .venv/Scripts/python scripts/assistant.py
   ```

> Claude API 사용량만큼 요금이 발생합니다. 클라우드 LLM을 쓰면 상담 내용(가린 뒤)이 Anthropic 서버로 전송되므로,
> 고객 개인정보 처리방침에 국외 이전 내용을 반영해야 합니다. 로컬 LLM(예: Ollama)이 필요하면
> `agent/llm.py` 에 같은 `reply()` 를 구현한 클래스를 추가하면 됩니다.

## 업무 분야 추가하기

`knowledge/services/` 에 YAML 카드를 하나 추가하면 됩니다. 형식은 `D2_PARTTIME.yaml` 을 참고하세요.
불러올 때 형식을 검사하므로, 잘못된 카드는 테스트(`test_all_cards_load_and_validate`)에서 바로 드러납니다.
