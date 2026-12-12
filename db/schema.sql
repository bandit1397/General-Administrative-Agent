-- 이민행정사 AI 사무실 업무관리 DB (0단계)
-- 금액은 원 단위 정수, 시각은 ISO 8601 문자열(로컬 시각)로 저장합니다.

PRAGMA foreign_keys = ON;

-- 고객. 여권번호·외국인등록번호는 암호문만 저장합니다(security/crypto.py).
CREATE TABLE IF NOT EXISTS clients (
    id                INTEGER PRIMARY KEY,
    name              TEXT NOT NULL,
    nationality       TEXT,
    language          TEXT NOT NULL DEFAULT 'ko',
    phone             TEXT,
    email             TEXT,
    passport_no_enc   TEXT,
    alien_reg_no_enc  TEXT,
    consent_at        TEXT,              -- 개인정보 수집·이용 동의 시각
    created_at        TEXT NOT NULL
);

-- 상담 기록 (대화 원문과 AI가 추출한 구조화 정보)
CREATE TABLE IF NOT EXISTS consultations (
    id            INTEGER PRIMARY KEY,
    case_id       INTEGER NOT NULL REFERENCES cases(id),
    speaker       TEXT NOT NULL CHECK (speaker IN ('client', 'ai', 'admin')),
    message       TEXT NOT NULL,
    extracted     TEXT,                  -- JSON
    created_at    TEXT NOT NULL
);

-- 사건. 문의 단계부터 하나의 행으로 관리하고, 입금 확인 시 사건번호를 붙입니다.
CREATE TABLE IF NOT EXISTS cases (
    id            INTEGER PRIMARY KEY,
    request_no    TEXT NOT NULL UNIQUE,  -- REQ-2026-001
    case_no       TEXT UNIQUE,           -- IM-2026-001 (입금확인 후)
    client_id     INTEGER NOT NULL REFERENCES clients(id),
    service_code  TEXT NOT NULL,
    state         TEXT NOT NULL,
    intake        TEXT,                  -- JSON: 상담에서 모은 입력값
    receipt_no    TEXT,                  -- 출입국 접수번호 (행정사 입력)
    result        TEXT,                  -- 허가 결과 (행정사 입력)
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

-- 상태 변경 이력: 누가, 언제, 어디서 어디로
CREATE TABLE IF NOT EXISTS case_events (
    id          INTEGER PRIMARY KEY,
    case_id     INTEGER NOT NULL REFERENCES cases(id),
    from_state  TEXT,
    to_state    TEXT NOT NULL,
    actor_role  TEXT NOT NULL,
    actor_id    TEXT,
    note        TEXT,
    created_at  TEXT NOT NULL
);

-- 행정사 승인 요청
CREATE TABLE IF NOT EXISTS approvals (
    id            INTEGER PRIMARY KEY,
    case_id       INTEGER NOT NULL REFERENCES cases(id),
    summary       TEXT NOT NULL,
    eligibility   TEXT,                  -- JSON: check_eligibility 결과
    status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending', 'approved', 'rejected', 'revise')),
    decided_by    TEXT,
    decision_note TEXT,
    requested_at  TEXT NOT NULL,
    decided_at    TEXT
);

-- 견적. 정부 수수료와 대행 보수를 분리해 저장합니다.
CREATE TABLE IF NOT EXISTS quotations (
    id            INTEGER PRIMARY KEY,
    case_id       INTEGER NOT NULL REFERENCES cases(id),
    service_fee   INTEGER NOT NULL,
    vat           INTEGER NOT NULL,
    total         INTEGER NOT NULL,
    gov_fee_note  TEXT NOT NULL,
    scope         TEXT,                  -- JSON 목록
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS contracts (
    id            INTEGER PRIMARY KEY,
    case_id       INTEGER NOT NULL REFERENCES cases(id),
    quotation_id  INTEGER NOT NULL REFERENCES quotations(id),
    body          TEXT NOT NULL,
    signed_at     TEXT,
    created_at    TEXT NOT NULL
);

-- 결제. confirmed_by가 있어야 확인된 입금입니다.
CREATE TABLE IF NOT EXISTS payments (
    id            INTEGER PRIMARY KEY,
    case_id       INTEGER NOT NULL REFERENCES cases(id),
    amount        INTEGER NOT NULL,
    method        TEXT NOT NULL,
    reference     TEXT,
    confirmed_by  TEXT,
    confirmed_at  TEXT,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id            INTEGER PRIMARY KEY,
    case_id       INTEGER NOT NULL REFERENCES cases(id),
    doc_type      TEXT NOT NULL,
    file_path     TEXT,
    status        TEXT NOT NULL DEFAULT 'submitted'
                  CHECK (status IN ('submitted', 'accepted', 'rejected')),
    note          TEXT,
    created_at    TEXT NOT NULL,
    UNIQUE (case_id, doc_type)
);

-- 체류 만료일, 허가기간 등 기한
CREATE TABLE IF NOT EXISTS deadlines (
    id            INTEGER PRIMARY KEY,
    client_id     INTEGER NOT NULL REFERENCES clients(id),
    case_id       INTEGER REFERENCES cases(id),
    kind          TEXT NOT NULL,
    due_date      TEXT NOT NULL,         -- YYYY-MM-DD
    note          TEXT,
    created_at    TEXT NOT NULL
);

-- AI와 사람의 모든 쓰기 행동
CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY,
    actor_role  TEXT NOT NULL,
    actor_id    TEXT,
    action      TEXT NOT NULL,
    target      TEXT,
    detail      TEXT,                    -- JSON
    created_at  TEXT NOT NULL
);

-- 고객 포털 접속 코드. 원문 코드는 저장하지 않고 해시만 저장합니다.
CREATE TABLE IF NOT EXISTS portal_tokens (
    id           INTEGER PRIMARY KEY,
    client_id    INTEGER NOT NULL REFERENCES clients(id),
    token_hash   TEXT NOT NULL UNIQUE,
    created_by   TEXT,
    created_at   TEXT NOT NULL,
    revoked_at   TEXT
);

CREATE INDEX IF NOT EXISTS idx_cases_client ON cases(client_id);
CREATE INDEX IF NOT EXISTS idx_events_case ON case_events(case_id);
CREATE INDEX IF NOT EXISTS idx_deadlines_due ON deadlines(due_date);

-- 업로드한 서류 파일. 파일은 암호화해 uploads/ 에 저장하고, 여기에는 정보만 남깁니다.
CREATE TABLE IF NOT EXISTS uploads (
    id             INTEGER PRIMARY KEY,
    case_id        INTEGER NOT NULL REFERENCES cases(id),
    doc_type       TEXT NOT NULL,
    stored_name    TEXT NOT NULL UNIQUE,
    original_name  TEXT,
    content_type   TEXT NOT NULL,
    size           INTEGER NOT NULL,
    sha256         TEXT NOT NULL,
    actor_role     TEXT NOT NULL,
    created_at     TEXT NOT NULL
);

-- 만료일 알림. 시스템이 초안을 만들고, 행정사가 승인해야 고객에게 보입니다/보냅니다.
CREATE TABLE IF NOT EXISTS reminders (
    id           INTEGER PRIMARY KEY,
    deadline_id  INTEGER NOT NULL REFERENCES deadlines(id),
    client_id    INTEGER NOT NULL REFERENCES clients(id),
    bucket       INTEGER NOT NULL,               -- 90 / 60 / 30 (일 전)
    language     TEXT NOT NULL,
    body         TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'draft'
                 CHECK (status IN ('draft', 'approved', 'sent', 'skipped')),
    decided_by   TEXT,
    decided_at   TEXT,
    sent_at      TEXT,
    sent_via     TEXT,
    created_at   TEXT NOT NULL,
    UNIQUE (deadline_id, bucket)
);

-- 행정사 ⇄ 고객 대화창 (사건별). body 는 원문, body_ko 는 행정사용 한국어, body_client 는 고객 언어.
CREATE TABLE IF NOT EXISTS case_messages (
    id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL REFERENCES cases(id),
    sender TEXT NOT NULL CHECK (sender IN ('client','admin')), author TEXT NOT NULL,
    lang TEXT NOT NULL, body TEXT NOT NULL, body_ko TEXT, body_client TEXT,
    translated INTEGER NOT NULL DEFAULT 0, read_at TEXT, created_at TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'chat',   -- chat 일반 / request 서류 요청 / guide 절차·서류 안내 / upload 고객 서류 제출 알림
    docs TEXT);                          -- 요청·안내한 서류 목록(JSON). 고객 화면에서 바로 올리기 버튼이 붙습니다.
CREATE INDEX IF NOT EXISTS idx_case_messages_case ON case_messages(case_id, id);

-- 이메일 송수신 기록 (대화창 메시지를 메일로 보내고, 고객 답장을 가져옴)
CREATE TABLE IF NOT EXISTS mail_log (
    id INTEGER PRIMARY KEY, case_id INTEGER REFERENCES cases(id), message_id INTEGER REFERENCES case_messages(id),
    direction TEXT NOT NULL CHECK (direction IN ('out','in')), address TEXT, subject TEXT,
    status TEXT NOT NULL CHECK (status IN ('sent','failed','imported','rejected')), note TEXT, created_at TEXT NOT NULL);

-- AI·서식 서류 초안 (위임장, 통합신청서 기재 사항, 사유서, 기타). 행정사가 고쳐 확정한 뒤 인쇄합니다.
CREATE TABLE IF NOT EXISTS drafted_docs (
    id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL REFERENCES cases(id), kind TEXT NOT NULL, title TEXT NOT NULL,
    body TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','final')),
    version INTEGER NOT NULL DEFAULT 1, ai_used INTEGER NOT NULL DEFAULT 0, warnings TEXT,
    created_by TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    finalized_by TEXT, finalized_at TEXT);
CREATE INDEX IF NOT EXISTS idx_drafted_docs_case ON drafted_docs(case_id, id);

-- AI 사건 요약 (상담 정보·상담 기록·대화창을 반영). 승인함과 사건 화면에 최신 요약을 보여 줍니다.
CREATE TABLE IF NOT EXISTS case_briefs (
    id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL REFERENCES cases(id), body TEXT NOT NULL,
    ai_used INTEGER NOT NULL DEFAULT 0, created_by TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_case_briefs_case ON case_briefs(case_id, id);
