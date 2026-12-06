# 한동대학교 웹사이트 프로젝트 파일 모음

이 저장소는 한동대학교 관련 웹사이트 및 앱 프로토타입 파일들을 종류별로 정리한 것입니다.

## 🌐 Vercel 배포 사이트

| 카테고리 | 사이트 |
|------|------|
| 한동자리 | https://handong-jari.vercel.app |
| 뽁·뾱 알림 | https://bbok-alarm.vercel.app |
| 커리큘럼 루틴 | https://curriculum-routine.vercel.app |
| 기타·모바일 | 배포 종료 (폴더 파일은 `04-misc-mobile-weeai/`에 보관) |

> 한동자리·커리큘럼 루틴 사이트는 해당 폴더의 HTML·PDF·PNG 파일을 함께 배포하며, 각 사이트의 `files.html`에서 전체 파일 목록을 볼 수 있습니다. 뽁·뾱 알림 사이트는 `bbok-alarm` 저장소의 `web/`을 배포합니다.

## 폴더 구조

| 폴더 | 내용 |
|------|------|
| `01-handong-jari/` | 한동자리 — 스터디공간 좌석배치 및 공간 안내 웹/PDF/ZIP |
| `02-bbok-alarm/` | 뽁·뾱 알림 — 알림 프로토타입, 앱 스파이크, 설계서 |
| `03-curriculum-routine/` | 커리큘럼 루틴 — 통합 스펙, SQL 스키마, 플래너 HTML |
| `04-misc-mobile-weeai/` | 기타 · 모바일 · WeeAI — 웹사이트 최종본, 모바일 시안, WeeAI HTML |

**최신화 방법**: 새 파일은 해당 카테고리 폴더(`01`~`04`) 안에 넣고, `index.html`을 최신본으로 갱신합니다.

---

## 01-handong-jari — 한동자리 (스터디공간 좌석배치)

한동대학교 학습 공간의 좌석 현황 및 공간 둘러보기 웹 페이지 모음입니다.

- `한동 자리.zip` — 한동자리 웹사이트 압축 패키지
- `handong-jari-vercel.zip` — Vercel 배포용 패키지
- `한동자리 통합 설계 정리본.pdf` — 통합 설계 문서
- `한동대학교_GLS_스터디공간_상세자료.pdf` — GLS 스터디공간 상세 자료
- `한동자리_공간둘러보기.html` / `공유용.html` — 공간 둘러보기 페이지
- `한동자리_통합_최종.html` — 통합 최종 버전
- `한동자리_통합_최종 (1).html`, `(2).html` — 통합 최종 사본
- `한동자리_통합_최종_좌석배치.html` — 좌석 배치 전용
- `한동자리_통합_최종_시연용.html` ~ `v10.html` — 시연용 버전별 파일 (v2~v10)

---

## 02-bbok-alarm — 뽁·뾱 알림

알림 서비스 프로토타입 및 앱 스파이크 파일 모음입니다.

- `bbok_alarm_prototype.html` — 뽁 알림 프로토타입 HTML
- `ppyok-spike/` — 스파이크 코드 폴더
- `뽁 알림/` — 뽁 알림 관련 파일 폴더
- `뽁 알림.zip` — 뽁 알림 압축 패키지
- `뾱알림_Android_스파이크.zip` — 안드로이드 스파이크 패키지
- `뾱알림_모바일 시안.html` — 모바일 시안
- `뾱알림_첫통합실험_시안_수정본.html` — 첫 통합 실험 시안 수정본
- `뾱알림_통합설계서_v0.7_통합본.pdf` — 통합설계서 v0.7 통합본
- `뾱알림_통합설계서_v0_7_정리본.pdf` — 통합설계서 v0.7 정리본

---

## 03-curriculum-routine — 커리큘럼 루틴

커리큘럼 루틴 서비스 관련 스펙, 스키마, 프론트엔드 파일 모음입니다.

- `SPECIFICATION.md` — 통합 스펙 문서
- `Curriculum_Routine_Integrated_Specification_v1.1 (1).pdf` — 통합 스펙 v1.1
- `Curriculum_Routine_Integrated_Specification_v2.0.pdf` — 통합 스펙 v2.0
- `curriculum_routine_schema (2).sql` — 데이터베이스 스키마 SQL
- `pkg_v2_1_README_v2.1.md` — 패키지 README v2.1
- `DESCRIPTION.txt` — 패키지 설명
- `curriculum_routine_v2.1_full_package/` — v2.1 전체 패키지 폴더
- `curriculum_routine_v2.1_full_package.zip` — v2.1 전체 패키지 ZIP
- `커리큘럼 루틴.pdf` — 커리큘럼 루틴 문서
- `커리큘럼 루틴 워크스페이스 루틴실제.html` — 워크스페이스 루틴 실제
- `커리큘럼 루틴 워크스페이스 최종.html` — 워크스페이스 최종
- `MyCurren_통합_플래너.html` — 통합 플래너
- `MyCurren_통합_플래너_v2.html` — 통합 플래너 v2

---

## 04-misc-mobile-weeai — 기타 · 모바일 · WeeAI

기타 웹사이트 최종본, 모바일 시안, WeeAI 관련 HTML 파일 모음입니다.

- `웹사이트 최종.html` — 웹사이트 최종본
- `모바일 최종.html` — 모바일 최종본
- `모바일 웹사이트 연결 최종.html` — 모바일-웹 연결 최종
- `모바일, 웹사이트 최종(찐).html` — 모바일·웹사이트 최종(찐)
- `index (3).html` — 인덱스 HTML
- `raw-core.html` — 원시 코어 HTML
- `digital_planner (1).html` — 디지털 플래너
- `github_connection_guide.html` — GitHub 연결 가이드
- `files/` — 파일 폴더
- `files.zip` — 파일 압축
- `2`, `5.txt` — 기타 툴/텍스트 파일
- `WeeAI_*.html` — WeeAI 관련 HTML 파일 10종

---

## 연관 저장소

- **`s22600080/website-docs`** (비공개) — 문서·시안 아카이브, 카테고리별 정리 (`한동자리/`, `뽁-뾱알림/`, `커리큘럼루틴/`, `기타-WeeAI/`)
- **`s22600080/bbok-alarm`** (공개) — 뾱알림 Android/웹 실제 프로젝트

---

> ⚠️ 참고: 이 폴더는 `C:\ai`의 git 저장소와는 별개의 독립 저장소입니다. 로컬 작업 폴더: `C:\ai\github-upload`