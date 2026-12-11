# General Administrative Agent

이민행정사 사무실용 **단일 AI Agent + Python 업무 도구** 시스템입니다.
설계는 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)를, 구조도는 `docs/architecture.html`을 브라우저로 열어 보세요.

## 현재 단계: 0단계 (업무 엔진)

AI와 웹 화면은 아직 없습니다. AI가 나중에 호출할 업무 도구, 그리고 AI가 어길 수 없는 규칙을 먼저 만들었습니다.

| 구성 | 파일 | 내용 |
|---|---|---|
| 사건 상태머신 | `workflow/state_machine.py` | 13단계 순서, 역할별 이동 권한, 가드 조건 |
| 업무 DB | `db/schema.sql` | 고객·사건·승인·견적·계약·결제·서류·기한·감사기록 |
| 규칙 카드 | `knowledge/services/*.yaml` | 업무 4종의 요금표, 필요 입력, 검사 기준, 서류 목록 |
| 업무 도구 | `tools/` | 요건 검토, 수임료, 고객, 사건, 승인, 계약, 결제, 서류, 기한 |
| 보안 | `security/` | 역할·권한, 고유식별정보 암호화와 마스킹, 감사기록 |

> 규칙 카드의 금액과 기준값은 **가상 샘플**입니다(`verified: false`).
> 행정사가 최신 체류자격별 안내매뉴얼로 확인하고 고친 뒤 `verified: true` 로 바꿔야 합니다.
> 확인 전 카드의 요건 검토 종합 결과는 항상 "확인 필요"로 나옵니다.

## 실행

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt   # macOS/Linux: .venv/bin/python
.venv/Scripts/python -m pytest -q                         # 테스트
.venv/Scripts/python scripts/demo_stage0.py               # 가상 사례 전체 흐름 데모
```

실제 DB에 고객을 등록하려면 고유식별정보 암호화 키가 필요합니다. 키는 저장소에 넣지 말고 환경변수로 설정하세요.

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# 출력된 값을 환경변수 GAA_SECRET_KEY 로 설정
```

## 업무 분야 추가하기

`knowledge/services/` 에 YAML 카드를 하나 추가하면 됩니다. 형식은 `D2_PARTTIME.yaml` 을 참고하세요.
불러올 때 형식을 검사하므로, 잘못된 카드는 테스트(`test_all_cards_load_and_validate`)에서 바로 드러납니다.
