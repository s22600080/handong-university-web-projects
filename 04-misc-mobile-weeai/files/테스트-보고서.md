# 테스트 보고서

실행 환경: Linux 샌드박스 · Python 3.12.3 · FastAPI 0.165.0 · uvicorn 0.54.0 · PyYAML 6.0.3 · SQLite 3.45.1
**Windows 와 실제 브라우저, 실제 LLM 호출은 이 환경에서 실행하지 못했습니다.** (`docs/STATUS.md` 참고)

## 1. 자동 테스트 (pytest): 191개 통과, 0개 실패
| 파일 | 통과 | 다루는 것 |
|---|---|---|
| `test_acceptance_extra.py` | 24 | 설계서 수용 테스트 보완, 안전 검사, 리비전 불러오기, 프런트엔드 정적 가드, 마스터 프롬프트 호환 |
| `test_api.py` | 17 | 세션·Host·Origin, 오류 형식, 전체 흐름(HTTP), TXT 업로드, 501 차단, 복구 API, 백업 |
| `test_crash_recovery.py` | 20 | 7개 단계 강제 중단 후 복구, 외부 파일 보호, 손상 임시 파일, 조작된 저널, 예상 밖 오류 |
| `test_create_flow.py` | 21 | 승인 전 무쓰기, 무덮어쓰기, 충돌, 새 폴더 금지, 보호 폴더 저장 거부, 멱등성, 동시 승인, 서버 재검증 |
| `test_llm_consent.py` | 19 | 기본 꺼짐, 동의 해시, 전송 범위, 모델 출력 불신, 예산 한도, 키 비노출 (가짜 클라이언트) |
| `test_paths.py` | 26 | 경로 정규화·거부 규칙, 보호 폴더(이름·구조), 심볼릭 링크 이탈, 임시 파일 규칙, 바이트 한도 |
| `test_scanner_and_protection.py` | 14 | 읽기 전용 스캔, Digital Self 비색인, ID 중복, 연결 거부(보호 폴더·프로그램이 Vault 안) |
| `test_sources_drafting_validator.py` | 23 | 입력(UTF-8/CP949/중복), 검증기, 규칙 기반 초안(문장 손실 없음·출처 표식) |
| `test_states.py` | 27 | 상태 전이표 12×12 전수, Job 상태 계산표, 전이 함수 밖 직접 UPDATE 금지(정적), 불변 테이블 |

전체 로그: `pytest_full.log` (함께 제출)

## 2. 변조 점검(mutation): 테스트가 실제로 회귀를 잡는지
핵심 안전 장치를 일부러 망가뜨린 복사본에 테스트를 돌려, 실패하는지 확인했습니다. **10개 중 10개 탐지**.
처음에는 M9 를 놓쳤고(상태 검사가 먼저 막아서 서버 재검증 방어선이 가려져 있었음), 이를 직접 검증하는 테스트를 추가한 뒤 다시 확인했습니다.

| 결과 | 망가뜨린 것 | 잡아낸 테스트 |
|---|---|---|
| M1 무덮어쓰기 커밋을 os.replace(덮어쓰기)로 변조 | 탐지됨 | `test_no_overwrite_primitive_on_posix_and_windows_semantics` |
| M2 스캐너가 Digital Self 를 건너뛰지 않도록 변조 | 탐지됨 | `test_digital_self_hidden_over_http` |
| M3 쓰기 경로의 보호 폴더 검사(이름·구조) 제거 | 탐지됨 | `test_cannot_save_into_renamed_digital_self_by_structure` |
| M4 AI 제외의 하위 폴더 상속 제거 | 탐지됨 | `test_ai_exclusion_and_folder_listing_over_http` |
| M5 전송 동의 해시 검사 제거 | 탐지됨 | `test_wrong_consent_hash_is_refused` |
| M6 대소문자 무시 점유 검사 제거 | 탐지됨 | `test_case_insensitive_collision_is_conflict` |
| M7 상태 전이 검사 제거(모든 전이 허용) | 탐지됨 | `test_reject_defer_resume_cancel_retry_over_http` |
| M8 기존 노트 본문을 LLM payload 에 포함하도록 변조 | 탐지됨 | `test_payload_contains_no_existing_note_bodies_no_digital_self_no_excluded` |
| M9 승인 시 서버 검증 생략(검증 실패 리비전 승인 허용) | 탐지됨 | `test_server_revalidates_at_approval_even_when_stored_status_says_ok` |
| M10 멱등 키 재사용 검사 제거 | 탐지됨 | `test_idempotency_key_reuse_with_different_request_is_rejected` |

## 3. 실제 서버를 띄운 점검
- `scripts/smoke_http.py` (실제 uvicorn 서버, 실제 HTTP): **25/25** — 토큰·Host·Origin·CSP·차단 API·초안 생성·안전 검사·거절. 점검 전후 Vault 전체(Digital Self 포함) 해시 동일.
- `scripts/e2e/ui_e2e.mjs` (실제 서버 + jsdom 으로 화면 조작): **34/34** — Vault 연결 → 입력 → 초안 → 편집(검증 실패/통과) → 리비전 불러오기 → 승인 → 거절 → 보류·해제 → 이력 → 백업 → 연결 해제, 원문 속 HTML 실행 시도(XSS) 차단.
- 위 화면 점검 전체 동안: **Digital Self 폴더 바이트 동일**, 기존 파일 변경 0건, 새로 생긴 파일은 승인한 노트 1개뿐, `.ko-tmp-*` 임시 파일 잔존 0개.

## 4. 파일 시스템 점검 (`scripts/verify_platform.py`, Linux)
    PASS  임시 파일을 새 경로로 확정한다
    PASS  이미 있는 파일은 덮어쓰지 않는다 (FileExistsError)
    PASS  대상 파일이 열려 있어도 덮어쓰지 않는다
    INFO  이 파일 시스템은 대소문자를 구분합니다
    PASS  대소문자만 다른 이름도 점유로 감지한다
    PASS  한글 NFC/NFD 이름 차이를 같은 이름으로 본다
    PASS  긴 파일명(한글 70자)을 만들 수 있다
    PASS  경로 가드가 'CON.md' 를 거부한다
    PASS  경로 가드가 'a:b.md' 를 거부한다
    PASS  경로 가드가 '끝점.md.' 를 거부한다
    PASS  경로 가드가 'x?.md' 를 거부한다
    PASS  심볼릭 링크 경로를 거부한다
    11/11 통과

이 스크립트는 한글 파일명이 Linux/macOS 의 255바이트 한도를 넘을 수 있는 실제 문제를 발견했고(수정함), 같은 점검을 **내 Windows PC 에서 돌려야** 합니다.

## 5. 외부 API 요청 형식 확인
`AnthropicHTTPClient` 가 실제 엔드포인트(`api.anthropic.com/v1/messages`)에 도달해 **HTTP 401 authentication_error** 를 받는 것까지 확인했습니다(잘못된 키 사용, 사용자 데이터 전송 없음). 성공 응답 처리는 가짜 클라이언트로만 검증했습니다.

## 6. 확인하지 못한 것
- Windows: `os.rename` 무덮어쓰기, 파일 잠금(Obsidian·백신·동기화), 260자 경로
- 실제 브라우저: CSP 적용 상태에서의 동작, 글꼴·레이아웃, 접근성 도구
- Obsidian 에서 생성 노트가 의도대로 보이는지
- 실제 LLM 성공 응답과 모델별 JSON 준수율
- 수만 개 노트 규모의 스캔 속도
