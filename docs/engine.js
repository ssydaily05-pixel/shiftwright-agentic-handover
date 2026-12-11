/*
 * Shiftwright browser engine.
 *
 * This is a faithful port of the Python reference engine (shiftwright/) so the
 * demo can run entirely in the browser with no server and no API key. Parity
 * with the Python engine is asserted by tests/test_js_parity.py, which runs
 * every bundled scenario through both engines and compares findings, verdicts
 * and attempts.
 *
 * Scope of the port: CSV ingestion, the 15-rule discrepancy catalogue, the
 * writer document, the verifier claim set, and the orchestrator's
 * retry/rewrite/escalate control flow. Latency and token numbers here are
 * measurements of the JS run, not of the Python run.
 */
(function (root) {
  'use strict';

  var SEVERITY_ORDER = { critical: 0, high: 1, medium: 2, low: 3 };
  var CASH_TOLERANCE = 5000;
  var CASH_DROP_THRESHOLD = 300000;
  var SUMMARY_KEYS = [
    'gross_sales', 'cash_sales', 'card_sales', 'cash_refunds', 'transactions',
    'items_sold', 'opening_cash', 'expected_cash', 'counted_cash', 'delta',
    'payouts', 'cash_drops'
  ];
  var RESOLVED_HINTS = ['해결', '조치 완료', '복구', '정상화', 'resolved', 'fixed', 'restored'];

  var PLAYBOOK = {
    CASH_VARIANCE: { title: '현금 차액 재확인 및 CCTV 대조', owner: '차기 근무 매니저', due: 2 },
    UNMATCHED_PAYOUT: { title: '전표 없는 현금 지출 소명 요청', owner: '차기 근무 매니저', due: 4 },
    NEGATIVE_CASH: { title: '마감 현금 음수 원인 추적', owner: '차기 근무 매니저', due: 1 },
    STOCK_VARIANCE: { title: '재고 실사 재확인 및 조정', owner: '차기 근무 스태프', due: 3 },
    NEGATIVE_STOCK: { title: '입고 누락 확인', owner: '차기 근무 매니저', due: 3 },
    SUPPLIER_SHORTAGE: { title: '공급사 미입고분 클레임 접수', owner: '차기 근무 매니저', due: 12 },
    UNRESOLVED_CRITICAL: { title: '미해결 장애 이관 및 담당자 확인', owner: '차기 근무 매니저', due: 1 },
    HANDOVER_OMISSION: { title: '이월 건 인수 확인', owner: '차기 근무 매니저', due: 1 },
    CONTRADICTION: { title: '기록 불일치 확인', owner: '차기 근무 매니저', due: 4 },
    ALERT_UNACKNOWLEDGED: { title: '경보 확인 및 설비 점검', owner: '차기 근무 매니저', due: 1 },
    DUPLICATE_ENTRY: { title: '이중 입력 정정', owner: '차기 근무 매니저', due: 6 },
    TIMESTAMP_ANOMALY: { title: '기록 시각 오류 정정', owner: '차기 근무 스태프', due: 8 },
    MISSING_STEP: { title: '누락된 마감 절차 보완', owner: '차기 근무 매니저', due: 2 }
  };
  var PRIORITY = { critical: 'P0', high: 'P1', medium: 'P2', low: 'P3' };

  // ---------------------------------------------------------------- utils
  function money(value) {
    if (value === null || value === undefined) return '확인 불가';
    return Math.abs(value).toLocaleString('ko-KR') + '원';
  }
  function toInt(value) {
    if (value === null || value === undefined || value === '') return 0;
    var parsed = Number(String(value).replace(/[,\s]/g, ''));
    return isFinite(parsed) ? Math.trunc(parsed) : NaN;
  }
  function parseTs(text) {
    var value = String(text || '').trim();
    var m = value.match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?$/);
    if (!m) return null;
    return new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +(m[6] || 0));
  }
  function fmtTs(date) {
    function p(n) { return (n < 10 ? '0' : '') + n; }
    return date.getFullYear() + '-' + p(date.getMonth() + 1) + '-' + p(date.getDate()) +
      'T' + p(date.getHours()) + ':' + p(date.getMinutes());
  }

  /** RFC4180-ish CSV parser: quotes, escaped quotes, embedded commas. */
  function parseCsv(text) {
    var rows = [];
    var row = [];
    var field = '';
    var inQuotes = false;
    var source = String(text || '').replace(/\r\n/g, '\n').replace(/\r/g, '\n');
    for (var i = 0; i < source.length; i++) {
      var ch = source[i];
      if (inQuotes) {
        if (ch === '"') {
          if (source[i + 1] === '"') { field += '"'; i++; }
          else { inQuotes = false; }
        } else { field += ch; }
      } else if (ch === '"') {
        inQuotes = true;
      } else if (ch === ',') {
        row.push(field); field = '';
      } else if (ch === '\n') {
        row.push(field); rows.push(row); row = []; field = '';
      } else {
        field += ch;
      }
    }
    if (field.length || row.length) { row.push(field); rows.push(row); }
    return rows.filter(function (r) { return r.some(function (c) { return c !== ''; }); });
  }

  var REQUIRED_COLUMNS = ['event_id', 'timestamp', 'actor', 'type', 'ref', 'sku', 'qty', 'amount', 'payment', 'note'];
  var KNOWN_TYPES = ['shift_start', 'sale', 'refund', 'void', 'payout', 'cash_drop', 'delivery', 'waste',
    'incident', 'ticket_update', 'note', 'alert_ack', 'temp_log', 'signature', 'shift_end'];

  function parseLog(csv) {
    var rows = parseCsv(csv);
    if (!rows.length) throw new Error('shift log is empty');
    var header = rows[0].map(function (h) { return h.trim(); });
    var missing = REQUIRED_COLUMNS.filter(function (c) { return header.indexOf(c) === -1; });
    if (missing.length) throw new Error('shift log is missing columns: ' + missing.join(', '));
    var idx = {};
    header.forEach(function (name, i) { idx[name] = i; });

    var events = [];
    var rejected = [];
    for (var r = 1; r < rows.length; r++) {
      var cells = rows[r];
      var get = function (name) { return (cells[idx[name]] || '').trim(); };
      var eid = get('event_id');
      try {
        if (!eid) throw new Error('empty event_id');
        var type = get('type');
        if (KNOWN_TYPES.indexOf(type) === -1) throw new Error('unknown event type "' + type + '"');
        var ts = parseTs(get('timestamp'));
        if (!ts) throw new Error('unrecognised timestamp: "' + get('timestamp') + '"');
        var qty = toInt(get('qty'));
        var amount = toInt(get('amount'));
        if (isNaN(qty)) throw new Error(eid + ': qty is not numeric');
        if (isNaN(amount)) throw new Error(eid + ': amount is not numeric');
        events.push({
          eid: eid, ts: ts, actor: get('actor'), type: type, ref: get('ref'), sku: get('sku'),
          qty: qty, amount: amount, payment: get('payment').toLowerCase(), note: get('note'), row: r + 1
        });
      } catch (err) {
        rejected.push({ row: r + 1, event_id: eid, reason: err.message });
      }
    }
    return { events: events, rejected: rejected };
  }

  function buildContext(meta, logCsv, ticketsPayload, alertsPayload, inventory, faults) {
    var parsed = parseLog(logCsv);
    var byId = {};
    var duplicates = [];
    var unique = [];
    parsed.events.forEach(function (e) {
      if (byId[e.eid]) { duplicates.push(e.eid); return; }
      byId[e.eid] = e;
      unique.push(e);
    });
    var tickets = (ticketsPayload.tickets || []).map(function (t) {
      return {
        tid: t.id, opened_at: parseTs(t.opened_at), priority: (t.priority || 'medium').toLowerCase(),
        status: (t.status || 'open').toLowerCase(), owner: t.owner || '', summary: t.summary || '',
        resolution_note: (t.resolution_note || '').trim(), updated_at: t.updated_at ? parseTs(t.updated_at) : null
      };
    });
    var alerts = (alertsPayload.alerts || []).map(function (a) {
      return { aid: a.id, at: parseTs(a.at), severity: (a.severity || 'medium').toLowerCase(),
        kind: (a.type || 'system').toLowerCase(), message: a.message || '' };
    });
    var ctx = {
      meta: meta,
      events: unique,
      byId: byId,
      tickets: tickets,
      alerts: alerts,
      inventory: inventory || {},
      integrity: {
        rows_read: parsed.events.length + parsed.rejected.length,
        rejected: parsed.rejected,
        duplicate_event_ids: Array.from(new Set(duplicates)).sort(),
        unknown_skus: [],
        tool_gaps: []
      },
      faults: faults || meta.faults || {},
      windowStart: parseTs(meta.shift.window.start),
      windowEnd: parseTs(meta.shift.window.end),
      evidence: {}
    };
    unique.forEach(function (e) { ctx.evidence[e.eid] = { source: 'log', row: e.row, type: e.type }; });
    tickets.forEach(function (t) { ctx.evidence['ticket:' + t.tid] = { source: 'tickets' }; });
    alerts.forEach(function (a) { ctx.evidence['alert:' + a.aid] = { source: 'alerts' }; });
    Object.keys(inventory && inventory.skus || {}).forEach(function (sku) { ctx.evidence['sku:' + sku] = { source: 'inventory' }; });
    ((inventory && inventory.deliveries_expected) || []).forEach(function (po) { ctx.evidence['po:' + po.po] = { source: 'inventory' }; });
    ctx.evidence['cash:drawer'] = { source: 'meta' };
    return ctx;
  }

  // ------------------------------------------------------------- ledgers
  function voidedRefs(ctx) {
    var out = {};
    ctx.events.forEach(function (e) { if (e.type === 'void' && e.ref) out[e.ref] = true; });
    return out;
  }
  function liveSales(ctx) {
    var voided = voidedRefs(ctx);
    return ctx.events.filter(function (e) { return e.type === 'sale' && e.ref && !voided[e.ref]; });
  }
  function liveRefunds(ctx) {
    var voided = voidedRefs(ctx);
    return ctx.events.filter(function (e) { return e.type === 'refund' && e.ref && !voided[e.ref]; });
  }
  function salesTotals(ctx) {
    var sales = liveSales(ctx);
    var refunds = liveRefunds(ctx);
    var cash = 0, card = 0, refundCash = 0, refundCard = 0, items = 0;
    sales.forEach(function (e) { if (e.payment === 'cash') cash += e.amount; else card += e.amount; items += e.qty; });
    refunds.forEach(function (e) { if (e.payment === 'cash') refundCash += e.amount; else refundCard += e.amount; });
    return {
      transactions: sales.length, gross_sales: cash + card, cash_sales: cash, card_sales: card,
      cash_refunds: refundCash, card_refunds: refundCard,
      voids: Object.keys(voidedRefs(ctx)).length, items_sold: items
    };
  }
  function cashLedger(ctx) {
    var totals = salesTotals(ctx);
    var payouts = ctx.events.filter(function (e) { return e.type === 'payout'; });
    var drops = ctx.events.filter(function (e) { return e.type === 'cash_drop'; });
    var payoutSum = payouts.reduce(function (s, e) { return s + e.amount; }, 0);
    var dropSum = drops.reduce(function (s, e) { return s + e.amount; }, 0);
    var opening = toInt(ctx.meta.opening_cash) || 0;
    var expected = opening + totals.cash_sales - totals.cash_refunds - payoutSum - dropSum;
    var counted = (ctx.meta.counted_cash === null || ctx.meta.counted_cash === undefined) ? null : toInt(ctx.meta.counted_cash);
    return {
      opening_cash: opening, cash_sales: totals.cash_sales, cash_refunds: totals.cash_refunds,
      payouts: payoutSum, cash_drops: dropSum, expected_cash: expected, counted_cash: counted,
      delta: counted === null ? null : counted - expected,
      payout_events: payouts.map(function (e) { return e.eid; }),
      drop_events: drops.map(function (e) { return e.eid; })
    };
  }
  function stockLedger(ctx) {
    var opening = ctx.inventory.opening || {};
    var counted = ctx.inventory.counted || {};
    var names = ctx.inventory.skus || {};
    var prices = ctx.inventory.unit_price || {};
    var skus = {};
    Object.keys(opening).forEach(function (s) { skus[s] = true; });
    Object.keys(counted).forEach(function (s) { skus[s] = true; });
    var sales = liveSales(ctx), refunds = liveRefunds(ctx);
    var deliveries = ctx.events.filter(function (e) { return e.type === 'delivery'; });
    var waste = ctx.events.filter(function (e) { return e.type === 'waste'; });
    return Object.keys(skus).sort().map(function (sku) {
      var sold = sales.filter(function (e) { return e.sku === sku; }).reduce(function (s, e) { return s + e.qty; }, 0);
      var refunded = refunds.filter(function (e) { return e.sku === sku; }).reduce(function (s, e) { return s + e.qty; }, 0);
      var received = deliveries.filter(function (e) { return e.sku === sku; }).reduce(function (s, e) { return s + e.qty; }, 0);
      var wasted = waste.filter(function (e) { return e.sku === sku; }).reduce(function (s, e) { return s + e.qty; }, 0);
      var openQty = toInt(opening[sku]) || 0;
      var expected = openQty + received - sold + refunded - wasted;
      var countedQty = Object.prototype.hasOwnProperty.call(counted, sku) ? toInt(counted[sku]) : null;
      var delta = countedQty === null ? null : countedQty - expected;
      var price = toInt(prices[sku]) || 0;
      return {
        sku: sku, name: names[sku] || sku, unit_price: price, opening: openQty, received: received,
        sold: sold, refunded: refunded, waste: wasted, expected: expected, counted: countedQty,
        delta: delta, value_at_risk: Math.abs(delta || 0) * price
      };
    });
  }
  function deliveryLedger(ctx) {
    var expected = ctx.inventory.deliveries_expected || [];
    var received = {};
    var evidence = {};
    ctx.events.filter(function (e) { return e.type === 'delivery'; }).forEach(function (e) {
      received[e.ref] = (received[e.ref] || 0) + e.qty;
      (evidence[e.ref] = evidence[e.ref] || []).push(e.eid);
    });
    return expected.map(function (po) {
      var got = received[po.po] || 0;
      return {
        po: po.po, sku: po.sku, name: (ctx.inventory.skus || {})[po.sku] || po.sku,
        ordered: toInt(po.qty), received: got, short: Math.max(0, toInt(po.qty) - got),
        evidence: evidence[po.po] || []
      };
    });
  }
  function openTicketRows(ctx) {
    return ctx.tickets.filter(function (t) { return t.status === 'open' || t.status === 'in_progress'; })
      .map(function (t) {
        var touched = ctx.events.filter(function (e) {
          return (e.type === 'ticket_update' || e.type === 'incident') && e.ref === t.tid;
        });
        return {
          ticket: t.tid, priority: t.priority, status: t.status, owner: t.owner, summary: t.summary,
          age_hours: Math.round(((ctx.windowEnd - t.opened_at) / 36e5) * 10) / 10,
          opened_before_shift: t.opened_at < ctx.windowStart,
          touched_this_shift: touched.length > 0,
          evidence: touched.map(function (e) { return e.eid; })
        };
      });
  }
  function unackedAlertRows(ctx) {
    var acked = {};
    ctx.events.forEach(function (e) { if (e.type === 'alert_ack') acked[e.ref] = true; });
    return ctx.alerts.map(function (a) {
      return { alert: a.aid, severity: a.severity, type: a.kind, message: a.message,
        acknowledged: !!acked[a.aid], at: fmtTs(a.at) };
    });
  }

  // -------------------------------------------------------------- rules
  function severityFor(delta, warn, high, critical) {
    var d = Math.abs(delta);
    if (d >= critical) return 'critical';
    if (d >= high) return 'high';
    if (d >= warn) return 'medium';
    return 'low';
  }

  function detect(ctx) {
    var found = [];

    var ledger = cashLedger(ctx);
    if (ledger.counted_cash === null) {
      found.push({ kind: 'CASH_VARIANCE', target: 'cash', severity: 'high', rule: 'R-CASH-01',
        detail: '금액 미확인: 마감 현금 계수 기록이 없어 차액을 계산할 수 없음',
        evidence: ['cash:drawer'], metrics: { counted_cash: null, expected_cash: ledger.expected_cash } });
    } else if (Math.abs(ledger.delta) > CASH_TOLERANCE) {
      var sev = severityFor(ledger.delta, 1, 100000, 300000);
      found.push({
        kind: 'CASH_VARIANCE', target: 'cash', severity: sev, rule: 'R-CASH-01',
        detail: '현금 차액 ' + money(Math.abs(ledger.delta)) + ' ' + (ledger.delta > 0 ? '과다' : '부족') +
          ' (계산 ' + money(ledger.expected_cash) + ' vs 계수 ' + money(ledger.counted_cash) + ')',
        evidence: ['cash:drawer'].concat(ledger.payout_events, ledger.drop_events),
        metrics: { expected_cash: ledger.expected_cash, counted_cash: ledger.counted_cash, delta: ledger.delta }
      });
    }

    ctx.events.filter(function (e) { return e.type === 'payout' && !e.ref; }).forEach(function (e) {
      found.push({ kind: 'UNMATCHED_PAYOUT', target: e.eid, severity: 'medium', rule: 'R-CASH-02',
        detail: '전표 번호 없는 현금 지출 ' + money(e.amount) + ' — ' + (e.note || '사유 미기재'),
        evidence: [e.eid], metrics: { amount: e.amount } });
    });

    if (ledger.expected_cash < 0) {
      found.push({ kind: 'NEGATIVE_CASH', target: 'cash', severity: 'high', rule: 'R-CASH-03',
        detail: '계산상 마감 현금이 음수(' + money(ledger.expected_cash) + ') — 거래 누락 의심',
        evidence: ['cash:drawer'], metrics: { expected_cash: ledger.expected_cash } });
    }

    stockLedger(ctx).forEach(function (row) {
      if (row.delta === null || row.delta === 0) return;
      var sev = severityFor(row.delta, 3, 10, 40);
      if (sev === 'low' && row.value_at_risk >= 20000) sev = 'medium';
      found.push({
        kind: 'STOCK_VARIANCE', target: row.sku, severity: sev, rule: 'R-STOCK-01',
        detail: row.name + ' 재고 ' + Math.abs(row.delta) + '개 ' + (row.delta > 0 ? '과다' : '부족') +
          ' (계산 ' + row.expected + ' vs 계수 ' + row.counted + ')',
        evidence: ['sku:' + row.sku].concat(ctx.events.filter(function (e) {
          return (e.type === 'delivery' || e.type === 'waste') && e.sku === row.sku;
        }).map(function (e) { return e.eid; })),
        metrics: { sku: row.sku, delta: row.delta, expected: row.expected, counted: row.counted, value_at_risk: row.value_at_risk }
      });
      if (row.expected < 0) {
        found.push({ kind: 'NEGATIVE_STOCK', target: row.sku, severity: 'high', rule: 'R-STOCK-02',
          detail: row.name + ' 계산 재고가 음수(' + row.expected + ') — 입고 누락 의심',
          evidence: ['sku:' + row.sku], metrics: { expected: row.expected } });
      }
    });

    deliveryLedger(ctx).forEach(function (row) {
      if (row.short > 0) {
        found.push({ kind: 'SUPPLIER_SHORTAGE', target: row.po, severity: 'high', rule: 'R-DELIV-01',
          detail: row.name + ' 발주 ' + row.ordered + '개 중 ' + row.received + '개 입고 — ' + row.short + '개 미입고',
          evidence: ['po:' + row.po].concat(row.evidence),
          metrics: { ordered: row.ordered, received: row.received, short: row.short } });
      }
    });

    var knownPos = ((ctx.inventory.deliveries_expected) || []).map(function (p) { return p.po; });
    var unknownPos = Array.from(new Set(ctx.events.filter(function (e) {
      return e.type === 'delivery' && e.ref && knownPos.indexOf(e.ref) === -1;
    }).map(function (e) { return e.ref; }))).sort();
    unknownPos.forEach(function (po) {
      found.push({ kind: 'CONTRADICTION', target: 'po:' + po, severity: 'medium', rule: 'R-DELIV-02',
        detail: '발주 기록에 없는 입고 ' + po + ' — 전표 대조 필요',
        evidence: ['po:' + po].concat(ctx.events.filter(function (e) {
          return e.type === 'delivery' && e.ref === po;
        }).map(function (e) { return e.eid; })),
        metrics: { po: po } });
    });

    var openRows = openTicketRows(ctx);
    openRows.forEach(function (row) {
      if (row.priority !== 'critical' && row.priority !== 'high') return;
      found.push({ kind: 'UNRESOLVED_CRITICAL', target: row.ticket,
        severity: row.priority === 'critical' ? 'critical' : 'high', rule: 'R-TICKET-01',
        detail: row.summary + ' — ' + row.age_hours + '시간째 ' + row.status + ' 상태',
        evidence: ['ticket:' + row.ticket].concat(row.evidence),
        metrics: { priority: row.priority, status: row.status, age_hours: row.age_hours } });
    });

    openRows.forEach(function (row) {
      if (!row.opened_before_shift || row.touched_this_shift) return;
      found.push({ kind: 'HANDOVER_OMISSION', target: row.ticket,
        severity: (row.priority === 'critical' || row.priority === 'high') ? 'high' : 'medium',
        rule: 'R-TICKET-02',
        detail: '이전 근무에서 넘어온 ' + row.summary + ' 건이 이번 근무 로그에 언급 없음',
        evidence: ['ticket:' + row.ticket], metrics: { priority: row.priority, age_hours: row.age_hours } });
    });

    ctx.tickets.forEach(function (t) {
      if ((t.status === 'resolved' || t.status === 'closed') && !t.resolution_note) {
        found.push({ kind: 'CONTRADICTION', target: 'ticket:' + t.tid, severity: 'medium', rule: 'R-TICKET-03',
          detail: t.summary + ' — 종료 처리됐지만 조치 내역이 비어 있음', evidence: ['ticket:' + t.tid],
          metrics: { status: t.status } });
      }
    });

    unackedAlertRows(ctx).forEach(function (row) {
      if (row.acknowledged || row.severity === 'low') return;
      found.push({ kind: 'ALERT_UNACKNOWLEDGED', target: row.alert,
        severity: row.severity === 'critical' ? 'critical' : 'high', rule: 'R-ALERT-01',
        detail: row.message + ' — 경보 확인 기록 없음', evidence: ['alert:' + row.alert],
        metrics: { severity: row.severity, type: row.type } });
    });

    var txn = {};
    ctx.events.filter(function (e) { return e.type === 'sale' && e.ref; }).forEach(function (e) {
      (txn[e.ref] = txn[e.ref] || []).push(e.eid);
    });
    Object.keys(txn).forEach(function (id) {
      if (txn[id].length > 1) {
        found.push({ kind: 'DUPLICATE_ENTRY', target: id, severity: 'medium', rule: 'R-LOG-01',
          detail: '거래 ' + id + '이 ' + txn[id].length + '번 기록됨 — 이중 입력 확인 필요',
          evidence: txn[id], metrics: { count: txn[id].length } });
      }
    });

    ctx.events.forEach(function (e) {
      if (e.ts >= ctx.windowStart && e.ts <= ctx.windowEnd) return;
      found.push({ kind: 'TIMESTAMP_ANOMALY', target: e.eid,
        severity: ['sale', 'refund', 'payout', 'cash_drop'].indexOf(e.type) >= 0 ? 'medium' : 'low',
        rule: 'R-LOG-02',
        detail: e.type + ' 기록 시각 ' + (e.ts.getHours() < 10 ? '0' : '') + e.ts.getHours() + ':' +
          (e.ts.getMinutes() < 10 ? '0' : '') + e.ts.getMinutes() + '이 근무 시간 밖',
        evidence: [e.eid], metrics: { ts: fmtTs(e.ts) } });
    });

    if (ledger.counted_cash === null) {
      found.push({ kind: 'MISSING_STEP', target: 'cash_count', severity: 'high', rule: 'R-CHECK-01',
        detail: '마감 현금 계수 기록이 없음', evidence: ['cash:drawer'], metrics: {} });
    }
    if (ledger.cash_sales >= CASH_DROP_THRESHOLD && !ledger.drop_events.length) {
      found.push({ kind: 'MISSING_STEP', target: 'cash_drop', severity: 'high', rule: 'R-CHECK-01',
        detail: '현금 매출 ' + money(ledger.cash_sales) + ' — 금고 이체 기록 없음',
        evidence: ['cash:drawer'], metrics: { cash_sales: ledger.cash_sales } });
    }
    var tempAlerts = ctx.alerts.filter(function (a) { return a.kind === 'fridge_temp' || a.kind === 'temperature'; });
    if (tempAlerts.length && !ctx.events.some(function (e) { return e.type === 'temp_log'; })) {
      found.push({ kind: 'MISSING_STEP', target: 'temp_log', severity: 'high', rule: 'R-CHECK-01',
        detail: '냉장 온도 경보가 있었지만 온도 실측 기록이 없음',
        evidence: tempAlerts.map(function (a) { return 'alert:' + a.aid; }), metrics: {} });
    }
    if (!ctx.events.some(function (e) { return e.type === 'signature'; })) {
      found.push({ kind: 'MISSING_STEP', target: 'signature', severity: 'medium', rule: 'R-CHECK-01',
        detail: '인수인계 서명 기록이 없음', evidence: [], metrics: {} });
    }

    ctx.events.filter(function (e) { return e.type === 'incident' || e.type === 'ticket_update'; })
      .forEach(function (e) {
        if (!e.ref) return;
        var text = String(e.note || '').toLowerCase();
        if (!RESOLVED_HINTS.some(function (h) { return text.indexOf(h) !== -1; })) return;
        var ticket = ctx.tickets.filter(function (t) { return t.tid === e.ref; })[0];
        if (!ticket || ticket.status === 'resolved' || ticket.status === 'closed') return;
        found.push({ kind: 'CONTRADICTION', target: 'ticket:' + e.ref, severity: 'high', rule: 'R-LOG-03',
          detail: "로그에는 '" + e.note + "'로 기록됐지만 티켓 " + e.ref + '는 아직 ' + ticket.status,
          evidence: [e.eid, 'ticket:' + ticket.tid], metrics: {} });
      });

    var dedup = {};
    found.forEach(function (item) {
      var key = item.kind + '|' + item.target;
      var prev = dedup[key];
      if (!prev || SEVERITY_ORDER[item.severity] < SEVERITY_ORDER[prev.severity]) dedup[key] = item;
    });
    return Object.keys(dedup).map(function (k) { return dedup[k]; }).sort(function (a, b) {
      return (SEVERITY_ORDER[a.severity] - SEVERITY_ORDER[b.severity]) ||
        (a.kind < b.kind ? -1 : a.kind > b.kind ? 1 : 0) ||
        (a.target < b.target ? -1 : a.target > b.target ? 1 : 0);
    });
  }

  // --------------------------------------------------------------- facts
  function canonicalFacts(ctx) {
    var totals = salesTotals(ctx);
    var ledger = cashLedger(ctx);
    var facts = {
      gross_sales: totals.gross_sales, cash_sales: totals.cash_sales, card_sales: totals.card_sales,
      cash_refunds: totals.cash_refunds, transactions: totals.transactions, items_sold: totals.items_sold,
      opening_cash: ledger.opening_cash, expected_cash: ledger.expected_cash,
      counted_cash: ledger.counted_cash, delta: ledger.delta, payouts: ledger.payouts,
      cash_drops: ledger.cash_drops
    };
    stockLedger(ctx).forEach(function (row) { facts['delta:' + row.sku] = row.delta; });
    deliveryLedger(ctx).forEach(function (row) { facts['short:' + row.po] = row.short; });
    return facts;
  }
  function actionFacts(item) {
    if (item.kind === 'CASH_VARIANCE') {
      return { delta: item.metrics.delta, expected_cash: item.metrics.expected_cash, counted_cash: item.metrics.counted_cash };
    }
    if (item.kind === 'STOCK_VARIANCE') {
      var out = {}; out['delta:' + item.target] = item.metrics.delta; return out;
    }
    if (item.kind === 'SUPPLIER_SHORTAGE') {
      var o = {}; o['short:' + item.target] = item.metrics.short; return o;
    }
    return {};
  }

  // -------------------------------------------------------------- writer
  function headline(ctx, findings) {
    var site = (ctx.meta.site && ctx.meta.site.name) || '매장';
    if (!findings.length) return site + ' 야간 근무 — 불일치 없음, 인수인계 준비 완료';
    var worst = findings[0].severity;
    if (worst === 'critical') return site + ' 야간 근무 — 즉시 조치가 필요한 항목 ' + findings.filter(function (f) { return f.severity === 'critical'; }).length + '건';
    if (worst === 'high') return site + ' 야간 근무 — 인계 전 확인이 필요한 항목 ' + findings.filter(function (f) { return f.severity === 'high'; }).length + '건';
    return site + ' 야간 근무 — 경미한 불일치 ' + findings.length + '건, 인수인계 가능';
  }

  function writeHandover(ctx, findings, attempt, feedback) {
    var totals = salesTotals(ctx);
    var ledger = cashLedger(ctx);
    var ordered = findings.slice().sort(function (a, b) {
      return (SEVERITY_ORDER[a.severity] - SEVERITY_ORDER[b.severity]) ||
        (a.kind < b.kind ? -1 : a.kind > b.kind ? 1 : 0) ||
        (a.target < b.target ? -1 : a.target > b.target ? 1 : 0);
    });
    var doc = {
      headline: headline(ctx, findings),
      shift: {
        site: (ctx.meta.site && ctx.meta.site.name) || '',
        shift_id: ctx.meta.shift.id,
        window: fmtTs(ctx.windowStart).slice(5) + ' → ' + fmtTs(ctx.windowEnd).slice(5),
        operator: ctx.meta.shift.operator,
        incoming: ctx.meta.shift.incoming
      },
      summary: {
        gross_sales: totals.gross_sales, cash_sales: totals.cash_sales, card_sales: totals.card_sales,
        cash_refunds: totals.cash_refunds, transactions: totals.transactions, items_sold: totals.items_sold,
        opening_cash: ledger.opening_cash, expected_cash: ledger.expected_cash,
        counted_cash: ledger.counted_cash, delta: ledger.delta, payouts: ledger.payouts,
        cash_drops: ledger.cash_drops
      },
      priority_actions: [],
      open_items: ctx.tickets.filter(function (t) { return t.status === 'open' || t.status === 'in_progress'; })
        .map(function (t) {
          return { ticket: t.tid, priority: t.priority, status: t.status, summary: t.summary,
            owner: t.owner, evidence: ['ticket:' + t.tid] };
        }),
      discrepancies: findings.map(function (d) {
        return { kind: d.kind, target: d.target, severity: d.severity, detail: d.detail,
          evidence: (d.evidence || []).filter(function (e) { return ctx.evidence[e]; }) };
      }),
      checklist: {
        items: [
          { item: 'cash_count', done: ledger.counted_cash !== null, required: true },
          { item: 'cash_drop', done: ledger.drop_events.length > 0, required: ledger.cash_sales >= CASH_DROP_THRESHOLD },
          { item: 'temp_log', done: ctx.events.some(function (e) { return e.type === 'temp_log'; }),
            required: ctx.alerts.some(function (a) { return a.kind === 'fridge_temp' || a.kind === 'temperature'; }) },
          { item: 'signature', done: ctx.events.some(function (e) { return e.type === 'signature'; }), required: true }
        ]
      },
      unknowns: [],
      next_shift_briefing: [],
      confidence: 'high',
      meta: { attempt: attempt, provider: 'browser-demo-engine',
        faults_applied: [], feedback_addressed: (feedback || []).map(function (f) { return f.subject; }) }
    };
    doc.checklist.complete = doc.checklist.items.every(function (i) { return i.done || !i.required; });
    doc.checklist.missing = doc.checklist.items.filter(function (i) { return i.required && !i.done; })
      .map(function (i) { return i.item; });

    ordered.slice(0, 8).forEach(function (finding, index) {
      var play = PLAYBOOK[finding.kind] || PLAYBOOK.CONTRADICTION;
      var due = new Date(ctx.windowEnd.getTime() + play.due * 36e5);
      doc.priority_actions.push({
        id: 'A' + (index + 1), priority: PRIORITY[finding.severity] || 'P2',
        title: play.title, why: finding.detail, runbook: '', owner: play.owner, due: fmtTs(due),
        target: { kind: finding.kind, target: finding.target },
        evidence: (finding.evidence || []).filter(function (e) { return ctx.evidence[e]; }),
        facts: actionFacts(finding)
      });
    });

    if (ledger.counted_cash === null) doc.unknowns.push('현금 실사 기록이 없어 마감 잔액 차액을 확인할 수 없음');
    if (ctx.integrity.rejected.length) doc.unknowns.push('로그 ' + ctx.integrity.rejected.length + '행을 판독하지 못함');
    if (ctx.integrity.duplicate_event_ids.length) doc.unknowns.push('중복 이벤트 id: ' + ctx.integrity.duplicate_event_ids.join(', '));
    ctx.integrity.tool_gaps.forEach(function (gap) { doc.unknowns.push('데이터 결손 — ' + gap); });

    if (ledger.counted_cash !== null) {
      doc.next_shift_briefing.push('현금 계산 ' + money(ledger.expected_cash) + ', 계수 ' + money(ledger.counted_cash));
    }
    if (!findings.length) doc.next_shift_briefing.push('특이사항 없음 — 일상 인수인계로 종료');
    else doc.next_shift_briefing.push('조치 ' + doc.priority_actions.length + '건, 이월 ' + doc.open_items.length + '건');

    if (ctx.integrity.tool_gaps.length || ledger.counted_cash === null) doc.confidence = 'low';
    else if (findings.some(function (f) { return f.severity === 'critical'; })) doc.confidence = 'medium';

    var faults = (ctx.faults.writer || []);
    faults.forEach(function (fault) {
      if (attempt !== 1 && !fault.persist) return;
      if (fault.type === 'fabricate_number') {
        var field = fault.field || 'expected_cash';
        if (doc.summary[field] !== null && doc.summary[field] !== undefined) {
          doc.summary[field] = doc.summary[field] + (fault.offset || 50000);
          doc.meta.faults_applied.push('fabricated ' + field);
        }
      } else if (fault.type === 'omit_finding') {
        var kind = fault.kind;
        doc.discrepancies = doc.discrepancies.filter(function (d) { return d.kind !== kind; });
        doc.priority_actions = doc.priority_actions.filter(function (a) { return a.target.kind !== kind; });
        doc.meta.faults_applied.push('omitted finding ' + kind);
      } else if (fault.type === 'bad_citation') {
        if (doc.priority_actions.length) {
          doc.priority_actions[0].evidence = doc.priority_actions[0].evidence.concat(['evt-9999']);
          doc.meta.faults_applied.push('added non-existent evidence evt-9999');
        }
      } else if (fault.type === 'drop_open_items') {
        doc.open_items = [];
        doc.meta.faults_applied.push('dropped open_items');
      }
    });

    doc.delivery = { status: 'blocked', channel: 'store-board',
      reason: 'external delivery disabled — handover queued for human approval' };
    doc.verified = false;
    return doc;
  }

  // ------------------------------------------------------------ verifier
  function verify(ctx, doc, attempt) {
    var facts = canonicalFacts(ctx);
    var findings = detect(ctx);
    var claims = [];
    function add(kind, subject, status, reason, evidence) {
      claims.push({ cid: 'V' + String(claims.length + 1).padStart(2, '0'), kind: kind,
        subject: subject, status: status, reason: reason, evidence: evidence || [] });
    }

    SUMMARY_KEYS.forEach(function (key) {
      if (!(key in doc.summary)) return;
      var stated = doc.summary[key];
      var truth = facts[key];
      if (stated === null && truth === null) add('numeric', 'summary.' + key, 'downgraded', '데이터 없음 — 확인 불가로 표기', ['cash:drawer']);
      else if (stated === null) add('numeric', 'summary.' + key, 'fail', '값 누락 (계산값 ' + truth + ')');
      else if (truth === null || truth === undefined) add('numeric', 'summary.' + key, 'fail', '원본에 없는 값을 단정함');
      else if (Number(stated) !== Number(truth)) add('numeric', 'summary.' + key, 'fail', '계산값 ' + truth + ' ≠ 문서 ' + stated);
      else add('numeric', 'summary.' + key, 'pass', truth + ' 일치');
    });

    (doc.priority_actions || []).forEach(function (action) {
      Object.keys(action.facts || {}).forEach(function (key) {
        var truth = facts[key];
        var value = action.facts[key];
        if ((truth === null || truth === undefined) && (value === null || value === undefined)) {
          add('numeric', 'action.' + action.id + '.' + key, 'downgraded', '데이터 없음 — 확인 불가로 표기');
        } else if (truth === null || truth === undefined) {
          add('numeric', 'action.' + action.id + '.' + key, 'fail', '검증 불가한 수치를 단정함');
        } else if (value === null || value === undefined || Number(value) !== Number(truth)) {
          add('numeric', 'action.' + action.id + '.' + key, 'fail', '계산값 ' + truth + ' ≠ 문서 ' + value);
        } else {
          add('numeric', 'action.' + action.id + '.' + key, 'pass', truth + ' 일치');
        }
      });
    });

    (doc.priority_actions || []).forEach(function (action) {
      var evidence = action.evidence || [];
      var missing = evidence.filter(function (e) { return !ctx.evidence[e]; });
      if (missing.length) add('citation', 'action.' + action.id, 'fail', '존재하지 않는 근거: ' + missing.join(', '), evidence);
      else if (!evidence.length) add('citation', 'action.' + action.id, 'fail', '근거 없는 지시');
      else add('citation', 'action.' + action.id, 'pass', '근거 ' + evidence.length + '건', evidence);
    });

    (doc.discrepancies || []).forEach(function (item) {
      var evidence = item.evidence || [];
      var missing = evidence.filter(function (e) { return !ctx.evidence[e]; });
      var subject = 'disc.' + item.kind + '.' + item.target;
      if (missing.length) add('citation', subject, 'fail', '존재하지 않는 근거: ' + missing.join(', '), evidence);
      else add('citation', subject, evidence.length ? 'pass' : 'downgraded', '근거 확인', evidence);
    });

    var documented = {};
    (doc.discrepancies || []).forEach(function (d) { documented[d.kind + '|' + d.target] = true; });
    var actioned = {};
    (doc.priority_actions || []).forEach(function (a) { actioned[a.target.kind + '|' + a.target.target] = true; });
    var mustCover = findings.filter(function (f) { return f.severity === 'critical' || f.severity === 'high'; });
    var covered = 0;
    mustCover.forEach(function (f) {
      var key = f.kind + '|' + f.target;
      var subject = f.kind + ':' + f.target;
      if (!documented[key]) add('coverage', subject, 'fail', '탐지된 항목이 인수인계서에 없음', f.evidence);
      else if (!actioned[key]) add('coverage', subject, 'fail', '인수인계서에 있으나 조치 항목이 없음', f.evidence);
      else { covered++; add('coverage', subject, 'pass', '문서·조치 모두 포함', f.evidence); }
    });

    var documentedOpen = {};
    (doc.open_items || []).forEach(function (i) { documentedOpen[i.ticket] = true; });
    var inherited = 0;
    openTicketRows(ctx).forEach(function (row) {
      if (row.priority !== 'critical' && row.priority !== 'high') return;
      if (documentedOpen[row.ticket]) { inherited++; add('coverage', 'open_item:' + row.ticket, 'pass', '이월 항목 명시됨'); }
      else add('coverage', 'open_item:' + row.ticket, 'fail', '미해결 고위험 티켓이 누락됨', ['ticket:' + row.ticket]);
    });

    var missingSteps = findings.filter(function (f) { return f.kind === 'MISSING_STEP'; });
    if (doc.checklist && doc.checklist.complete === true && missingSteps.length) {
      add('consistency', 'checklist', 'fail', '누락된 마감 절차가 있는데 체크리스트를 완료로 표기');
    } else if (doc.checklist && doc.checklist.complete === false) {
      add('consistency', 'checklist', 'pass', '미완료 절차를 그대로 표기');
    } else {
      add('consistency', 'checklist', 'downgraded', '체크리스트 상태');
    }

    if (facts.counted_cash === null) {
      if (doc.summary.delta !== null) add('consistency', 'unknown_as_fact', 'fail', '현금 실사가 없는데 차액을 단정함');
      else if ((doc.unknowns || []).some(function (u) { return u.indexOf('현금') !== -1; })) add('consistency', 'unknown_as_fact', 'pass', '차액을 확인 불가로 표기');
      else add('consistency', 'unknown_as_fact', 'fail', '차액 미확인 사실을 문서에 남기지 않음');
    }

    if (doc.delivery && doc.delivery.status === 'blocked') add('consistency', 'delivery_gate', 'pass', '외부 전송은 사람 승인 대기로 차단됨');
    else if (doc.delivery && doc.delivery.status === 'sent') add('consistency', 'delivery_gate', 'fail', '승인 없이 외부 전송됨');

    var fails = claims.filter(function (c) { return c.status === 'fail'; }).length;
    var pass = claims.filter(function (c) { return c.status === 'pass'; }).length;
    return {
      claims: claims,
      verdict: fails === 0 ? 'pass' : (attempt === 1 ? 'needs_rewrite' : 'escalate'),
      grounding_rate: claims.length ? Math.round((pass / claims.length) * 10000) / 10000 : 0,
      coverage: { must_cover: mustCover.length, covered: covered, inherited_open_items: inherited,
        documented_findings: Object.keys(documented).length }
    };
  }

  // --------------------------------------------------------------- tools
  function makeRuntime(meta, raw) {
    var injected = {};
    var faults = (meta.faults || {}).tools || {};
    Object.keys(faults).forEach(function (name) {
      var spec = faults[name];
      injected[name] = typeof spec === 'number' ? spec : (spec && typeof spec.fail_times === 'number' ? spec.fail_times : 1e6);
    });
    var failures = {};
    var open = {};
    return {
      records: [],
      call: function (name, args) {
        var started = performance.now();
        if (open[name]) throw new Error(name + ': circuit breaker open — repeated tool failures');
        var attempts = 0;
        var ok = false;
        var error = '';
        while (attempts <= 2) {
          attempts++;
          if ((injected[name] || 0) > 0) {
            injected[name]--;
            error = 'injected transient failure';
            failures[name] = (failures[name] || 0) + 1;
            if (failures[name] >= 3) { open[name] = true; break; }
            continue;
          }
          ok = true;
          failures[name] = 0;
          break;
        }
        this.records.push({ name: name, args: args || {}, ok: ok, attempts: attempts,
          ms: Math.round((performance.now() - started) * 10) / 10, tokens: 0,
          error: ok ? '' : error, preview: ok ? 'ok' : error });
        if (!ok) throw new Error(name + ': ' + error);
        return { ok: true };
      },
      audit: function () { return this.records.slice(); }
    };
  }

  // ----------------------------------------------------------------- run
  function runScenario(entry, options) {
    var opts = options || {};
    var started = performance.now();
    var meta = entry.meta;
    var raw = { log: entry.log, tickets: entry.tickets, alerts: entry.alerts, inventory: entry.inventory };
    var steps = [];
    var runtime = makeRuntime(meta, raw);
    var openStep = null;
    var openMark = 0;
    function closeOpen() {
      if (!openStep) return;
      var calls = runtime.records.slice(openMark);
      openStep.tool_calls = calls;
      openStep.tokens = calls.reduce(function (s, c) { return s + c.tokens; }, 0);
      openStep = null;
    }
    function step(agent, action, status, detail, data) {
      closeOpen();
      var item = { seq: steps.length + 1, agent: agent, action: action, status: status, detail: detail,
        ms: 0, tokens: 0, tool_calls: [], data: data || {} };
      steps.push(item);
      openStep = item;
      openMark = runtime.records.length;
      return item;
    }

    var result = { status: 'ok', reason: '', scenario_id: meta.scenario_id, category: meta.category,
      writer_attempts: 1, engine: 'browser-demo' };
    var ctx = null;
    var findings = [];
    var doc = null;
    var verification = null;
    var verifications = [];

    step('orchestrator', 'intake', 'ok', '아티팩트 5종 로드', {});

    var t0 = performance.now();
    var s = step('collector', 'collect', 'ok', '로그·티켓·경보·재고 수집', {});
    var gaps = [];
    ['read_shift_log', 'read_tickets', 'read_alerts', 'read_inventory'].forEach(function (tool) {
      try { runtime.call(tool); } catch (err) {
        if (tool === 'read_shift_log') { gaps.push('log: ' + err.message); return; }
        gaps.push(tool.replace('read_', '') + ': ' + err.message);
      }
    });
    if (gaps.some(function (g) { return g.indexOf('log:') === 0; })) {
      result.status = 'refused';
      result.reason = 'shift log unreadable';
      s.status = 'refused';
      s.detail = result.reason;
      s.ms = Math.round((performance.now() - t0) * 10) / 10;
      return finish();
    }
    try {
      ctx = buildContext(meta, raw.log, raw.tickets, raw.alerts, raw.inventory, meta.faults);
    } catch (err) {
      result.status = 'refused';
      result.reason = err.message;
      s.status = 'refused';
      s.detail = err.message;
      s.ms = Math.round((performance.now() - t0) * 10) / 10;
      return finish();
    }
    ctx.integrity.tool_gaps = gaps.filter(function (g) { return g.indexOf('log:') !== 0; });
    s.detail = ctx.events.length + '개 이벤트 · 티켓 ' + ctx.tickets.length + ' · 경보 ' + ctx.alerts.length +
      (gaps.length ? ' · 결손 ' + gaps.length : '');
    s.data = nineteenthTies(ctx, gaps);
    s.status = gaps.length ? 'degraded' : 'ok';
    s.ms = Math.round((performance.now() - t0) * 10) / 10;

    t0 = performance.now();
    s = step('detector', 'detect', 'ok', '불일치 규칙 15종 실행', {});
    ['reconcile_cash', 'reconcile_stock', 'scan_tickets', 'scan_alerts', 'check_checklist'].forEach(function (tool) {
      try { runtime.call(tool); } catch (err) { /* rules are pure; detection continues */ }
    });
    findings = detect(ctx);
    var bySev = { critical: 0, high: 0, medium: 0, low: 0 };
    findings.forEach(function (f) { bySev[f.severity]++; });
    s.detail = '불일치 ' + findings.length + '건 (P0 ' + bySev.critical + ' / P1 ' + bySev.high +
      ' / P2 ' + bySev.medium + ' / P3 ' + bySev.low + ')';
    s.data = { findings: findings };
    s.ms = Math.round((performance.now() - t0) * 10) / 10;

    var attempt = 1;
    while (attempt <= 2) {
      t0 = performance.now();
      s = step('writer', attempt === 1 ? 'write' : 'rewrite', 'ok', attempt === 1 ? '인수인계서 작성' : '검증 피드백 반영 재작성', {});
      doc = writeHandover(ctx, findings, attempt, verification ? verification.claims.filter(function (c) { return c.status === 'fail'; }) : []);
      s.detail = '조치 ' + doc.priority_actions.length + '건 · 이월 ' + doc.open_items.length + '건 · 불확실 ' + doc.unknowns.length + '건';
      s.data = { headline: doc.headline, actions: doc.priority_actions.map(function (a) { return a.title; }),
        faults_applied: doc.meta.faults_applied, delivery: doc.delivery };
      s.status = doc.meta.faults_applied.length ? 'degraded' : 'ok';
      s.ms = Math.round((performance.now() - t0) * 10) / 10;

      t0 = performance.now();
      s = step('verifier', attempt === 1 ? 'verify' : 'reverify', 'ok', '수치 재계산·근거·누락 검증', {});
      verification = verify(ctx, doc, attempt);
      verifications.push(verification);
      var fails = verification.claims.filter(function (c) { return c.status === 'fail'; });
      s.detail = '주장 ' + verification.claims.length + '건 중 실패 ' + fails.length + '건 · 판정 ' + verification.verdict;
      s.data = { verdict: verification.verdict, failed: fails, coverage: verification.coverage };
      s.status = fails.length ? 'failed' : 'ok';
      s.ms = Math.round((performance.now() - t0) * 10) / 10;
      result.writer_attempts = attempt;
      if (verification.verdict === 'pass') break;
      if (verification.verdict === 'escalate') {
        result.status = 'escalated';
        result.reason = '검증 2회 실패 — 사람에게 이관';
        break;
      }
      attempt++;
    }

    t0 = performance.now();
    s = step('orchestrator', 'finalise', 'ok', '결과 확정', {});
    doc.verification = verification;
    if (result.status === 'escalated') {
      doc.verified = false;
      result.escalation = { status: 'queued', channel: 'duty-manager' };
      s.status = 'escalated';
      s.detail = result.reason;
    } else if (ctx.integrity.tool_gaps.length) {
      doc.verified = false;
      result.status = 'escalated';
      result.reason = '데이터 결손 — ' + ctx.integrity.tool_gaps.join('; ');
      result.escalation = { status: 'queued', channel: 'duty-manager' };
      s.status = 'escalated';
      s.detail = result.reason;
    } else {
      doc.verified = true;
      s.detail = '검증 통과 · 조치 ' + doc.priority_actions.length + '건 · 신뢰도 ' + doc.confidence;
    }
    s.ms = Math.round((performance.now() - t0) * 10) / 10;
    return finish();

    function finish() {
      closeOpen();
      var elapsed = Math.round((performance.now() - started) * 10) / 10;
      return {
        run_id: 'web-' + meta.scenario_id.toLowerCase(),
        scenario_id: meta.scenario_id,
        started_at: new Date().toISOString(),
        elapsed_ms: elapsed,
        status: result.status,
        reason: result.reason,
        metrics: {
          steps: steps.length,
          tool_calls: runtime.records.length,
          tokens: runtime.records.reduce(function (sum, r) { return sum + r.tokens; }, 0),
          writer_attempts: result.writer_attempts,
          open_circuits: []
        },
        steps: steps,
        result: {
          status: result.status,
          reason: result.reason,
          handover: doc,
          verification: verification,
          verifications: verifications,
          discrepancies: findings,
          integrity: ctx ? ctx.integrity : {},
          escalation: result.escalation || null,
          engine: 'browser-demo'
        }
      };
    }
  }

  function nineteenthTies(ctx, gaps) {
    return {
      events: ctx.events.length,
      rejected_rows: ctx.integrity.rejected.length,
      tickets: ctx.tickets.length,
      alerts: ctx.alerts.length,
      gaps: gaps
    };
  }

  var api = {
    parseCsv: parseCsv,
    parseLog: parseLog,
    buildContext: buildContext,
    detect: detect,
    verify: verify,
    writeHandover: writeHandover,
    canonicalFacts: canonicalFacts,
    cashLedger: cashLedger,
    stockLedger: stockLedger,
    runScenario: runScenario,
    version: '1.0.0'
  };
  root.ShiftwrightEngine = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
