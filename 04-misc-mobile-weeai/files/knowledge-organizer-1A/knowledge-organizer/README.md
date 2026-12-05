# Knowledge Organizer — 1-A

텍스트를 붙여넣거나 `.txt` 파일을 넣으면 **구조화된 Markdown 초안**을 만들고, 내가 검토·수정·**승인한 것만** Obsidian Vault에 **새 노트로** 저장하는 로컬 프로그램입니다.

> 이 프로그램은 **Digital Self 와 별개의 도구**입니다. Digital Self 의 일부가 아니며, Digital Self 폴더를 읽지도 쓰지도 않습니다.
> 자세한 호환 규칙은 [`docs/DIGITAL_SELF_COMPAT.md`](docs/DIGITAL_SELF_COMPAT.md) 를 보세요.

## 반드시 지키는 것
- 승인하기 전에는 Vault 에 **파일을 만들지도, 바꾸지도, 지우지도 않습니다.**
- 이미 있는 노트는 **수정·삭제·이동·덮어쓰기를 하지 않습니다.** (새 파일 생성만 지원)
- **새 폴더를 만들지 않습니다.** 이미 있는 폴더만 고를 수 있습니다.
- `Digital Self` 폴더(이름을 바꿔도 폴더 구조로 감지)는 **스캔·검색·저장·외부 전송에서 완전히 제외**됩니다.
- 외부 LLM 은 **기본 꺼짐**입니다. 켜더라도 전송 내용을 미리 보고 동의한 경우에만 보내며, 기존 노트의 본문은 보내지 않습니다.
- 서버는 `127.0.0.1` 에서만 듣고, 세션 토큰·Host·Origin 을 검사합니다.

## 설치 위치 (중요)
**프로그램 폴더를 Vault 안에 두지 마세요.** Vault 는 지식의 원본 저장소이지 프로그램 작업 공간이 아닙니다.
Vault 안에 있으면 연결을 거부합니다. 예) `C:\Tools\knowledge-organizer\` (Vault 는 `D:\Notes\MyVault`)

## 실행
- **Windows**: `run.bat` 더블클릭 (처음에는 가상환경과 패키지를 자동 설치합니다. Python 3.10+ 필요)
- 그 외: `pip install -r requirements.txt` 후 `python run.py`

브라우저가 `http://127.0.0.1:8000/` 을 엽니다. 포트를 바꾸려면 환경변수 `KO_PORT`.

## 처음 쓰는 순서
1. **Vault** 화면에서 Vault 이름과 폴더 경로를 입력하고 *연결 및 스캔*. (읽기 전용)
2. **새 입력**에서 텍스트를 붙여넣거나 `.txt` 선택 → *초안 만들기*.
3. **작업 · 검토**에서 경로·본문을 확인합니다. 고쳤다면 *새 리비전 저장*으로 검증을 통과시킵니다.
4. *승인 — 새 노트로 저장*. 저장되면 Obsidian 에서 바로 보입니다.
5. 저장 도중 멈췄다면 **복구** 화면에서 안내에 따릅니다. (대상 파일은 절대 덮어쓰거나 지우지 않습니다)

## 외부 LLM (선택)
환경변수를 **모두** 설정해야 켜집니다. 모델 이름에는 기본값이 없습니다.
```
KO_LLM_ENABLED=1
ANTHROPIC_API_KEY=...            # 서버 메모리에만 있고 화면·응답·DB 에 저장되지 않습니다
KO_LLM_MODEL_ANALYZE=...         # 1단계(분석·분류)용 모델
KO_LLM_MODEL_DRAFT=...           # 2단계(초안 작성)용 모델 (같은 모델이어도 됩니다)
KO_LLM_MONTHLY_TOKEN_LIMIT=...   # 월 토큰 한도. 넘을 수 있으면 시작하지 않습니다
```
사용 흐름: *새 입력 → 외부 LLM → 전송 내용 미리보기 → 동의 체크 → 시작*. 유료 API 이므로 비용은 사용자의 책임입니다.

## 점검 방법
| 목적 | 명령 | 필요한 것 |
|---|---|---|
| 자동 테스트(서비스·HTTP) | `pip install -r requirements-dev.txt` → `python -m pytest` | 없음 |
| 실행 중인 서버 점검 | `python scripts/smoke_http.py [--vault 경로]` | 서버 실행 중 |
| **내 PC 파일 시스템 점검** | `python scripts/verify_platform.py D:\Notes` | 임시 폴더 1개 생성 후 삭제 |
| 화면 종단 점검(선택) | `scripts/e2e/` 참고 | Node.js, `npm i jsdom` |

## 폴더 구성
```
backend/      core(경로 가드·상태 전이·검증) · services(스캔·입력·초안·LLM·저장·복구·백업) · db(스키마) · main.py(HTTP)
frontend/     index.html · app.css · app.js   (외부 리소스 없음, innerHTML 미사용)
tests/        pytest 191개
scripts/      smoke_http.py · verify_platform.py · e2e/
docs/         DIGITAL_SELF_COMPAT.md · DESIGN_DELTA.md · STATUS.md · WINDOWS_CHECKLIST.md
data/         (실행 시 생성) organizer.db · backups/ · logs/   ← Vault 밖에 있어야 함
```

## 범위
1-A 는 **새 노트 생성**만 합니다. 기존 노트 수정·이동·병합, 새 폴더 생성, File Watcher, 중복 판정 강화, 대량(Batch) 처리는 포함하지 않습니다.
무엇이 어디까지 검증되었는지는 [`docs/STATUS.md`](docs/STATUS.md) 에 있는 그대로입니다.
