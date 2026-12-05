(() => {
  'use strict';

  const TOKEN = document.querySelector('meta[name="ko-session-token"]').content;
  const $ = (sel, root = document) => root.querySelector(sel);

  // ---------------------------------------------------------------- DOM helpers (문자열을 HTML 로 해석하지 않는다)
  function h(tag, props = {}, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v === undefined || v === null || v === false) continue;
      if (k === 'class') el.className = v;
      else if (k === 'text') el.textContent = v;
      else if (k.startsWith('on')) el.addEventListener(k.slice(2).toLowerCase(), v);
      else if (k === 'value') el.value = v;
      else if (k === 'checked' || k === 'disabled' || k === 'selected' || k === 'hidden') el[k] = !!v;
      else el.setAttribute(k, v === true ? '' : String(v));
    }
    for (const kid of kids.flat()) {
      if (kid === null || kid === undefined || kid === false) continue;
      el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
    }
    return el;
  }
  const mount = (el, ...kids) => { el.replaceChildren(...kids.flat().filter(Boolean)); return el; };

  const JOB_LABEL = { UPLOADED: '대기', ANALYZING: '분석 중', AWAITING_APPROVAL: '승인 대기', SAVING: '저장 중', NEEDS_ATTENTION: '확인 필요',
    ON_HOLD: '보류', COMPLETED: '완료', FAILED: '실패', CANCELLED: '취소됨' };
  const RESULT_LABEL = { GENERATED: '초안(검증 전)', EDITED: '편집됨(검증 필요)', REVIEW_REQUIRED: '검토 대기', APPROVED: '승인됨', SAVING: '저장 중',
    SAVED: '저장됨', REJECTED: '거절됨', DEFERRED: '보류', CONFLICT: '경로 충돌', SAVE_FAILED: '저장 실패', NEEDS_REANALYSIS: '재분석 필요',
    NEEDS_RECOVERY: '복구 필요' };
  const TONE = { COMPLETED: 'ok', SAVED: 'ok', AWAITING_APPROVAL: 'accent', REVIEW_REQUIRED: 'accent', FAILED: 'danger', SAVE_FAILED: 'danger',
    CONFLICT: 'danger', NEEDS_ATTENTION: 'warn', NEEDS_RECOVERY: 'warn', NEEDS_REANALYSIS: 'warn', DEFERRED: 'warn', ON_HOLD: 'warn', EDITED: 'warn' };
  const badge = (status, map) => h('span', { class: 'badge ' + (TONE[status] || '') , text: (map || { ...JOB_LABEL, ...RESULT_LABEL })[status] || status });

  // ---------------------------------------------------------------- API
  class ApiError extends Error { constructor(msg, code, status) { super(msg); this.code = code; this.status = status; } }
  async function api(path, { method = 'GET', body, headers = {}, form } = {}) {
    const opts = { method, headers: { 'X-Session-Token': TOKEN, ...headers }, credentials: 'same-origin' };
    if (form) opts.body = form;
    else if (body !== undefined) { opts.body = JSON.stringify(body); opts.headers['Content-Type'] = 'application/json'; }
    let res;
    try { res = await fetch(path, opts); } catch (e) { throw new ApiError('서버에 연결하지 못했습니다. 프로그램이 실행 중인지 확인하세요.', 'NETWORK', 0); }
    let data = {};
    try { data = await res.json(); } catch (e) { /* 본문 없음 */ }
    if (!res.ok) {
      const d = data.detail || {};
      if (res.status === 401) { const b = $('#sessionBanner'); b.hidden = false; b.textContent = '세션이 유효하지 않습니다. 프로그램을 다시 시작했다면 이 페이지를 새로고침하세요.'; }
      throw new ApiError(d.message || `요청 실패 (${res.status})`, d.code || 'ERROR', res.status);
    }
    return data;
  }
  const uuid = () => (crypto.randomUUID ? crypto.randomUUID() : 'k-' + Date.now() + '-' + Math.random().toString(16).slice(2));

  let toastTimer;
  function say(text, err = false) {
    const t = $('#toast'); t.textContent = text; t.className = 'toast show' + (err ? ' err' : '');
    clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.className = 'toast'; }, err ? 6000 : 3200);
  }
  const fail = (e) => say(e.message || String(e), true);
  const short = (s) => (s || '').slice(0, 12);

  // ---------------------------------------------------------------- 상태
  const S = { view: 'home', vault: null, overview: null, selectedResultId: null, approveKeys: {}, retryKeys: {}, review: null, input: { text: '', hint: '', folder: '', provider: 'heuristic', preview: null, sourceId: null } };

  const VIEWS = [
    ['home', '개요'], ['vault', 'Vault'], ['input', '새 입력'], ['jobs', '작업 · 검토'], ['recovery', '복구'], ['history', '이력'], ['settings', '설정'],
  ];

  function renderNav() {
    const pending = (S.overview && S.overview.pending_recovery) || 0;
    const waiting = S.overview ? ((S.overview.job_counts.AWAITING_APPROVAL || 0) + (S.overview.job_counts.NEEDS_ATTENTION || 0)) : 0;
    mount($('#nav'), VIEWS.map(([id, label]) => {
      const count = id === 'recovery' ? pending : id === 'jobs' ? waiting : 0;
      return h('button', { type: 'button', 'aria-current': S.view === id ? 'page' : null, onclick: () => go(id) }, h('span', { text: label }), count ? h('span', { class: 'count', text: String(count) }) : null);
    }));
  }

  async function refreshOverview() {
    try {
      S.overview = await api('/api/system/overview');
      S.vault = S.overview.vault;
      const b = $('#recoveryBanner');
      const n = S.overview.pending_recovery;
      b.hidden = n === 0;
      if (n) mount(b, h('span', { text: `미완료 저장 작업이 ${n}건 있습니다. ` }), h('button', { class: 'btn', type: 'button', onclick: () => go('recovery'), text: '복구 화면으로' }));
      const v = S.vault;
      $('#healthLine').textContent = v ? `${v.name} · ${v.status === 'CONNECTED' ? '연결됨' : '연결 해제'}` : 'Vault 미연결';
    } catch (e) { $('#healthLine').textContent = '서버 연결 오류'; }
    renderNav();
  }

  function go(view) { S.view = view; renderNav(); render(); }
  function render() {
    // 화면마다 새 루트를 만든다. 늦게 끝난 이전 화면의 비동기 렌더링은 이미 떼어진 루트에만 그려지므로 현재 화면을 덮어쓰지 못한다.
    const root = h('div', { id: 'viewRoot' });
    mount($('#view'), root);
    const fn = { home: viewHome, vault: viewVault, input: viewInput, jobs: viewJobs, recovery: viewRecovery, history: viewHistory, settings: viewSettings }[S.view];
    mount(root, h('div', { class: 'empty', text: '불러오는 중…' }));
    Promise.resolve(fn(root)).catch(fail);
  }
  const needVault = () => (S.vault && S.vault.status === 'CONNECTED')
    ? null : h('div', { class: 'card' }, h('p', { text: '먼저 Vault 를 연결하세요.' }), h('button', { class: 'btn primary', type: 'button', onclick: () => go('vault'), text: 'Vault 연결로 이동' }));

  // ---------------------------------------------------------------- 개요
  const metric = (label, value) => h('div', { class: 'card' }, h('div', { class: 'small muted', text: label }), h('div', { class: 'metric', text: value }));
  async function viewHome(root) {
    await refreshOverview();
    const o = S.overview;
    const jc = o.job_counts;
    mount(root,
      h('h1', { text: '개요' }), h('p', { class: 'lead', text: '입력한 텍스트를 구조화한 초안으로 만들고, 승인한 것만 Vault 에 새 노트로 저장합니다.' }),
      h('div', { class: 'grid two' },
        h('div', { class: 'card' }, h('h2', { text: 'Vault' }),
          o.vault ? h('dl', { class: 'kv' }, h('dt', { text: '이름' }), h('dd', { text: o.vault.name }), h('dt', { text: '경로' }), h('dd', { class: 'mono', text: o.vault.root_path }),
            h('dt', { text: '상태' }), h('dd', { text: o.vault.status === 'CONNECTED' ? '연결됨' : '연결 해제' }), h('dt', { text: '마지막 스캔' }), h('dd', { text: o.vault.last_scanned_at || '-' }))
            : h('p', { class: 'muted', text: '연결된 Vault 가 없습니다.' }),
          h('div', { class: 'row' }, h('button', { class: 'btn', type: 'button', onclick: () => go('vault'), text: 'Vault 관리' }))),
        h('div', { class: 'card' }, h('h2', { text: '보호 설정' }),
          h('p', { class: 'small', text: '아래 폴더는 스캔·검색·저장·외부 전송에서 완전히 제외됩니다 (이름이 바뀌어도 폴더 구조로 감지).' }),
          h('p', {}, o.protected_top_dirs.map((d) => h('span', { class: 'badge accent', text: d }))),
          h('p', { class: 'small muted', text: `외부 LLM: ${o.llm.available ? '사용 가능 (전송 전 동의 필요)' : '꺼짐'}` }))),
      h('div', { class: 'grid three', id: 'metrics' },
        metric('오늘 입력', `${o.today_inputs}건`), metric('승인 대기 작업', `${(jc.AWAITING_APPROVAL || 0)}건`),
        metric('이번 달 AI 사용', o.llm.available ? `${o.llm.usage.month_used_tokens.toLocaleString()} / ${o.llm.usage.monthly_limit.toLocaleString()} 토큰` : '꺼짐')),
      h('div', { class: 'card' }, h('h2', { text: '최근 생성된 노트' }),
        o.recent_saved.length ? h('ul', { class: 'list', id: 'recentSaved' }, o.recent_saved.map((r) => h('li', {}, h('span', { class: 'mono', text: r.target_path }), h('span', { class: 'small muted', text: '  ' + r.updated_at.slice(0, 16).replace('T', ' ') })))) : h('p', { class: 'muted', text: '아직 생성한 노트가 없습니다.' })),
      h('div', { class: 'card' }, h('h2', { text: '작업 현황' }),
        Object.keys(jc).length ? h('p', {}, Object.entries(jc).map(([k, v]) => h('span', {}, badge(k), ` ${v}  `))) : h('p', { class: 'muted', text: '아직 작업이 없습니다.' }),
        h('div', { class: 'row' }, h('button', { class: 'btn primary', type: 'button', onclick: () => go('input'), text: '새 입력' }), h('button', { class: 'btn', type: 'button', onclick: () => go('jobs'), text: '작업 · 검토 보기' }))));
  }

  // ---------------------------------------------------------------- Vault
  async function viewVault(root) {
    await refreshOverview();
    const nameIn = h('input', { type: 'text', id: 'vaultName', placeholder: 'Obsidian 에서 쓰는 Vault 이름', value: S.vault ? S.vault.name : '' });
    const pathIn = h('input', { type: 'text', id: 'vaultPath', placeholder: '예: D:\\Notes\\MyVault', value: S.vault ? S.vault.root_path : '' });
    const msg = h('div', { class: 'msg', id: 'vaultMsg' });
    const summary = h('div', { id: 'scanSummary' });
    const body = h('div', { id: 'vaultBody' });
    const showScan = (r) => mount(summary, h('div', { class: 'card' }, h('h3', { text: '스캔 결과 (읽기 전용)' }), h('dl', { class: 'kv', id: 'scanKv' },
      h('dt', { text: '폴더' }), h('dd', { text: String(r.folder_count) }), h('dt', { text: '문서' }), h('dd', { text: String(r.document_count) }),
      h('dt', { text: '누락' }), h('dd', { text: String(r.missing_count) }), h('dt', { text: 'ID 중복' }), h('dd', { text: `${r.id_conflict_count} (노트 복제로 생긴 중복 id — 오류 아님)` }),
      h('dt', { text: '보호 폴더 제외' }), h('dd', { text: r.protected_skipped.length ? r.protected_skipped.join(', ') : '없음' }),
      h('dt', { text: '읽기 실패' }), h('dd', { text: String(r.unreadable_count) }), h('dt', { text: '링크 건너뜀' }), h('dd', { text: String(r.symlink_skipped) }))));
    const connect = async () => {
      try {
        const r = await api('/api/vaults/connect', { method: 'POST', body: { name: nameIn.value.trim(), root_path: pathIn.value.trim() } });
        msg.className = 'msg ok'; msg.textContent = r.is_obsidian_vault ? '연결했습니다.' : '연결했습니다. (.obsidian 폴더가 없어 Obsidian Vault 가 아닐 수 있습니다)';
        showScan(r); await refreshOverview(); renderVaultBody();
      } catch (e) { msg.className = 'msg err'; msg.textContent = e.message; }
    };
    const rescan = async () => { try { showScan(await api(`/api/vaults/${S.vault.vault_id}/scan`, { method: 'POST' })); say('다시 스캔했습니다.'); renderVaultBody(); } catch (e) { fail(e); } };
    async function renderVaultBody() {
      if (!S.vault || S.vault.status !== 'CONNECTED') return mount(body);
      const { folders } = await api('/api/folders?vault_id=' + encodeURIComponent(S.vault.vault_id));
      const q = h('input', { type: 'text', id: 'docQuery', placeholder: '제목 또는 경로 검색' });
      const results = h('div', { id: 'docResults' }); const preview = h('div', { id: 'docPreview' });
      const search = async () => {
        const { documents } = await api(`/api/documents?vault_id=${encodeURIComponent(S.vault.vault_id)}&q=${encodeURIComponent(q.value)}&limit=30`);
        mount(results, documents.length ? h('ul', { class: 'list' }, documents.map((d) => h('li', {}, h('button', { class: 'item', type: 'button', onclick: async () => {
          const doc = await api('/api/documents/' + d.document_id);
          mount(preview, h('p', { class: 'small mono', text: d.path }), h('pre', { class: 'preview', text: doc.content === null ? '(읽을 수 없습니다)' : doc.content + (doc.truncated ? '\n…(잘림)' : '') }));
        } }, h('div', { class: 'item-top' }, h('span', { text: d.title }), d.id_conflict ? h('span', { class: 'badge warn', text: 'ID 중복' }) : null), h('div', { class: 'small muted mono', text: d.path }))))) : h('div', { class: 'empty', text: '결과 없음' }));
      };
      mount(body,
        h('div', { class: 'card' }, h('h2', { text: `폴더 (${folders.length})` }),
          h('p', { class: 'small muted', text: "'AI 전송 제외'를 켜면 그 폴더와 모든 하위 폴더의 이름·문서 제목이 외부 LLM 으로 전송되지 않습니다." }),
          folders.length ? h('table', {}, h('thead', {}, h('tr', {}, ['경로', '문서', 'AI 전송 제외'].map((t) => h('th', { text: t })))), h('tbody', {}, folders.map((f) => h('tr', {},
            h('td', { class: 'mono', text: f.path }), h('td', { text: String(f.doc_count) }),
            h('td', {}, h('label', { class: 'checkline' }, h('input', { type: 'checkbox', checked: !!f.ai_excluded, onchange: async (ev) => {
              try { await api(`/api/folders/${f.folder_id}/ai-exclusion`, { method: 'POST', body: { excluded: ev.target.checked } }); say('설정을 저장했습니다.'); renderVaultBody(); } catch (e) { fail(e); ev.target.checked = !ev.target.checked; }
            } }), f.ai_excluded_effective && !f.ai_excluded ? h('span', { class: 'badge', text: '상위 폴더에서 상속' }) : null)))))) : h('div', { class: 'empty', text: '하위 폴더가 없습니다 (루트에 저장됩니다).' })),
        h('div', { class: 'card' }, h('h2', { text: '문서 검색 · 미리보기' }), h('div', { class: 'row' }, q, h('button', { class: 'btn', type: 'button', onclick: search, text: '검색' })), results, preview));
    }
    mount(root, h('h1', { text: 'Vault' }), h('p', { class: 'lead', text: 'Vault 는 읽기만 합니다. 이 프로그램의 폴더와 데이터는 반드시 Vault 밖에 있어야 합니다.' }),
      h('div', { class: 'card' }, h('label', { for: 'vaultName', text: 'Vault 이름' }), nameIn, h('label', { for: 'vaultPath', text: 'Vault 폴더 경로' }), pathIn,
        h('div', { class: 'row' }, h('button', { class: 'btn primary', id: 'connectBtn', type: 'button', onclick: connect, text: '연결 및 스캔' }),
          S.vault && S.vault.status === 'CONNECTED' ? h('button', { class: 'btn', type: 'button', onclick: rescan, text: '다시 스캔' }) : null,
          S.vault && S.vault.status === 'CONNECTED' ? h('button', { class: 'btn danger', id: 'disconnectBtn', type: 'button', text: '연결 해제', onclick: async () => {
            if (!confirm('연결을 해제하면 새 입력과 저장이 막힙니다. 계속할까요?')) return;
            try { await api('/api/vaults/disconnect', { method: 'POST' }); say('연결을 해제했습니다.'); go('vault'); } catch (e) { fail(e); } } }) : null), msg), summary, body);
    renderVaultBody();
  }

  // ---------------------------------------------------------------- 새 입력
  async function viewInput(root) {
    await refreshOverview();
    const blocked = needVault(); if (blocked) return mount(root, h('h1', { text: '새 입력' }), blocked);
    const { folders } = await api('/api/folders?vault_id=' + encodeURIComponent(S.vault.vault_id));
    const llm = S.overview.llm;
    const text = h('textarea', { id: 'rawText', placeholder: '정리할 원본 텍스트를 붙여넣으세요…', value: S.input.text, oninput: (e) => { S.input.text = e.target.value; S.input.preview = null; mount(previewBox); } });
    const hint = h('input', { type: 'text', id: 'titleHint', placeholder: '비워 두면 원문에서 정합니다', value: S.input.hint, oninput: (e) => { S.input.hint = e.target.value; S.input.preview = null; mount(previewBox); } });
    const folder = h('select', { id: 'folderSelect', onchange: (e) => { S.input.folder = e.target.value; S.input.preview = null; mount(previewBox); } },
      h('option', { value: '', text: '자동 제안 (승인 전에 경로를 직접 확인합니다)' }), folders.map((f) => h('option', { value: f.folder_id, selected: S.input.folder === f.folder_id, text: f.path })));
    const file = h('input', { type: 'file', id: 'txtFile', accept: '.txt,text/plain' });
    const msg = h('div', { class: 'msg', id: 'inputMsg' }); const previewBox = h('div', { id: 'previewBox' });
    const providerBox = h('div', {},
      h('label', { class: 'checkline' }, h('input', { type: 'radio', name: 'prov', value: 'heuristic', checked: S.input.provider === 'heuristic', onchange: () => { S.input.provider = 'heuristic'; mount(previewBox); syncButtons(); } }), h('span', { text: '규칙 기반 (기본) — 외부로 아무것도 전송하지 않음. 원문 문장을 구조만 바꿔 배치하며 요약·추론을 하지 않습니다.' })),
      h('label', { class: 'checkline' }, h('input', { type: 'radio', name: 'prov', value: 'llm', disabled: !llm.available, checked: S.input.provider === 'llm', onchange: () => { S.input.provider = 'llm'; syncButtons(); } }), h('span', { text: '외부 LLM — 전송 내용을 미리 보고 동의한 경우에만 사용' + (llm.available ? '' : ' (사용 불가: ' + llm.reasons.join(' ') + ')') })));
    const startBtn = h('button', { class: 'btn primary', id: 'startBtn', type: 'button', text: '초안 만들기' });
    const previewBtn = h('button', { class: 'btn', id: 'previewBtn', type: 'button', text: '전송 내용 미리보기' });
    function syncButtons() { startBtn.hidden = S.input.provider === 'llm'; previewBtn.hidden = S.input.provider !== 'llm'; }

    async function registerSource() {
      const f = file.files && file.files[0];
      if (f) { const fd = new FormData(); fd.append('file', f); return api('/api/sources/upload-txt', { method: 'POST', form: fd }); }
      if (!text.value.trim()) throw new ApiError('본문을 입력하거나 .txt 파일을 선택하세요.', 'EMPTY', 0);
      return api('/api/sources', { method: 'POST', body: { input_type: 'PASTE', raw_text: text.value } });
    }
    async function startJob(sourceId, extra) {
      const job = await api('/api/jobs', { method: 'POST', body: { source_id: sourceId, title_hint: hint.value.trim() || null, target_folder_id: folder.value || null, ...extra } });
      msg.className = 'msg'; msg.textContent = '작업을 만들었습니다. 분석 중…';
      await pollJob(job.job_id, msg);
    }
    startBtn.addEventListener('click', async () => {
      startBtn.disabled = true;
      try { const src = await registerSource(); if (src.is_duplicate) say('같은 원문을 이미 입력한 적이 있습니다. 새 작업으로 다시 정리합니다.'); await startJob(src.source_id, { provider: 'heuristic' }); }
      catch (e) { msg.className = 'msg err'; msg.textContent = e.message; } finally { startBtn.disabled = false; }
    });
    previewBtn.addEventListener('click', async () => {
      try {
        const src = await registerSource(); S.input.sourceId = src.source_id;
        const pv = await api('/api/jobs/preview', { method: 'POST', body: { source_id: src.source_id, title_hint: hint.value.trim() || null, target_folder_id: folder.value || null } });
        S.input.preview = pv; renderPreview();
      } catch (e) { msg.className = 'msg err'; msg.textContent = e.message; }
    });
    function renderPreview() {
      const pv = S.input.preview; if (!pv) return mount(previewBox);
      if (!pv.available) return mount(previewBox, h('div', { class: 'banner banner-warn', text: '외부 LLM 을 사용할 수 없습니다: ' + pv.reasons.join(' ') }));
      const agree = h('input', { type: 'checkbox', id: 'consent' });
      const go2 = h('button', { class: 'btn primary', id: 'consentStart', type: 'button', disabled: true, text: '동의하고 시작', onclick: async () => {
        try { await startJob(S.input.sourceId, { provider: 'llm', consent_payload_hash: pv.payload_hash }); } catch (e) { msg.className = 'msg err'; msg.textContent = e.message; S.input.preview = null; mount(previewBox); }
      } });
      agree.addEventListener('change', () => { go2.disabled = !agree.checked; });
      mount(previewBox, h('div', { class: 'card contract' }, h('h3', { text: '외부로 전송될 내용' }), h('p', { class: 'small', text: pv.notice }),
        h('dl', { class: 'kv' }, h('dt', { text: '모델' }), h('dd', { text: `분석 ${pv.models.analyze} → 초안 ${pv.models.draft}` }),
          h('dt', { text: '전송 크기' }), h('dd', { text: `${pv.payload_bytes.toLocaleString()} 바이트 (분석 단계 기준)` }),
          h('dt', { text: '토큰 추정' }), h('dd', { text: `입력 ${pv.estimate.input_low.toLocaleString()}~${pv.estimate.input_high.toLocaleString()}, 출력 최대 ${pv.estimate.output_max.toLocaleString()} (추정치)` }),
          h('dt', { text: '이번 달 사용' }), h('dd', { text: `${pv.usage.month_used_tokens.toLocaleString()} / ${pv.usage.monthly_limit.toLocaleString()} 토큰` }),
          h('dt', { text: '폴더 목록' }), h('dd', { class: 'mono', text: pv.folders_sent.join(', ') || '(없음)' }),
          h('dt', { text: '유사 문서' }), h('dd', { class: 'mono', text: pv.docs_sent.map((d) => d.path).join(', ') || '(없음)' })),
        h('details', {}, h('summary', { text: '전송 payload 원문 보기' }), h('pre', { class: 'preview', text: pv.user_payload })),
        h('label', { class: 'checkline', for: 'consent' }, agree, h('span', { text: '위 내용을 외부 LLM 제공자에게 전송하는 것에 동의합니다.' })), h('div', { class: 'row' }, go2)));
    }
    mount(root, h('h1', { text: '새 입력' }), h('p', { class: 'lead', text: '텍스트를 붙여넣거나 .txt 파일(UTF-8 또는 CP949)을 선택하세요. 초안은 승인하기 전까지 Vault 에 저장되지 않습니다.' }),
      h('div', { class: 'card' }, h('label', { for: 'rawText', text: '원본 텍스트' }), text, h('label', { for: 'txtFile', text: '또는 .txt 파일' }), file,
        h('div', { class: 'grid two' }, h('div', {}, h('label', { for: 'titleHint', text: '제목 힌트 (선택)' }), hint), h('div', {}, h('label', { for: 'folderSelect', text: '저장할 폴더' }), folder)),
        h('h3', { text: '정리 방식' }), providerBox, h('div', { class: 'row' }, startBtn, previewBtn), msg), previewBox);
    syncButtons();
  }

  async function pollJob(jobId, msgEl) {
    for (let i = 0; i < 300; i++) {
      const job = await api('/api/jobs/' + encodeURIComponent(jobId));
      if (msgEl) { msgEl.className = 'msg'; msgEl.textContent = `${JOB_LABEL[job.status] || job.status} · ${job.current_stage || '-'} · ${job.progress}%`; }
      if (job.status === 'FAILED' || job.status === 'CANCELLED') throw new ApiError(`작업이 ${JOB_LABEL[job.status]} 상태입니다: ${job.error_message || job.error_code || ''}`, job.error_code, 0);
      if (!['UPLOADED', 'ANALYZING'].includes(job.status)) {
        const { results } = await api(`/api/jobs/${encodeURIComponent(jobId)}/results`);
        S.selectedResultId = results[0] ? results[0].result_id : null; S.input.text = ''; S.input.preview = null;
        await refreshOverview(); go('jobs'); return;
      }
      await new Promise((r) => setTimeout(r, 400));
    }
    throw new ApiError('분석이 오래 걸립니다. 작업 · 검토 화면에서 상태를 확인하세요.', 'TIMEOUT', 0);
  }

  // ---------------------------------------------------------------- 작업 · 검토
  async function viewJobs(root) {
    await refreshOverview();
    const { jobs } = await api('/api/jobs?limit=100');
    const list = h('div', { class: 'card' }, h('h2', { text: '작업' }), jobs.length ? h('ul', { class: 'list', id: 'jobList' }, jobs.map((j) => h('li', {}, h('button', { class: 'item', type: 'button', 'data-job': j.job_id,
      'aria-current': (j.result_id && j.result_id === S.selectedResultId) ? 'true' : null, onclick: () => selectJob(j) },
      h('div', { class: 'item-top' }, h('strong', { text: j.filename || (j.input_type === 'PASTE' ? '붙여넣기' : 'TXT') }), badge(j.status)),
      h('div', { class: 'small muted', text: `${j.created_at.slice(0, 16).replace('T', ' ')} · ${j.char_count}자 · ${j.provider === 'llm' ? '외부 LLM' : '규칙 기반'}` }),
      j.error_message ? h('div', { class: 'small', text: j.error_message }) : null)))) : h('div', { class: 'empty', text: '작업이 없습니다.' }));
    const pane = h('div', { id: 'reviewPane' });
    mount(root, h('h1', { text: '작업 · 검토' }), h('p', { class: 'lead', text: '초안을 확인하고, 필요하면 고친 뒤 승인하세요. 승인한 것만 새 노트로 저장됩니다.' }), h('div', { class: 'split' }, list, pane));
    async function selectJob(j) {
      if (['FAILED', 'CANCELLED', 'UPLOADED', 'ANALYZING'].includes(j.status)) {
        S.selectedResultId = null;
        return mount(pane, h('div', { class: 'card' }, h('h2', { text: JOB_LABEL[j.status] }), j.error_message ? h('p', { class: 'msg err', text: j.error_message }) : null,
          h('div', { class: 'row' }, j.status === 'FAILED' ? h('button', { class: 'btn primary', type: 'button', text: '다시 시도', onclick: async () => { try { await api(`/api/jobs/${j.job_id}/retry`, { method: 'POST' }); await pollJob(j.job_id); } catch (e) { fail(e); } } }) : null,
            ['UPLOADED', 'ANALYZING'].includes(j.status) ? h('button', { class: 'btn danger', type: 'button', text: '취소', onclick: async () => { try { await api(`/api/jobs/${j.job_id}/cancel`, { method: 'POST' }); go('jobs'); } catch (e) { fail(e); } } }) : null)));
      }
      const { results } = await api(`/api/jobs/${j.job_id}/results`);
      S.selectedResultId = results[0] ? results[0].result_id : null;
      document.querySelectorAll('#jobList button.item').forEach((b) => b.setAttribute('aria-current', b.dataset.job === j.job_id ? 'true' : 'false'));
      renderReview(pane);
    }
    if (S.selectedResultId) renderReview(pane); else mount(pane, h('div', { class: 'card empty', text: '왼쪽에서 작업을 선택하세요.' }));
  }

  async function renderReview(pane) {
    const r = await api('/api/results/' + encodeURIComponent(S.selectedResultId));
    const cur = r.current_revision;
    const editable = ['GENERATED', 'EDITED', 'REVIEW_REQUIRED', 'CONFLICT', 'SAVE_FAILED'].includes(r.status);
    const pathIn = h('input', { type: 'text', id: 'targetPath', value: cur.proposed_path, disabled: !editable, 'aria-label': '저장 경로' });
    const editor = h('textarea', { class: 'editor', id: 'editor', disabled: !editable, 'aria-label': '노트 본문' }); editor.value = cur.markdown_content;
    const msg = h('div', { class: 'msg', id: 'reviewMsg', 'aria-live': 'polite' });
    const saveRev = h('button', { class: 'btn', id: 'saveRevBtn', type: 'button', disabled: true, text: '새 리비전 저장 (검증)' });
    const approve = h('button', { class: 'btn primary', id: 'approveBtn', type: 'button', text: '승인 — 새 노트로 저장' });
    let dirty = false;
    const sync = () => {
      saveRev.disabled = !editable || !dirty;
      approve.disabled = !(r.status === 'REVIEW_REQUIRED') || dirty;
      approve.title = dirty ? '수정한 내용을 먼저 새 리비전으로 저장하세요.' : '';
    };
    const markDirty = () => { dirty = editor.value !== cur.markdown_content || pathIn.value.trim() !== cur.proposed_path; if (dirty) { msg.className = 'msg'; msg.textContent = '편집 내용이 있습니다. 새 리비전으로 저장해 검증을 통과해야 승인할 수 있습니다.'; } sync(); };
    editor.addEventListener('input', markDirty); pathIn.addEventListener('input', markDirty);
    const act = async (fn) => { try { await fn(); } catch (e) { msg.className = 'msg err'; msg.textContent = e.message; fail(e); await refreshOverview(); } };
    const reload = async (text) => { await refreshOverview(); if (text) say(text); const pane2 = $('#reviewPane'); if (pane2) renderReview(pane2); };

    saveRev.addEventListener('click', () => act(async () => {
      await api(`/api/results/${r.result_id}/revisions`, { method: 'POST', body: { base_revision_id: cur.revision_id, proposed_path: pathIn.value.trim(), markdown_content: editor.value } });
      await reload('새 리비전을 저장했습니다.');
    }));
    approve.addEventListener('click', () => act(async () => {
      const keyId = cur.revision_id; S.approveKeys[keyId] = S.approveKeys[keyId] || uuid();
      const out = await api(`/api/results/${r.result_id}/approve`, { method: 'POST', headers: { 'Idempotency-Key': S.approveKeys[keyId] },
        body: { revision_id: cur.revision_id, approved_path: cur.proposed_path, revision_hash: cur.content_hash } });
      await reload(out.result_status === 'SAVED' ? `저장했습니다: ${out.target_path}` : `저장 상태: ${out.result_status} ${out.error_message || ''}`);
    }));
    const decide = (path, label, danger, text) => h('button', { class: 'btn' + (danger ? ' danger' : ''), type: 'button', text: label, onclick: () => act(async () => { await api(`/api/results/${r.result_id}/${path}`, { method: 'POST', body: {} }); await reload(text); }) });

    const problems = (r.validation_errors || []).length ? h('ul', { class: 'problems', id: 'problems' }, r.validation_errors.map((e) => h('li', { text: e }))) : null;
    const warns = (r.warnings || []).length ? h('ul', { class: 'warnings' }, r.warnings.map((w) => h('li', { text: w }))) : null;
    const basis = r.basis || {};
    const actions = [];
    if (r.status === 'REVIEW_REQUIRED') actions.push(approve, decide('reject', '거절', true, '거절했습니다.'), decide('defer', '보류', false, '보류했습니다.'));
    if (editable) actions.unshift(saveRev);
    if (r.status === 'DEFERRED') actions.push(decide('resume', '보류 해제', false, '보류를 해제했습니다.'), decide('reject', '거절', true, '거절했습니다.'));
    if (r.status === 'SAVE_FAILED') actions.push(h('button', { class: 'btn primary', type: 'button', text: '같은 내용으로 다시 저장', onclick: () => act(async () => {
      S.retryKeys[cur.revision_id] = S.retryKeys[cur.revision_id] || uuid();
      const out = await api(`/api/results/${r.result_id}/retry-save`, { method: 'POST', headers: { 'Idempotency-Key': S.retryKeys[cur.revision_id] } });
      await reload(`저장 상태: ${out.result_status}`);
    }) }));
    if (['GENERATED', 'EDITED', 'CONFLICT', 'REVIEW_REQUIRED', 'NEEDS_REANALYSIS'].includes(r.status)) actions.push(h('button', { class: 'btn', type: 'button', text: '규칙 기반으로 재분석', onclick: () => act(async () => {
      await api(`/api/results/${r.result_id}/reanalyze`, { method: 'POST', body: { provider: 'heuristic', title_hint: null, target_folder_id: null } }); await new Promise((x) => setTimeout(x, 600)); await reload('재분석했습니다.'); }) }));
    if (['EDITED', 'GENERATED', 'CONFLICT', 'SAVE_FAILED', 'NEEDS_REANALYSIS'].includes(r.status)) actions.push(decide('reject', '거절', true, '거절했습니다.'));

    const checksBox = h('div', { id: 'precheck' });
    const runPrecheck = async () => {
      const pc = await api(`/api/results/${r.result_id}/precheck`);
      mount(checksBox, h('h3', { text: '안전 검사' }), h('ul', { class: 'list' }, pc.checks.map((c) => h('li', {}, h('span', { class: 'badge ' + (c.ok ? 'ok' : 'danger'), text: c.ok ? '통과' : '실패' }), ' ', c.label, c.detail ? h('div', { class: 'small muted mono', text: c.detail }) : null))),
        h('p', { class: 'small muted', text: `검사 시각 ${pc.checked_at.slice(11, 19)} UTC · 승인할 때 서버가 다시 검사합니다.` }),
        h('button', { class: 'btn', type: 'button', text: '다시 검사', onclick: () => runPrecheck().catch(fail) }));
    };
    const revRows = r.revisions.map((v) => h('tr', {}, h('td', { text: `v${v.revision_no}` }), h('td', { text: v.author_type === 'AI' ? 'AI/규칙' : '사용자' }), h('td', { class: 'mono', text: v.proposed_path }), h('td', { class: 'mono', text: short(v.content_hash) }),
      h('td', {}, v.revision_id === cur.revision_id ? h('span', { class: 'badge accent', text: '현재' }) : (editable ? h('button', { class: 'btn', type: 'button', text: '불러오기', onclick: () => act(async () => {
        const old = await api(`/api/results/${r.result_id}/revisions/${v.revision_id}`);
        editor.value = old.markdown_content; pathIn.value = old.proposed_path; markDirty();
        msg.className = 'msg'; msg.textContent = `v${old.revision_no} 내용을 불러왔습니다. 저장하면 새 리비전이 만들어지고 과거 리비전은 그대로 남습니다.`;
      }) }) : null))));
    const created = r.status === 'SAVED' && r.operation;
    const vname = S.vault ? S.vault.name : '';
    const contract = h('div', { class: 'contract', id: 'contract' }, h('h3', { text: '저장 전 확인' }), h('dl', {},
      h('dt', { text: '새로 만들 파일' }), h('dd', { class: 'mono', text: cur.proposed_path }),
      h('dt', { text: '내용 해시' }), h('dd', { class: 'mono', text: short(cur.content_hash) + '…' }),
      h('dt', { text: '리비전' }), h('dd', { text: `v${cur.revision_no} · ${cur.author_type === 'AI' ? (cur.engine.startsWith('llm') ? 'AI(외부 LLM)' : '규칙 기반') : '사용자 편집'}` }),
      h('dt', { text: '보장' }), h('dd', { text: '이미 있는 파일은 덮어쓰지 않습니다 · 새 폴더를 만들지 않습니다 · Digital Self 폴더에는 저장하지 않습니다' })), checksBox,
      h('details', {}, h('summary', { text: `리비전 이력 (${r.revisions.length})` }), h('table', { id: 'revTable' }, h('thead', {}, h('tr', {}, ['번호', '작성', '경로', '해시', ''].map((t) => h('th', { text: t })))), h('tbody', {}, revRows))));

    mount(pane, h('div', { class: 'card' },
      h('div', { class: 'item-top' }, h('h2', { text: '검토' }), h('span', {}, badge(r.status), ' ', h('span', { class: 'badge', text: r.validation_status || '-' }))),
      problems, warns,
      basis.folder_basis && basis.folder_basis.length ? h('p', { class: 'small muted', text: '폴더 근거: ' + basis.folder_basis.join(' ') }) : null,
      (basis.similar || []).length ? h('p', { class: 'small muted', text: '유사한 기존 문서: ' + basis.similar.map((s) => s.path).join(', ') }) : null,
      h('label', { for: 'targetPath', text: '저장 경로 (Vault 기준, 기존 폴더만)' }), pathIn,
      h('label', { for: 'editor', text: '노트 본문 (Markdown)' }), editor,
      h('div', { class: 'row' }, actions), msg,
      created ? h('p', {}, h('a', { href: `obsidian://open?vault=${encodeURIComponent(vname)}&file=${encodeURIComponent(r.target_path.replace(/\.md$/, ''))}`, text: 'Obsidian 에서 열기' }), h('span', { class: 'small muted', text: ' (Vault 이름이 Obsidian 의 이름과 같아야 합니다)' })) : null,
      r.status === 'NEEDS_RECOVERY' ? h('div', { class: 'banner banner-warn' }, '복구가 필요합니다. ', h('button', { class: 'btn', type: 'button', onclick: () => go('recovery'), text: '복구 화면으로' })) : null),
      contract);
    sync();
    if (['REVIEW_REQUIRED', 'EDITED', 'CONFLICT', 'SAVE_FAILED'].includes(r.status)) runPrecheck().catch(fail);
  }

  // ---------------------------------------------------------------- 복구
  async function viewRecovery(root) {
    await refreshOverview();
    const { pending } = await api('/api/system/recovery');
    mount(root, h('h1', { text: '복구' }), h('p', { class: 'lead', text: '저장 도중 멈춘 작업입니다. 대상 경로의 기존 파일은 어떤 경우에도 덮어쓰거나 지우지 않습니다. 복구는 이 화면에서 눌렀을 때만 실행됩니다.' }),
      pending.length ? pending.map((p) => h('div', { class: 'card', 'data-op': p.operation_id },
        h('div', { class: 'item-top' }, h('strong', { class: 'mono', text: p.target_path }), h('span', { class: 'badge warn', text: p.journal_status })),
        h('p', { class: 'small', text: p.note }), h('dl', { class: 'kv' }, h('dt', { text: '대상 파일' }), h('dd', { text: p.target_exists ? `있음 (${p.actual_hash || '-'})` : '없음' }), h('dt', { text: '임시 파일' }), h('dd', { text: p.temp_exists ? '있음' : '없음' }), h('dt', { text: '권장' }), h('dd', { text: p.recommended_action })),
        h('div', { class: 'row' },
          h('button', { class: 'btn primary', type: 'button', text: '안전 복구 실행', onclick: async () => { try { const o = await api('/api/system/recovery/' + p.operation_id, { method: 'POST', body: { action: 'AUTO_SAFE' } }); say(`결과: ${o.result_status}`); go('recovery'); } catch (e) { fail(e); } } }),
          h('button', { class: 'btn danger', type: 'button', text: '임시파일 정리 및 거절 격리', onclick: async () => { if (!confirm('임시 파일만 정리하고 이 저장을 거절합니다. 대상 경로의 파일은 건드리지 않습니다. 계속할까요?')) return; try { await api('/api/system/recovery/' + p.operation_id, { method: 'POST', body: { action: 'REJECT_ISOLATE' } }); say('격리했습니다.'); go('recovery'); } catch (e) { fail(e); } } })))
      ) : h('div', { class: 'card empty', text: '미완료 저장 작업이 없습니다.' }));
  }

  // ---------------------------------------------------------------- 이력
  async function viewHistory(root) {
    const { approvals, operations } = await api('/api/history?limit=100');
    const when = (s) => (s || '').slice(0, 19).replace('T', ' ');
    mount(root, h('h1', { text: '이력' }), h('p', { class: 'lead', text: '승인·거절·보류 기록과 저장 작업 기록입니다. 이 기록은 수정하거나 삭제할 수 없습니다.' }),
      h('div', { class: 'card' }, h('h2', { text: '결정 기록' }), approvals.length ? h('table', { id: 'approvalTable' }, h('thead', {}, h('tr', {}, ['시각', '결정', '경로', '메모'].map((t) => h('th', { text: t })))), h('tbody', {}, approvals.map((a) => h('tr', {}, h('td', { text: when(a.created_at) }), h('td', {}, h('span', { class: 'badge ' + (a.action === 'APPROVE' ? 'ok' : a.action === 'REJECT' ? 'danger' : 'warn'), text: { APPROVE: '승인', REJECT: '거절', DEFER: '보류' }[a.action] })), h('td', { class: 'mono', text: a.approved_path || '-' }), h('td', { text: a.note || '' }))))) : h('div', { class: 'empty', text: '기록이 없습니다.' })),
      h('div', { class: 'card' }, h('h2', { text: '저장 작업' }), operations.length ? h('table', {}, h('thead', {}, h('tr', {}, ['시각', '상태', '경로', '오류'].map((t) => h('th', { text: t })))), h('tbody', {}, operations.map((o) => h('tr', {}, h('td', { text: when(o.created_at) }), h('td', {}, h('span', { class: 'badge ' + (o.status === 'COMPLETED' ? 'ok' : (['SAVE_FAILED', 'NEEDS_RECOVERY', 'ABORTED'].includes(o.status) ? 'danger' : '')), text: o.status })), h('td', { class: 'mono', text: o.target_path }), h('td', { text: o.error_code || '' }))))) : h('div', { class: 'empty', text: '기록이 없습니다.' })));
  }

  // ---------------------------------------------------------------- 설정
  async function viewSettings(root) {
    await refreshOverview();
    const o = S.overview; const msg = h('div', { class: 'msg', id: 'backupMsg' });
    mount(root, h('h1', { text: '설정' }), h('p', { class: 'lead', text: '이 화면은 상태를 보여 줍니다. 보안에 관한 값은 환경변수로만 바꿀 수 있습니다.' }),
      h('div', { class: 'card' }, h('h2', { text: '보호 폴더' }), h('p', { class: 'small', text: '환경변수로 추가할 수는 있지만 기본 보호 폴더를 제거할 수는 없습니다.' }), h('p', {}, o.protected_top_dirs.map((d) => h('span', { class: 'badge accent', text: d })))),
      h('div', { class: 'card' }, h('h2', { text: '외부 LLM' }), o.llm.available
        ? h('dl', { class: 'kv' }, h('dt', { text: '분석 모델' }), h('dd', { text: o.llm.models.analyze }), h('dt', { text: '초안 모델' }), h('dd', { text: o.llm.models.draft }), h('dt', { text: '이번 달 사용' }), h('dd', { text: `${o.llm.usage.month_used_tokens.toLocaleString()} / ${o.llm.usage.monthly_limit.toLocaleString()} 토큰` }))
        : h('div', {}, h('p', { class: 'small', text: '꺼져 있습니다. 켜려면 아래 조건을 모두 설정하고 프로그램을 다시 시작하세요.' }), h('ul', { class: 'small' }, o.llm.reasons.map((x) => h('li', { text: x }))))),
      h('div', { class: 'card' }, h('h2', { text: '데이터베이스 백업' }), h('p', { class: 'small', text: '작업 이력 DB 를 안전하게 복사하고 무결성을 검사합니다. (Vault 의 노트는 백업 대상이 아닙니다)' }),
        h('div', { class: 'row' }, h('button', { class: 'btn', id: 'backupBtn', type: 'button', text: '지금 백업', onclick: async () => { try { const r = await api('/api/system/backup', { method: 'POST' }); msg.className = 'msg ok'; msg.textContent = `백업 완료: ${r.backup_file} (무결성 ${r.integrity})`; } catch (e) { msg.className = 'msg err'; msg.textContent = e.message; } } })), msg));
  }

  // ---------------------------------------------------------------- 시작
  window.__KO = { go, S };            // 자동 점검용
  refreshOverview().then(() => go(S.vault && S.vault.status === 'CONNECTED' ? 'home' : 'vault'));
})();
