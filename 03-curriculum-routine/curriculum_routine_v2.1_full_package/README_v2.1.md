# 커리큘럼 루틴 (Curriculum Routine) v2.1 통합 패키지

## 패키지 구성
1. `curriculum_routine_schema_v2.1.sql` : PostgreSQL 15+ 프로덕션 DDL (무결성 트리거, 자정 넘김 분할 조회 함수, 푸시 토큰, 취소 사유 포함)
2. `backend_app.py` : FastAPI 기반 백엔드 API 및 핵심 규칙 엔진(총량 불변식 검증, 멱등성 처리, 연쇄 롤백 구현)
3. `index_v2.1.html` : 고도화된 프론트엔드 웹/PWA 클라이언트 (모바일 터치 드래그, 단원 계층 지원, 설정 변경 시 dry-run 미리보기)

## 로컬 실행 방법
### 1) PostgreSQL 데이터베이스 초기화
```bash
createdb curriculum_routine
psql -d curriculum_routine -f curriculum_routine_schema_v2.1.sql
```

### 2) FastAPI 백엔드 서버 실행
```bash
pip install fastapi uvicorn psycopg[binary] pydantic
export DATABASE_URL="postgresql://postgres:postgres@localhost:5432/curriculum_routine"
uvicorn backend_app:app --reload --port 8000
```

### 3) 프론트엔드 실행
- `index_v2.1.html`을 로컬 웹 서버(`npx serve .` 또는 `python -m http.server 3000`)로 실행합니다.
- Web Crypto API(`crypto.subtle`) 보안을 위해 `http://localhost` 또는 `https://` 환경에서 접속해야 합니다.
