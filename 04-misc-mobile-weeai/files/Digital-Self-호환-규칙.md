# Digital Self 마스터 프롬프트와의 호환

이 문서는 `Digital Self 구축 마스터 프롬프트`(OpenCode 에 넣어 둔 것)의 조항과, Knowledge Organizer 가 그것을 어떻게 지키는지를 **코드 위치와 테스트까지** 연결해 적은 것입니다.
기준 문장은 마스터 프롬프트의 번호를 따랐습니다.

## 한 줄 요약
두 시스템은 **같은 Vault 를 쓰지만 서로의 영역에 들어가지 않습니다.**
Knowledge Organizer 는 Vault 의 *일반 폴더*에 새 노트를 만들고, OpenCode 의 Digital Self 는 `Digital Self/` 폴더 안에서만 일합니다.

```
Vault/
├─ Digital Self/        ← OpenCode(마스터 프롬프트) 전용. 이 도구는 읽지도 쓰지도 않음 (색인·검색·전송 대상에서도 빠짐)
├─ Projects/ Inbox/ …   ← 이 도구가 (승인 후) 새 노트를 만드는 곳. 기존 노트는 수정하지 않음
프로그램 폴더·DB·로그     ← Vault 밖 (예: C:\Tools\knowledge-organizer)
```

## 조항별 대응

| 마스터 프롬프트 | 이 도구의 처리 | 강제 지점 | 검증 |
|---|---|---|---|
| §1-2 ①② 일반 비서·생산성 앱으로 변형 금지 | 별개 도구로 분리. Digital Self 의 계층·모델·기억을 구현하거나 참조하지 않음 | 코드가 Digital Self 내부 문서명을 직접 읽지 않음 | `test_app_code_never_names_digital_self_internals` |
| §3.2 기존 파일 삭제·이동·수정 금지 | **새 파일 생성만** 지원. 무덮어쓰기 커밋(POSIX hard link / Windows rename). 수정·삭제·이동 API 는 501 | `create_engine.commit_no_overwrite`, `main.py` 차단 라우트 | `test_existing_files_are_never_modified`, `test_no_overwrite_primitive…`, `test_blocked_1b_endpoints_return_501` |
| §3.2 기존 프로젝트와 이름 충돌 방지 | 대상 경로가 점유되면 번호를 붙여 저장하지 않고 CONFLICT 로 중단, 새 경로를 사용자가 승인 | `create_engine._occupied` (대소문자·유니코드 무시) | `test_existing_target_is_conflict_and_untouched`, `test_case_insensitive_collision…` |
| §3.2 Digital Self 전용 디렉터리 별도 구성 | **새 폴더를 만들지 않음**(Digital Self 폴더 생성 포함) | `create_engine._guard_target` (`PARENT_FOLDER_MISSING`) | `test_missing_parent_folder_is_rejected_no_folder_created` |
| §5-1 `core/ tests/ scripts/` 를 초기 Vault 에 만들지 않음 | 프로그램은 Vault **밖**. 안에 있으면 연결 거부 | `vault.connect` (`PROJECT_INSIDE_VAULT`, `DATA_INSIDE_VAULT`) | `test_connect_refuses_when_program_folder_inside_vault`, `…data_dir_inside_vault` |
| §6-3 원본 보호 (`0-원본데이터-Raw-Data`) | Digital Self 폴더 통째로 스캔 제외. 이름이 바뀌어도 폴더 구조 표식 2개 이상이면 보호 | `paths.is_digital_self_root`, `vault._walk` | `test_digital_self_is_invisible_to_index`, `…renamed_still_protected_by_structure`, `…nested…` |
| §6-3 / §23 확정된 개인 모델 변경 금지 | 쓰기 대상 경로 검증이 보호 폴더(이름·구조)를 두 겹으로 거부 | 검증기 + `assert_not_protected` | `test_cannot_save_into_digital_self`, `test_cannot_save_into_renamed_digital_self_by_structure` |
| §7 Frontmatter 스키마 (`id`, `type`, `status`, `approval_status`, `source_refs` …) | 이 도구의 노트는 **`ko_` 접두 키**와 `title`, `tags` 만 사용. Digital Self 키를 쓰지 않아 나중에 섞여도 오인되지 않음 | `drafting.assemble_markdown` | `test_generated_notes_never_use_digital_self_frontmatter_keys` |
| §6-2 / §1-2 ⑥ AI 추론을 사용자 사실처럼 저장 금지 | 생성 노트에 출처 표식(`ko_generated_by`, `ko_engine`, `ko_source_hash`, `ko_authorship`). 규칙 기반은 요약·추론을 하지 않고, 외부 LLM 은 원문에 없는 내용을 `## AI 추론 (원문에 없는 내용)` 구간에만 쓰도록 강제. Frontmatter 는 항상 서버가 만들어 모델이 출처 표식을 덮어쓸 수 없음 | `llm.DRAFT_SYSTEM`, `assemble_markdown` | `test_heuristic_draft_has_provenance…`, `test_model_output_is_not_trusted` |
| §12 / §23 사용자 승인 없이 반영 금지, `Approve All` 은 사용자가 명시할 때만 | **모든 저장은 개별 승인**. 일괄 승인 기능 자체가 없음. 승인·거절·보류는 불변 기록 | `create_engine.approve`, DB 트리거 | `test_no_bulk_approve_exists`, `test_revisions_and_approvals_are_immutable` |
| §15 / §20 / §23 외부 전송·유료 API 는 사용자 승인 범위에서만 | 외부 LLM **기본 꺼짐**. 켜려면 환경변수 5개 + 매번 전송 내용 미리보기 + 동의 해시 일치. 월 토큰 한도, 사용량 기록 | `jobs._make_consent`, `llm.build_analyze_payload` | `tests/test_llm_consent.py` (19개) |
| §20 민감 정보 최소화 | 전송 범위: 원문 + AI 제외가 아닌 폴더의 *경로* + 유사 문서 *제목·경로* 5건. **기존 노트 본문은 전송하지 않음.** AI 제외는 하위 폴더로 상속 | `vault.effective_ai_excluded` | `test_payload_contains_no_existing_note_bodies…`, `test_ai_exclusion_is_inherited…` |
| §20 API 키 보안 | 환경변수에서만 읽음. 화면·응답·로그·DB·프롬프트에 없음 | `config.AppConfig(repr=False)` | `test_p1a22_api_key_never_exposed` |
| §20 원본과 분석 데이터 분리, 변경 이력 | 입력 원본(`sources.raw_text`)은 정규화본과 분리 보존. 모든 상태 전이는 `status_history` 에 기록 | `states.py` | `test_status_history_records_transitions` |
| §20 데이터 백업·복구 | SQLite 백업(일 7개 + 주 4개, 무결성 검사). 저장 도중 중단은 저널 기반 복구 | `backup.py`, `recovery.py` | `test_crash_at_every_stage_then_auto_safe_recovery` (7개 지점) |
| §21 구현 상태를 사실대로 | `docs/STATUS.md` 가 Planned/Designed/Implemented/Tested/Operational 로 구분. **Operational 인 항목은 없음** | — | — |
| §1-2 ⑫ 구현하지 않은 기능을 완료로 보고 금지 | 1-B 기능·Batch·Windows 실측은 *미구현/미검증*으로 명시 | `docs/STATUS.md` | — |

## OpenCode 와 같은 Vault 를 쓸 때 알아 둘 점
- OpenCode 가 Vault 의 일반 폴더에 파일을 만드는 순간과 이 도구가 같은 경로에 저장하는 순간이 겹쳐도, 이 도구는 **무덮어쓰기**라서 상대 파일을 덮지 않습니다(충돌로 중단).
- Obsidian 이 열려 있어도 됩니다. 저장은 숨김 임시 파일(`.ko-tmp-*.part`)을 만들었다가 새 이름으로 확정하며, 끝나면 임시 파일은 남지 않습니다.
- 이 도구의 DB(`data/organizer.db`)에 있는 승인·거절·수정 기록은 Digital Self 의 *Behavioral Dataset*(Stage 2) 후보가 될 수 있지만, **자동으로 넘기지 않습니다.** (아래 "연동 후보" 참고)

## 제안: Digital Self 의 `AGENTS.md` 에 추가할 문구 (적용은 사용자가 OpenCode 로)
이 도구는 Digital Self 폴더를 수정하지 않으므로 **아래는 제안일 뿐**입니다. 적용하면 마스터 프롬프트 §6-9 에 따라 `CHANGELOG.md` 에 변경 이유를 남기세요.
```
## 외부 도구가 만든 노트의 취급 (Knowledge Organizer)
- Frontmatter 에 `ko_generated_by: knowledge-organizer` 가 있는 노트는 "사용자가 승인한, 자동 구조화된 2차 자료"다.
  원문 작성자는 사용자이지만 문장은 도구가 재배치했으므로, 이 노트의 문장을 곧바로 `User Stated` 로 분류하지 않는다.
  가능하면 `ko_source_hash` 로 추적되는 원문을 사용한다.
- `## AI 추론 (원문에 없는 내용)` 구간은 `AI Inferred` 로만 다룬다.
- 이 도구는 Digital Self 폴더에 쓰지 않는다. Digital Self 폴더 안에서 `ko_generated_by` 노트를 발견하면 오류이므로 사용자에게 보고한다.
```

## 연동 후보 (미구현 — 요청하면 별도 단계로)
- 승인/거절/수정 이력을 **Digital Self 밖의 스테이징 폴더**로 내보내는 스크립트. 사용자가 직접 `0-원본데이터-Raw-Data/수정기록-Revisions/` 로 옮겨 등록(마스터 프롬프트 §17 의 "사용자가 파일 제공" 흐름 유지).
- 어느 방향으로도 **이 도구가 Digital Self 폴더에 쓰는 연동은 만들지 않습니다.**
