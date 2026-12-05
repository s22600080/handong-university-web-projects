// 실제 서버 + jsdom 으로 화면을 조작하는 종단 간 점검.
// 사용: node ui_e2e.mjs <baseUrl> <vaultPath>   (서버는 별도로 실행 중이어야 한다)
import { JSDOM } from 'jsdom';

const BASE = process.argv[2];
const VAULT = process.argv[3];
const out = { steps: [], errors: [] };
const ok = (name, cond, extra) => { out.steps.push({ name, ok: !!cond, extra }); if (!cond) out.errors.push(name + (extra ? ' :: ' + JSON.stringify(extra) : '')); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const dom = await JSDOM.fromURL(BASE + '/', {
  runScripts: 'dangerously', resources: 'usable', pretendToBeVisual: true,
  beforeParse(window) {
    window.fetch = (url, opts = {}) => {
      const u = new URL(url, BASE + '/');
      return fetch(u, { ...opts, headers: { ...(opts.headers || {}), Origin: BASE } });
    };
    window.confirm = () => true;
    window.addEventListener('error', (e) => out.errors.push('window error: ' + e.message));
  },
});
const { window } = dom; const { document } = window;
const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];
async function waitFor(fn, label, ms = 8000) {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) { try { const v = fn(); if (v) return v; } catch (e) { /* retry */ } await sleep(60); }
  ok('대기 실패: ' + label, false); throw new Error('timeout ' + label);
}
const click = (el) => el.dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
const setVal = (el, v) => { el.value = v; el.dispatchEvent(new window.Event('input', { bubbles: true })); el.dispatchEvent(new window.Event('change', { bubbles: true })); };
const navTo = (label) => click($$('#nav button').find((b) => b.textContent.startsWith(label)));
const toast = () => $('#toast').textContent;

// 1. 초기 화면: Vault 미연결이면 Vault 화면
await waitFor(() => $('#view h1'), '첫 화면');
ok('Vault 미연결 상태에서 Vault 화면이 열린다', $('#view h1').textContent === 'Vault');
ok('보호 안내 문구가 항상 보인다', $('.guard-note').textContent.includes('Digital Self'));
ok('세션 토큰 자리표시자가 치환되었다', !document.querySelector('meta[name="ko-session-token"]').content.includes('__SESSION'));

// 2. Vault 연결
setVal($('#vaultName'), 'MyVault'); setVal($('#vaultPath'), VAULT);
click($('#connectBtn'));
await waitFor(() => $('#scanKv'), '스캔 결과');
const kv = $('#scanKv').textContent;
ok('보호 폴더 제외가 스캔 결과에 표시된다', kv.includes('Digital Self'));
ok('ID 중복이 오류가 아닌 정보로 표시된다', kv.includes('오류 아님'));
await waitFor(() => $('#docQuery'), '문서 검색 영역');
const folderPaths = $$('#vaultBody table tbody tr td:first-child').map((e) => e.textContent);
ok('폴더 목록에 Digital Self 가 없다', folderPaths.length > 0 && !folderPaths.some((p) => p.includes('Digital') || p.includes('Raw-Data')), folderPaths);
setVal($('#docQuery'), '비밀'); click($$('#vaultBody button').find((b) => b.textContent === '검색'));
await sleep(500);
ok('보호 폴더의 문서는 검색되지 않는다', $('#docResults').textContent.includes('결과 없음'));

// 3. 새 입력 → 초안 → 검토
navTo('새 입력');
await waitFor(() => $('#rawText'), '입력 화면');
const opts = $$('#folderSelect option').map((o) => o.textContent);
ok('저장 폴더 선택지에 Digital Self 가 없다', !opts.some((o) => o.includes('Digital')), opts);
ok('LLM 라디오는 꺼져 있다', $('input[name="prov"][value="llm"]').disabled === true);
setVal($('#rawText'), '프로젝트 AI 회의록\n\n예산 논의\n- 인건비\n- 일정 조율\n\n다음 주에 결정한다.\n');
click($('#startBtn'));
await waitFor(() => $('#contract'), '검토 화면', 15000);
const path1 = $('#targetPath').value;
ok('초안 경로가 기존 폴더 안에 제안된다', path1.endsWith('.md') && path1.startsWith('Projects/AI/'), path1);
ok('저장 전 확인 패널에 보장 문구가 있다', $('#contract').textContent.includes('덮어쓰지 않습니다') && $('#contract').textContent.includes('Digital Self'));
await waitFor(() => $('#precheck') && $('#precheck').textContent.includes('대상 경로 비점유'), '안전 검사 표시');
ok('안전 검사 항목이 모두 통과로 표시된다', $$('#precheck .badge').length >= 6 && $$('#precheck .badge').every((b) => b.textContent === '통과'), $$('#precheck .badge').map((b) => b.textContent));
ok('검토 대기 상태에서는 승인 버튼이 활성이다', $('#approveBtn').disabled === false);
ok('승인 전에는 편집 저장 버튼이 비활성이다', $('#saveRevBtn').disabled === true);

// 4. 편집 → 승인 차단 → 새 리비전 → 승인
const ed = $('#editor'); setVal(ed, ed.value + '\n- 사용자가 추가한 줄\n');
ok('편집하면 승인 버튼이 잠긴다', $('#approveBtn').disabled === true);
ok('편집하면 리비전 저장 버튼이 켜진다', $('#saveRevBtn').disabled === false);
setVal($('#targetPath'), 'Inbox/회의록-ui.txt');
click($('#saveRevBtn'));
await waitFor(() => $('#problems'), '검증 오류 표시');
ok('잘못된 확장자는 검증 실패로 표시되고 EDITED 상태가 된다', $('#problems').textContent.includes('PATH_NOT_MARKDOWN') && $('#view').textContent.includes('편집됨'));
ok('검증 실패 상태에서는 승인 버튼이 없다', !$('#approveBtn') || $('#approveBtn').parentElement === null || !document.contains($('#approveBtn')));
setVal($('#targetPath'), 'Inbox/회의록-ui.md');
click($('#saveRevBtn'));
await waitFor(() => $('#approveBtn') && document.contains($('#approveBtn')) && $('#approveBtn').disabled === false, '재검증 후 승인 가능', 8000);
const restoreBtn = $$('#revTable button').find((b) => b.textContent === '불러오기');
ok('리비전 표에 과거 리비전 불러오기 버튼이 있다', !!restoreBtn);
click(restoreBtn);
await waitFor(() => !$('#editor').value.includes('사용자가 추가한 줄'), '과거 리비전 내용 복원');
ok('불러오기만으로는 승인할 수 없다(새 리비전 저장 필요)', $('#approveBtn').disabled === true && $('#saveRevBtn').disabled === false);
click($('#saveRevBtn'));
await waitFor(() => $('#approveBtn') && $('#approveBtn').disabled === false && $$('#revTable tbody tr').length >= 4, '되돌린 새 리비전 저장');
ok('되돌리기는 새 리비전으로 쌓인다(과거 리비전 보존)', $$('#revTable tbody tr').length >= 4, $$('#revTable tbody tr').length);
click($('#approveBtn'));
await waitFor(() => $('#view').textContent.includes('저장됨') && $('a[href^="obsidian://"]'), '저장 완료', 8000);
ok('저장 완료 후 Obsidian 링크가 생긴다', decodeURIComponent($('a[href^="obsidian://"]').getAttribute('href')).includes('Projects/AI/프로젝트 AI 회의록'));
ok('저장 완료 토스트', toast().includes('저장했습니다'), toast());

// 5. 두 번째 입력 → 거절, 세 번째 입력 → 보류 → 해제
async function newJob(text) {
  navTo('새 입력'); await waitFor(() => $('#rawText'), '입력 화면2');
  setVal($('#rawText'), text); click($('#startBtn')); await waitFor(() => $('#contract') && $('#approveBtn'), '검토 화면2', 15000);
}
await newJob('거절할 글\n\n필요 없는 내용이다.\n');
click($$('#reviewPane button').find((b) => b.textContent === '거절'));
await waitFor(() => $('#view').textContent.includes('거절됨'), '거절됨');
ok('거절 후 승인 버튼이 사라진다', !$('#approveBtn'));
await newJob('보류할 글\n\n나중에 볼 내용이다.\n');
click($$('#reviewPane button').find((b) => b.textContent === '보류'));
await waitFor(() => $$('#reviewPane button').some((b) => b.textContent === '보류 해제'), '보류됨');
click($$('#reviewPane button').find((b) => b.textContent === '보류 해제'));
await waitFor(() => $('#approveBtn'), '보류 해제 후 승인 가능');
ok('보류 해제 후 다시 승인 가능', true);

// 6. 이력·설정·개요
navTo('이력'); await waitFor(() => $('#approvalTable'), '이력');
const rows = $$('#approvalTable tbody tr').map((r) => r.textContent);
ok('이력에 승인·거절·보류가 모두 기록된다', rows.some((r) => r.includes('승인')) && rows.some((r) => r.includes('거절')) && rows.some((r) => r.includes('보류')), rows.length);
navTo('설정'); await waitFor(() => $('#backupBtn'), '설정');
ok('설정에 보호 폴더가 표시된다', $('#view').textContent.includes('Digital Self'));
click($('#backupBtn')); await waitFor(() => $('#backupMsg').textContent.includes('백업 완료'), '백업');
ok('백업 무결성 ok', $('#backupMsg').textContent.includes('integrity') === false && $('#backupMsg').textContent.includes('ok'));
navTo('복구'); await waitFor(() => $('#view').textContent.includes('미완료 저장 작업이 없습니다'), '복구 화면');
ok('복구 대기 없음', true);
navTo('개요'); await waitFor(() => $('#view h1') && $('#view h1').textContent === '개요' && $('#metrics'), '개요');
ok('개요에 Vault 경로가 표시된다', $('#view').textContent.includes('MyVault'));
ok('개요 지표가 표시된다', $('#metrics').textContent.includes('오늘 입력') && $('#metrics').textContent.includes('승인 대기'));
ok('최근 생성 노트에 방금 저장한 경로가 보인다', $('#recentSaved') && $('#recentSaved').textContent.includes('Projects/AI/프로젝트 AI 회의록.md'));

// 7. XSS: 사용자가 쓴 제목이 DOM 에서 실행되지 않는다
await newJob('<img src=x onerror="window.__pwned=1"> 위험한 제목\n\n본문 <script>window.__pwned=1</script> 이다.\n');
ok('원문 속 HTML 이 실행되지 않는다', window.__pwned === undefined);

navTo('Vault'); await waitFor(() => $('#disconnectBtn'), '연결 해제 버튼');
click($('#disconnectBtn'));
await waitFor(() => toast().includes('연결을 해제했습니다'), '해제 토스트');
navTo('새 입력'); await waitFor(() => $('#view').textContent.includes('먼저 Vault 를 연결하세요'), '연결 해제 후 입력 차단');
ok('연결 해제 후에는 입력 화면이 막힌다', !$('#rawText'));

console.log(JSON.stringify(out));
window.close();
process.exit(out.errors.length ? 1 : 0);
