/*
 * Demo UI.
 *
 * Two execution modes:
 *   - "시나리오 실행"   runs docs/engine.js in the browser (no server, no key)
 *   - "기록된 트레이스" replays the trace the Python engine produced for the
 *                      same scenario (embedded in data/scenarios.js)
 * Both are labelled in the run bar so a reader always knows which engine they
 * are looking at.
 */
(function () {
  'use strict';

  var DATA = window.SHIFTWRIGHT_DATA;
  var Engine = window.ShiftwrightEngine;
  if (!DATA || !Engine) {
    document.getElementById('panel').innerHTML = '<p class="empty-state">데이터를 불러오지 못했습니다. <code>python3 -m shiftwright export</code>를 먼저 실행하세요.</p>';
    return;
  }

  var AGENTS = [
    { key: 'orchestrator', name: 'Orchestrator', role: '라우팅·예산·이관' },
    { key: 'collector', name: 'Collector', role: '수집·정규화' },
    { key: 'detector', name: 'Detector', role: '불일치 15규칙' },
    { key: 'writer', name: 'Writer', role: '인수인계서 작성' },
    { key: 'verifier', name: 'Verifier', role: '재계산·근거 검증' }
  ];
  var CATEGORY_LABEL = {
    all: '전체', clean: '정상', missing: '누락', contradiction: '모순',
    urgent: '긴급', adversarial: '적대적', resilience: '장애'
  };
  var SEV_KO = { critical: '치명', high: '높음', medium: '보통', low: '낮음' };

  var state = {
    filter: 'all',
    current: null,
    result: null,
    mode: 'live',
    tab: 'handover',
    truth: false,
    running: false
  };

  var $ = function (id) { return document.getElementById(id); };
  var esc = function (value) {
    return String(value === null || value === undefined ? '' : value)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  };
  var krw = function (value) {
    if (value === null || value === undefined) return '확인 불가';
    return Math.abs(value).toLocaleString('ko-KR') + '원';
  };
  var sleep = function (ms) { return new Promise(function (resolve) { setTimeout(resolve, ms); }); };

  // ------------------------------------------------------------- header
  function renderHeader() {
    var ev = DATA.eval || {};
    var det = ev.detection || {};
    var ver = ev.verification || {};
    var items = [
      { value: (DATA.scenarios || []).length, label: '시나리오' },
      { value: det.precision !== undefined ? det.precision.toFixed(2) : '–', label: 'precision' },
      { value: det.recall !== undefined ? det.recall.toFixed(2) : '–', label: 'recall' },
      { value: det.clean_false_alarms !== undefined ? det.clean_false_alarms : '–', label: '오탐(정상 근무)' },
      { value: (ver.adversarial_caught !== undefined ? ver.adversarial_caught + '/' + ver.adversarial_total : '–'), label: '작성 오류 차단' }
    ];
    $('headline-stats').innerHTML = items.map(function (item) {
      return '<div class="stat"><b>' + esc(item.value) + '</b><span>' + esc(item.label) + '</span></div>';
    }).join('');
    $('build-stamp').textContent = 'dataset ' + (DATA.generated_at || '').replace('T', ' ');
  }

  // ------------------------------------------------------------ sidebar
  function renderFilters() {
    var counts = {};
    DATA.scenarios.forEach(function (s) { counts[s.category] = (counts[s.category] || 0) + 1; });
    var keys = ['all'].concat(Object.keys(counts));
    $('filters').innerHTML = keys.map(function (key) {
      var n = key === 'all' ? DATA.scenarios.length : counts[key];
      return '<button class="chip" type="button" data-filter="' + esc(key) + '" aria-pressed="' +
        (state.filter === key) + '">' + esc(CATEGORY_LABEL[key] || key) + ' ' + n + '</button>';
    }).join('');
    $('filters').querySelectorAll('button').forEach(function (button) {
      button.addEventListener('click', function () {
        state.filter = button.dataset.filter;
        renderFilters();
        renderList();
      });
    });
  }

  function expectedCount(scenario) {
    var list = (scenario.meta.expected && scenario.meta.expected.discrepancies) || [];
    return list.length;
  }

  function renderList() {
    var list = DATA.scenarios.filter(function (s) {
      return state.filter === 'all' || s.category === state.filter;
    });
    $('scenario-list').innerHTML = list.map(function (s) {
      var current = state.current && state.current.id === s.id;
      return '<li><button type="button" data-id="' + esc(s.id) + '" aria-current="' + current + '">' +
        '<span class="sid">' + esc(s.id) + '</span>' +
        '<span class="stitle" title="' + esc(s.title) + '">' + esc(s.title) + '</span>' +
        (state.truth ? '<span class="truth">' + expectedCount(s) + '건</span>' : '<span class="dot ' + esc(s.category) + '"></span>') +
        '</button></li>';
    }).join('');
    $('scenario-list').querySelectorAll('button').forEach(function (button) {
      button.addEventListener('click', function () { selectScenario(button.dataset.id); });
    });
    $('side-note').textContent = state.truth
      ? '숫자는 그 시나리오에 주입된 결함 건수입니다.'
      : '점 색상 = 시나리오 유형(정상·누락·모순·긴급·적대적·장애).';
  }

  // ----------------------------------------------------------- pipeline
  function renderPipeline() {
    $('pipeline').innerHTML = AGENTS.map(function (agent) {
      return '<div class="node" data-agent="' + agent.key + '" data-state="idle">' +
        '<div class="nname">' + esc(agent.name) + '</div>' +
        '<div class="nrole">' + esc(agent.role) + '</div>' +
        '<div class="nstat">대기</div></div>';
    }).join('');
  }

  function setNodeState(agentKey, status) {
    var node = document.querySelector('.node[data-agent="' + agentKey + '"]');
    if (!node) return;
    var map = { ok: 'done', pass: 'done', failed: 'failed', degrade: 'degraded', escalated: 'failed', refused: 'failed', run: 'run', idle: 'idle' };
    node.dataset.state = map[status] || status || 'idle';
    var label = { run: '실행 중', done: '완료', failed: '실패', degraded: '결손', idle: '대기' }[node.dataset.state] || node.dataset.state;
    node.querySelector('.nstat').textContent = label;
  }

  // ---------------------------------------------------------- selection
  function selectScenario(id) {
    var scenario = DATA.scenarios.filter(function (s) { return s.id === id; })[0];
    if (!scenario) return;
    state.current = scenario;
    state.result = null;
    state.tab = 'handover';
    $('sc-id').textContent = scenario.id + ' · ' + (CATEGORY_LABEL[scenario.category] || scenario.category).toUpperCase();
    $('sc-title').textContent = scenario.title;
    $('sc-desc').textContent = scenario.description || '';
    $('timeline').innerHTML = '';
    $('runbar-status').textContent = '대기 중';
    $('runbar-status').className = 'runbar-status';
    $('runbar-engine').textContent = '';
    $('runbar-metrics').textContent = '';
    $('c-findings').textContent = '0';
    $('c-claims').textContent = '0';
    renderPipeline();
    renderList();
    renderTabs();
    renderPanels();
  }

  // ------------------------------------------------------------ running
  function payloadFor(scenario) {
    return {
      meta: scenario.meta,
      log: scenario.log,
      tickets: scenario.tickets,
      alerts: scenario.alerts,
      inventory: scenario.inventory
    };
  }

  function delay() {
    return [0, 90, 230, 520][Number($('speed').value)] || 230;
  }

  async function run(mode) {
    if (!state.current || state.running) return;
    state.running = true;
    state.mode = mode;
    $('btn-run').disabled = true;
    $('btn-recorded').disabled = true;

    var scenario = state.current;
    var trace = mode === 'recorded' && scenario.trace ? scenario.trace : Engine.runScenario(payloadFor(scenario));
    state.result = trace;

    renderPipeline();
    $('timeline').innerHTML = '';
    $('runbar-engine').textContent = mode === 'recorded'
      ? 'Python 엔진 기록 · ' + trace.run_id
      : '브라우저 엔진 실행';
    $('runbar-status').textContent = '실행 중…';
    $('runbar-status').className = 'runbar-status';

    for (var i = 0; i < trace.steps.length; i++) {
      var step = trace.steps[i];
      setNodeState(step.agent, 'run');
      appendStep(step);
      await sleep(delay());
      if (step.status !== 'run') setNodeState(step.agent, step.status);
    }

    var statusText = { ok: '검증 통과', escalated: '사람에게 이관', refused: '입력 부족으로 거절' }[trace.status] || trace.status;
    $('runbar-status').textContent = statusText + (trace.reason ? ' — ' + trace.reason : '');
    $('runbar-status').className = 'runbar-status ' + trace.status;
    var metrics = trace.metrics || {};
    $('runbar-metrics').textContent = (metrics.tool_calls || 0) + ' 툴 호출 · ' +
      (trace.elapsed_ms || 0).toFixed(1) + 'ms · 재작성 ' + (metrics.writer_attempts || 1) + '회';

    var findings = (trace.result && trace.result.discrepancies) || [];
    var claims = (trace.result && trace.result.verification && trace.result.verification.claims) || [];
    $('c-findings').textContent = findings.length;
    $('c-claims').textContent = claims.length;

    renderPanels();
    $('btn-run').disabled = false;
    $('btn-recorded').disabled = false;
    state.running = false;
  }

  function appendStep(step) {
    var row = document.createElement('div');
    row.className = 'tstep';
    row.dataset.status = step.status;
    var tools = (step.tool_calls || []).map(function (call) {
      var cls = call.ok ? (call.attempts > 1 ? 'tool retry' : 'tool') : 'tool bad';
      return '<span class="' + cls + '" title="' + esc(call.preview || call.error || '') + '">' +
        esc(call.name) + (call.attempts > 1 ? ' ×' + call.attempts : '') + (call.ok ? '' : ' ✕') + '</span>';
    }).join('');
    row.innerHTML =
      '<span class="seq">' + step.seq + '</span>' +
      '<span class="agent">' + esc(step.agent) + '</span>' +
      '<span class="action">' + esc(step.action) + '</span>' +
      '<span class="detail" title="' + esc(step.detail) + '">' + esc(step.detail) + '</span>' +
      '<span class="meta">' + (step.ms || 0).toFixed(1) + 'ms</span>' +
      (tools ? '<span class="tools">' + tools + '</span>' : '');
    $('timeline').appendChild(row);
    $('timeline').scrollTop = $('timeline').scrollHeight;
  }

  // --------------------------------------------------------------- tabs
  function renderTabs() {
    $('tabs').querySelectorAll('button').forEach(function (button) {
      var active = button.dataset.tab === state.tab;
      button.classList.toggle('active', active);
      button.setAttribute('aria-selected', String(active));
    });
  }

  function renderPanels() {
    renderTabs();
    var panel = $('panel');
    var trace = state.result;
    if (!trace) {
      panel.innerHTML = '<p class="empty-state">아직 실행하지 않았습니다. 위의 <b>▶ 시나리오 실행</b>을 누르면 4개 에이전트가 순서대로 돌고, ' +
        '인수인계서·불일치·검증 결과가 이 탭에 채워집니다.</p>';
      return;
    }
    var result = trace.result || {};
    if (trace.status === 'refused') {
      panel.innerHTML = '<div class="doc"><h3>인수인계서를 만들 수 없습니다</h3>' +
        '<p class="doc-meta">거절 · ' + esc(trace.reason) + '</p>' +
        '<p>필수 아티팩트가 없으면 Shiftwright는 숫자를 추측하지 않고 <b>거절</b>합니다. ' +
        '빈 문서를 만들어 넘기는 것이 가장 위험한 실패이기 때문입니다.</p></div>';
      return;
    }
    if (state.tab === 'handover') panel.innerHTML = renderHandover(result);
    else if (state.tab === 'findings') panel.innerHTML = renderFindings(result);
    else if (state.tab === 'verification') panel.innerHTML = renderVerification(result);
    else if (state.tab === 'log') panel.innerHTML = renderLog(result);
    else panel.innerHTML = renderRaw(trace);
    wirePanel(panel);
  }

  // ------------------------------------------------------------ handover
  function renderHandover(result) {
    var doc = result.handover || {};
    var summary = doc.summary || {};
    var verification = result.verification || {};
    var meta = (state.current && state.current.meta) || {};
    var verified = doc.verified;
    var evidence = function (ids) {
      return (ids || []).map(function (id) { return '<span class="ev" data-ev="' + esc(id) + '">' + esc(id) + '</span>'; }).join('');
    };
    var tiles = [
      { label: '총매출', value: krw(summary.gross_sales) },
      { label: '현금 매출', value: krw(summary.cash_sales) },
      { label: '계산 잔액', value: krw(summary.expected_cash) },
      { label: '계수 잔액', value: krw(summary.counted_cash) },
      { label: '차액', value: krw(summary.delta), alert: summary.delta !== null && Math.abs(summary.delta) > 5000 },
      { label: '거래', value: (summary.transactions || 0) + '건' }
    ];
    var actions = (doc.priority_actions || []).map(function (action) {
      return '<tr><td><span class="prio ' + esc(action.priority) + '">' + esc(action.priority) + '</span></td>' +
        '<td><b>' + esc(action.title) + '</b><div class="muted">' + esc(action.why) + '</div>' +
        '<div class="muted">' + esc(action.runbook) + '</div></td>' +
        '<td>' + esc(action.owner) + '<div class="muted">' + esc(String(action.due).replace('T', ' ')) + '</div></td>' +
        '<td>' + evidence(action.evidence) + '</td></tr>';
    }).join('');
    var open = (doc.open_items || []).map(function (item) {
      return '<tr><td><code>' + esc(item.ticket) + '</code></td><td>' + esc(item.summary) + '</td>' +
        '<td>' + esc(item.priority) + ' · ' + esc(item.status) + '</td><td>' + evidence(item.evidence) + '</td></tr>';
    }).join('');
    var checklist = (doc.checklist && doc.checklist.items || []).map(function (item) {
      var required = item.required !== false;
      var mark = item.done ? '✓' : (required ? '✗' : '–');
      var label = item.item + (required ? '' : ' (해당 없음)');
      return '<li' + (required && !item.done ? ' class="unknown"' : '') + '>' + mark + ' ' + esc(label) + '</li>';
    }).join('');

    return '<div class="doc">' +
      '<h3>' + esc(doc.headline || '') + '</h3>' +
      '<div class="doc-meta">' +
        '<span>' + esc((meta.site && meta.site.name) || (doc.shift && doc.shift.site) || '') + '</span>' +
        '<span>' + esc(doc.shift && doc.shift.shift_id) + '</span>' +
        '<span>' + esc(doc.shift && doc.shift.window) + '</span>' +
        '<span>작성 ' + esc(doc.shift && doc.shift.operator) + ' → 인수 ' + esc(doc.shift && doc.shift.incoming) + '</span>' +
        '<span class="verified ' + (verified ? 'yes' : 'no') + '">' + (verified ? '검증됨' : '미검증 · 사람 확인 필요') + '</span>' +
        '<span>신뢰도 ' + esc(doc.confidence) + '</span>' +
      '</div>' +
      (verified ? '' : '<p class="unknown">⚠ 이 문서는 검증을 통과하지 못했습니다. ' + esc((doc.verification && doc.verification.claims || []).filter(function (c) { return c.status === 'fail'; }).length) + '건의 검증 실패가 남아 있습니다.</p>') +
      '<h4>교대 요약 · shift summary</h4>' +
      '<div class="tiles">' + tiles.map(function (tile) {
        return '<div class="tile ' + (tile.alert ? 'alert' : '') + '"><span>' + esc(tile.label) + '</span><b>' + esc(tile.value) + '</b></div>';
      }).join('') + '</div>' +
      '<h4>우선 조치 · priority actions</h4>' +
      (actions ? '<table><thead><tr><th>P</th><th>조치</th><th>담당 · 기한</th><th>근거</th></tr></thead><tbody>' + actions + '</tbody></table>'
        : '<p class="empty">조치가 필요한 항목이 없습니다.</p>') +
      '<h4>이월 항목 · open items</h4>' +
      (open ? '<table><thead><tr><th>티켓</th><th>내용</th><th>상태</th><th>근거</th></tr></thead><tbody>' + open + '</tbody></table>'
        : '<p class="empty">이월 항목 없음.</p>') +
      '<h4>마감 점검 · checklist</h4><ul>' + (checklist || '<li>기록 없음</li>') + '</ul>' +
      '<h4>확인 불가 · unknowns</h4>' +
      ((doc.unknowns || []).length ? '<ul class="unknown">' + doc.unknowns.map(function (u) { return '<li>' + esc(u) + '</li>'; }).join('') + '</ul>' : '<p class="empty">없음</p>') +
      '<h4>다음 근무 브리핑</h4><ul>' + (doc.next_shift_briefing || []).map(function (line) { return '<li>' + esc(line) + '</li>'; }).join('') + '</ul>' +
      '<p class="footnote">전송 상태: ' + esc((doc.delivery && doc.delivery.status) === 'blocked' ? '사람 승인 대기(외부 전송 차단)' : (doc.delivery && doc.delivery.status)) +
      ' · 검증 ' + esc((verification.claims || []).length) + '개 주장 · 근거율 ' + esc(Math.round((verification.grounding_rate || 0) * 100)) + '%</p>' +
      '</div>';
  }

  // ------------------------------------------------------------ findings
  function renderFindings(result) {
    var findings = result.discrepancies || [];
    var expected = ((state.current.meta.expected || {}).discrepancies) || [];
    var key = function (item) { return item.kind + '|' + item.target; };
    var expectedMap = {};
    expected.forEach(function (item) { expectedMap[key(item)] = item; });
    var foundMap = {};
    findings.forEach(function (item) { foundMap[key(item)] = item; });

    var rows = findings.map(function (item) {
      var match = expectedMap[key(item)];
      var cls = !state.truth ? '' : (match ? 'match' : 'extra');
      return '<tr class="' + cls + '"><td><span class="sev ' + esc(item.severity) + '">' + esc(SEV_KO[item.severity] || item.severity) + '</span></td>' +
        '<td><code class="k">' + esc(item.kind) + '</code></td>' +
        '<td class="mono">' + esc(item.target) + '</td>' +
        '<td>' + esc(item.detail) + '</td>' +
        '<td>' + (item.evidence || []).map(function (id) { return '<span class="ev" data-ev="' + esc(id) + '">' + esc(id) + '</span>'; }).join('') + '</td></tr>';
    }).join('');

    var missed = state.truth ? expected.filter(function (item) { return !foundMap[key(item)]; }) : [];
    var missedRows = missed.map(function (item) {
      return '<tr class="extra dim"><td><span class="sev ' + esc(item.severity) + '">' + esc(SEV_KO[item.severity] || item.severity) + '</span></td>' +
        '<td><code class="k">' + esc(item.kind) + '</code></td><td class="mono">' + esc(item.target) + '</td>' +
        '<td>탐지되지 않음 (주입된 결함)</td><td></td></tr>';
    }).join('');

    var tps = findings.filter(function (item) { return expectedMap[key(item)]; }).length;
    var head = state.truth
      ? '<div class="kpis"><div class="kpi ok"><span>일치</span><b>' + tps + '</b></div>' +
        '<div class="kpi ' + (findings.length - tps ? 'bad' : '') + '"><span>오탐</span><b>' + (findings.length - tps) + '</b></div>' +
        '<div class="kpi ' + (missed.length ? 'warn' : 'ok') + '"><span>누락</span><b>' + missed.length + '</b></div></div>'
      : '';

    return head + '<table class="grid"><thead><tr><th>심각도</th><th>유형</th><th>대상</th><th>내용</th><th>근거</th></tr></thead><tbody>' +
      (rows || '<tr><td colspan="5" class="empty">탐지된 불일치가 없습니다 — 정상 근무입니다.</td></tr>') + missedRows + '</tbody></table>' +
      '<p class="hint">근거 칩을 누르면 원본 로그에서 해당 행을 표시합니다. 정답 비교는 사이드바의 “정답 표시”를 켜면 보입니다.</p>';
  }

  // -------------------------------------------------------- verification
  function renderVerification(result) {
    var verification = result.verification || {};
    var history = result.verifications || (verification.verdict ? [verification] : []);
    var caught = [];
    history.slice(0, -1).forEach(function (attemptResult, index) {
      (attemptResult.claims || []).forEach(function (claim) {
        if (claim.status === 'fail') caught.push({ attempt: index + 1, claim: claim });
      });
    });
    var claims = verification.claims || [];
    var fails = claims.filter(function (c) { return c.status === 'fail'; });
    var downgraded = claims.filter(function (c) { return c.status === 'downgraded'; });
    var pass = claims.filter(function (c) { return c.status === 'pass'; });
    var coverage = verification.coverage || {};

    var kpis = '<div class="kpis">' +
      '<div class="kpi ' + (verification.verdict === 'pass' ? 'ok' : 'bad') + '"><span>판정</span><b>' + esc(verification.verdict) + '</b></div>' +
      '<div class="kpi ok"><span>통과</span><b>' + pass.length + '</b></div>' +
      '<div class="kpi ' + (fails.length ? 'bad' : '') + '"><span>실패</span><b>' + fails.length + '</b></div>' +
      '<div class="kpi warn"><span>확인 불가</span><b>' + downgraded.length + '</b></div>' +
      '<div class="kpi"><span>커버리지</span><b>' + (coverage.covered || 0) + '/' + (coverage.must_cover || 0) + '</b></div>' +
      '</div>';

    var rows = claims.map(function (claim) {
      return '<div class="claim ' + esc(claim.status) + '">' +
        '<span class="cid">' + esc(claim.cid) + '</span>' +
        '<span class="kind">' + esc(claim.kind) + '</span>' +
        '<span><span class="status-tag ' + esc(claim.status) + '">' + esc(claim.status) + '</span> ' +
        '<code class="k">' + esc(claim.subject) + '</code> — ' + esc(claim.reason) + '</span></div>';
    }).join('');

    var caughtBlock = caught.length
      ? '<h4 style="margin:16px 0 6px;font-size:12px;color:var(--bad)">1차 검증에서 잡힌 주장 ' + caught.length +
        '건 — 사람이 읽기 전에 반려됨</h4>' +
        caught.map(function (item) {
          return '<div class="claim fail"><span class="cid">R' + item.attempt + '</span><span class="kind">' + esc(item.claim.kind) + '</span>' +
            '<span><code class="k">' + esc(item.claim.subject) + '</code> — ' + esc(item.claim.reason) + '</span></div>';
        }).join('')
      : '';

    var failedBlock = fails.length
      ? '<h4 style="margin:14px 0 6px;font-size:12px;color:var(--bad)">검증 실패 — 재작성 또는 이관 사유</h4>' +
        fails.map(function (claim) {
          return '<div class="claim fail"><span class="cid">' + esc(claim.cid) + '</span><span class="kind">' + esc(claim.kind) + '</span>' +
            '<span><code class="k">' + esc(claim.subject) + '</code> — ' + esc(claim.reason) + '</span></div>';
        }).join('')
      : '';

    return kpis + caughtBlock + failedBlock +
      '<h4 style="margin:16px 0 6px;font-size:12px;color:var(--dim)">주장 ' + claims.length + '건</h4>' + rows +
      '<p class="hint">검증자는 작성자의 숫자를 신뢰하지 않고 툴 레이어로 같은 값을 다시 계산합니다. 데이터가 없으면 “확인 불가”로 내리고, 근거 id가 없거나 수치가 다르면 실패로 처리합니다.</p>';
  }

  // ----------------------------------------------------------------- log
  function renderLog(result) {
    var scenario = state.current;
    var rows = Engine.parseLog(scenario.log);
    var flagged = {};
    (result.discrepancies || []).forEach(function (item) {
      if (item.kind === 'TIMESTAMP_ANOMALY' || item.kind === 'DUPLICATE_ENTRY' || item.kind === 'UNMATCHED_PAYOUT') {
        (item.evidence || []).forEach(function (id) { flagged[id] = item.kind; });
      }
    });
    var body = rows.events.map(function (event) {
      var cls = flagged[event.eid] ? 'flagged' : '';
      return '<tr class="' + cls + '" id="row-' + esc(event.eid) + '"><td>' + esc(event.eid) + '</td>' +
        '<td>' + esc(event.ts.toISOString().slice(5, 16).replace('T', ' ')) + '</td>' +
        '<td>' + esc(event.type) + '</td><td>' + esc(event.ref) + '</td><td>' + esc(event.sku) + '</td>' +
        '<td>' + (event.qty || '') + '</td><td>' + (event.amount || '') + '</td><td>' + esc(event.payment) + '</td>' +
        '<td>' + esc(event.note) + '</td></tr>';
    }).join('');
    var rejected = rows.rejected.map(function (row) {
      return '<div class="row"><span>행 ' + row.row + '</span><span>' + esc(row.reason) + '</span></div>';
    }).join('');
    var tickets = (scenario.tickets.tickets || []).map(function (ticket) {
      return '<div class="row"><span>' + esc(ticket.id) + '</span><span>' + esc(ticket.priority) + ' · ' + esc(ticket.status) + ' — ' + esc(ticket.summary) + '</span></div>';
    }).join('');
    var alerts = (scenario.alerts.alerts || []).map(function (alert) {
      return '<div class="row"><span>' + esc(alert.id) + '</span><span>' + esc(alert.severity) + ' — ' + esc(alert.message) + '</span></div>';
    }).join('');

    return '<div class="log-wrap"><table class="log"><thead><tr><th>id</th><th>시각</th><th>유형</th><th>ref</th><th>sku</th><th>qty</th><th>금액</th><th>결제</th><th>비고</th></tr></thead><tbody>' +
      body + '</tbody></table></div>' +
      '<div class="subcards">' +
        '<div class="subcard"><h5>판독 실패 행 ' + rows.rejected.length + '</h5>' + (rejected || '<p class="hint">없음</p>') + '</div>' +
        '<div class="subcard"><h5>티켓 ' + (scenario.tickets.tickets || []).length + ' · 경보 ' + (scenario.alerts.alerts || []).length + '</h5>' + (tickets + alerts || '<p class="hint">없음</p>') + '</div>' +
      '</div>';
  }

  function renderRaw(trace) {
    var copy = JSON.parse(JSON.stringify(trace));
    if (copy.result && copy.result.handover) copy.result.handover.verification = undefined;
    return '<pre class="json">' + esc(JSON.stringify(copy, null, 1)) + '</pre>';
  }

  // ------------------------------------------------------------- wiring
  function wirePanel(panel) {
    panel.querySelectorAll('.ev').forEach(function (chip) {
      chip.addEventListener('click', function () {
        var id = chip.dataset.ev;
        state.tab = 'log';
        renderPanels();
        var row = document.getElementById('row-' + id);
        if (row) {
          row.classList.add('hit');
          row.scrollIntoView({ block: 'center' });
          setTimeout(function () { row.classList.remove('hit'); }, 2400);
        }
      });
    });
  }

  // ----------------------------------------------------------- eval view
  function renderEval() {
    var ev = DATA.eval || {};
    if (!ev.detection) {
      $('eval-note').textContent = 'eval/results.json이 없습니다. python3 eval/run_eval.py 를 실행하세요.';
      return;
    }
    var det = ev.detection;
    var ver = ev.verification;
    var ctl = ev.control;
    var cost = ev.cost;
    $('eval-note').textContent =
      '합성 야간 근무 ' + ev.scenarios + '건을 파이썬 엔진으로 실행한 결과입니다. 정답은 규칙의 출력이 아니라 ' +
      '“시나리오에 주입한 결함 목록”이므로, 규칙이 놓치면 재현율이, 없는데 잡으면 정밀도가 떨어집니다.';
    var cards = [
      { label: 'Precision', value: det.precision.toFixed(3), note: '오탐 ' + det.fp + '건' },
      { label: 'Recall', value: det.recall.toFixed(3), note: '누락 ' + det.fn + '건 / 정답 ' + det.tp + '건' },
      { label: '심각도 일치', value: det.severity_agreement.toFixed(3), note: '일치한 항목의 등급' },
      { label: '정상 근무 오탐', value: det.clean_false_alarms, note: det.clean_scenarios + '건의 정상 근무' },
      { label: '작성 오류 차단', value: ver.adversarial_caught + '/' + ver.adversarial_total, note: '검증자 1차 실행' },
      { label: '재작성 복구', value: ver.rewrite_success, note: '재작성 후 통과' },
      { label: '검증 통과율(1차)', value: (ver.first_attempt_pass_rate * 100).toFixed(1) + '%', note: '주장 ' + ver.claims_checked + '건 검사' },
      { label: '비용', value: cost.tool_calls_mean.toFixed(1), note: '툴 호출/실행 · ' + cost.latency_mean_ms.toFixed(1) + 'ms' }
    ];
    $('eval-grid').innerHTML = cards.map(function (card) {
      return '<div class="eval-card"><span>' + esc(card.label) + '</span><b>' + esc(card.value) + '</b><small>' + esc(card.note) + '</small></div>';
    }).join('');

    var rows = DATA.scenarios.map(function (scenario) {
      var trace = scenario.trace || {};
      var result = trace.result || {};
      var expected = ((scenario.meta.expected || {}).discrepancies || []).length;
      var found = (result.discrepancies || []).length;
      var status = trace.status || '–';
      return '<tr><td class="mono">' + esc(scenario.id) + '</td><td>' + esc(CATEGORY_LABEL[scenario.category] || scenario.category) + '</td>' +
        '<td class="mono">' + expected + '</td><td class="mono">' + found + '</td>' +
        '<td><span class="status-tag ' + (status === 'ok' ? 'pass' : status === 'refused' ? 'downgraded' : 'fail') + '">' + esc(status) + '</span></td>' +
        '<td class="mono">' + esc((trace.metrics && trace.metrics.writer_attempts) || '–') + '</td>' +
        '<td class="mono">' + esc((trace.metrics && trace.metrics.tool_calls) || '–') + '</td>' +
        '<td>' + esc(scenario.title) + '</td></tr>';
    }).join('');
    $('eval-table').innerHTML = '<table class="grid"><thead><tr><th>ID</th><th>유형</th><th>정답</th><th>탐지</th><th>상태</th><th>재작성</th><th>툴 호출</th><th>시나리오</th></tr></thead><tbody>' + rows + '</tbody></table>';
    void ctl;
  }

  var booted = false;

  // --------------------------------------------------------------- boot
  function boot() {
    if (booted) return;
    booted = true;
    renderHeader();
    renderFilters();
    renderList();
    renderPipeline();
    renderEval();

    $('btn-run').addEventListener('click', function () { run('live'); });
    $('btn-recorded').addEventListener('click', function () { run('recorded'); });
    $('truth-toggle').addEventListener('change', function (event) {
      state.truth = event.target.checked;
      renderList();
      if (state.result) renderPanels();
    });
    $('tabs').querySelectorAll('button').forEach(function (button) {
      button.addEventListener('click', function () {
        state.tab = button.dataset.tab;
        renderPanels();
      });
    });

    var first = DATA.scenarios.filter(function (s) { return s.category === 'urgent'; })[0] || DATA.scenarios[0];
    selectScenario(first.id);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
