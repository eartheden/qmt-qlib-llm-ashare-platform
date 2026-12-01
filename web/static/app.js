/* 本地控制台前端：原生 JS + SVG 图表，零外部依赖 */
'use strict';

const $ = (s) => document.querySelector(s);
const $$ = (s) => Array.from(document.querySelectorAll(s));

const state = { overview: null, backtest: null, account: null, signals: null, ledger: null, ledgerTab: 'orders' };

const fmtPct = (v, d = 2) => v == null ? '—' : (v * 100).toFixed(d) + '%';
const fmtNum = (v, d = 2) => v == null ? '—' : Number(v).toLocaleString('zh-CN', { minimumFractionDigits: d, maximumFractionDigits: d });
const fmtMoney = (v) => v == null ? '—' : '¥' + Number(v).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const signed = (v, pct = false) => {
  if (v == null) return { cls: '', text: '—' };
  const cls = v > 0 ? 'v-up' : v < 0 ? 'v-down' : '';
  const text = (v > 0 ? '+' : '') + (pct ? fmtPct(v) : fmtNum(v));
  return { cls, text };
};

/* ---------- 指标卡 ---------- */
function metricCard(label, value, sub, valueClass = '') {
  return `<div class="metric"><div class="metric-label">${label}</div><div class="metric-value ${valueClass}">${value}</div><div class="metric-sub">${sub || ''}</div></div>`;
}

function renderOverview(d) {
  const m = d.metrics, a = d.account;
  const excess = signed(m.excess_annual_return, true);
  $('#metricsGrid').innerHTML = [
    metricCard('年化收益率', fmtPct(m.annualized_return), '策略样本外', m.annualized_return >= 0 ? 'v-up' : 'v-down'),
    metricCard('沪深300基准', fmtPct(m.benchmark_annual_return), '同期基准', ''),
    metricCard('超额年化', excess.text, '策略 − 基准', excess.cls),
    metricCard('夏普比率', fmtNum(m.sharpe), '风险调整收益', ''),
    metricCard('最大回撤', fmtPct(m.max_drawdown), '历史峰值回撤', 'v-down'),
    metricCard('卡玛比率', fmtNum(m.calmar), '年化 / 回撤', ''),
    metricCard('信息系数 IC', fmtNum(m.ic, 4), `RankIC ${fmtNum(m.rank_ic, 4)} · ${m.n_windows} 窗口`, ''),
    metricCard('日均换手率', fmtPct(m.turnover, 2), '双边换手', ''),
  ].join('');
  $('#dataNote').textContent = m.data_note || '—';

  const sys = d.system;
  $('#sideStatus').textContent = '已连接 · 数据就绪';

  // 账户摘要放总览底部提示（用 subtitle 表达）
  $('#pageSub').textContent = `本机账户总资产 ${fmtMoney(a.total_asset)} · ${a.n_positions} 只持仓 · 全本地闭环`;
}

function renderAccountMetrics(snap, positions) {
  const unrealized = positions.reduce((s, p) => s + (p.pnl || 0), 0);
  $('#accountMetrics').innerHTML = [
    metricCard('总资产', fmtMoney(snap.total_asset), '初始 ¥1,000,000.00', ''),
    metricCard('可用现金', fmtMoney(snap.cash), '本机模拟账户', ''),
    metricCard('持仓市值', fmtMoney(snap.market_value), `${positions.length} 只标的`, ''),
    metricCard('浮动盈亏', (unrealized >= 0 ? '+' : '') + fmtMoney(unrealized), '按最新本地行情', unrealized >= 0 ? 'v-up' : 'v-down'),
    metricCard('订单 / 成交', `${snap.n_orders} / ${snap.n_fills}`, '本机账本笔数', ''),
  ].join('');
}

/* ---------- SVG 图表 ---------- */
function lineChart(el, series, opts = {}) {
  const W = el.clientWidth || 700, H = el.clientHeight || 300;
  const pad = { t: 12, r: 14, b: 26, l: 46 };
  const iw = W - pad.l - pad.r, ih = H - pad.t - pad.b;
  const allVals = series.flatMap(s => s.data).filter(v => Number.isFinite(v));
  if (!allVals.length) { el.innerHTML = '<div class="empty-state">暂无数据</div>'; return; }
  let min = Math.min(...allVals), max = Math.max(...allVals);
  if (opts.zeroBase) { min = Math.min(min, 0); max = Math.max(max, 0); }
  if (min === max) { min -= 1; max += 1; }
  const range = max - min, span = Math.max(range * .08, range * .08 || 1);
  min -= span; max += span;
  const n = series[0].data.length;
  const x = i => pad.l + (n <= 1 ? iw / 2 : (i / (n - 1)) * iw);
  const y = v => pad.t + ih - ((v - min) / (max - min)) * ih;

  let svg = `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">`;
  // 网格与刻度
  const ticks = 4;
  for (let i = 0; i <= ticks; i++) {
    const val = min + (max - min) * (i / ticks);
    const yy = y(val);
    svg += `<line class="grid-line" x1="${pad.l}" y1="${yy}" x2="${W - pad.r}" y2="${yy}"/>`;
    const lbl = opts.pct ? (val * 100).toFixed(0) + '%' : val.toFixed(2);
    svg += `<text class="axis-label" x="${pad.l - 7}" y="${yy + 3}" text-anchor="end">${lbl}</text>`;
  }
  // 填充面积（可选）
  series.forEach(s => {
    if (s.fill) {
      const pts = s.data.map((v, i) => `${x(i)},${y(v)}`).join(' ');
      svg += `<polygon class="${s.fill}" points="${pad.l},${y(0)} ${pts} ${x(n - 1)},${y(0)}"/>`;
    }
  });
  // 折线
  series.forEach(s => {
    const d = s.data.map((v, i) => `${i === 0 ? 'M' : 'L'}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(' ');
    svg += `<path class="${s.cls}" d="${d}"/>`;
  });
  // X 轴日期
  if (opts.dates) {
    const step = Math.max(1, Math.floor(n / 5));
    for (let i = 0; i < n; i += step) {
      svg += `<text class="axis-label" x="${x(i)}" y="${H - 8}" text-anchor="middle">${opts.dates[i].slice(2, 7)}</text>`;
    }
  }
  svg += '</svg>';
  el.innerHTML = svg;
}

function yearlyChart(el, yearly, benchYearly) {
  const W = el.clientWidth || 500, H = el.clientHeight || 200;
  const pad = { t: 12, r: 12, b: 28, l: 44 };
  const iw = W - pad.l - pad.r, ih = H - pad.t - pad.b;
  const years = Object.keys(yearly).sort();
  if (!years.length) { el.innerHTML = '<div class="empty-state">暂无数据</div>'; return; }
  const vals = years.flatMap(y => [yearly[y], benchYearly?.[y] ?? 0]);
  let min = Math.min(0, ...vals), max = Math.max(0, ...vals);
  if (min === max) { min -= .1; max += .1; }
  const span = (max - min) * .1; min -= span; max += span;
  const y = v => pad.t + ih - ((v - min) / (max - min)) * ih;
  const groupW = iw / years.length, barW = Math.min(groupW * .3, 30);
  let svg = `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">`;
  const ticks = 4;
  for (let i = 0; i <= ticks; i++) {
    const val = min + (max - min) * (i / ticks), yy = y(val);
    svg += `<line class="grid-line" x1="${pad.l}" y1="${yy}" x2="${W - pad.r}" y2="${yy}"/>`;
    svg += `<text class="axis-label" x="${pad.l - 6}" y="${yy + 3}" text-anchor="end">${(val * 100).toFixed(0)}%</text>`;
  }
  svg += `<line class="grid-line" x1="${pad.l}" y1="${y(0)}" x2="${W - pad.r}" y2="${y(0)}"/>`;
  years.forEach((yr, idx) => {
    const cx = pad.l + groupW * idx + groupW / 2;
    const v = yearly[yr], bv = benchYearly?.[yr] ?? 0;
    const draw = (val, bx, cls) => {
      const yy = y(val), base = y(0);
      const top = Math.min(yy, base), h = Math.max(Math.abs(yy - base), 1);
      svg += `<rect class="${cls}" x="${bx - barW / 2}" y="${top}" width="${barW}" height="${h}" rx="2"/>`;
    };
    draw(v, cx - barW / 2 - 2, v >= 0 ? 'bar-up' : 'bar-down');
    if (benchYearly) draw(bv, cx + barW / 2 + 2, 'bar-bench');
    svg += `<text class="axis-label" x="${cx}" y="${H - 9}" text-anchor="middle">${yr}</text>`;
  });
  svg += '</svg>';
  el.innerHTML = svg;
}

function renderEquity(eq) {
  if (!eq || !eq.dates.length) return;
  const series = [
    { data: eq.strategy, cls: 'path-strategy' },
    { data: eq.benchmark, cls: 'path-benchmark' },
  ];
  lineChart($('#equityChart'), series, { dates: eq.dates });
  lineChart($('#btEquityChart'), series, { dates: eq.dates });
  lineChart($('#drawdownChart'), [{ data: eq.drawdown, cls: 'path-drawdown', fill: 'area-drawdown' }], { pct: true, zeroBase: true });
}

/* ---------- 表格 ---------- */
function esc(s) { return String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c])); }

function renderPositions(rows) {
  const tb = $('#positionsTable tbody');
  if (!rows.length) { tb.innerHTML = '<tr><td colspan="7" class="empty-state">暂无持仓</td></tr>'; return; }
  tb.innerHTML = rows.map(p => {
    const pnlCls = p.pnl >= 0 ? 'v-up' : 'v-down';
    const pnlTxt = (p.pnl >= 0 ? '+' : '') + fmtMoney(p.pnl) + ` (${p.pnl_pct >= 0 ? '+' : ''}${p.pnl_pct}%)`;
    return `<tr><td class="sym">${esc(p.symbol)}</td><td>${p.volume}</td><td>${fmtNum(p.cost_price, 3)}</td><td>${fmtNum(p.last_price, 3)}</td><td>${fmtMoney(p.market_value)}</td><td class="${pnlCls}">${pnlTxt}</td><td>${esc(p.buy_date)}</td></tr>`;
  }).join('');
}

function renderSignals(items) {
  const tb = $('#signalsTable tbody');
  if (!items.length) { tb.innerHTML = '<tr><td colspan="7" class="empty-state">暂无信号文件</td></tr>'; return; }
  tb.innerHTML = items.map(s => `<tr><td class="sym">${esc(s.file)}</td><td>${esc(s.strategy)}</td><td>${esc(s.frequency)}</td><td>${esc(s.trade_date)}</td><td>${s.count}</td><td>${esc(s.checksum)}</td><td>${esc(s.updated)}</td></tr>`).join('');
}

function renderLedger() {
  const data = state.ledger?.[state.ledgerTab] || [];
  const cols = state.ledgerTab === 'orders'
    ? ['order_id', 'symbol', 'side', 'quantity', 'price', 'status', 'reason', 'trade_date']
    : ['order_id', 'symbol', 'side', 'quantity', 'price', 'commission', 'stamp_duty', 'trade_date'];
  $('#ledgerHead').innerHTML = cols.map(c => `<th>${c}</th>`).join('');
  const tb = $('#ledgerTable tbody');
  if (!data.length) { tb.innerHTML = `<tr><td colspan="${cols.length}" class="empty-state">暂无${state.ledgerTab === 'orders' ? '订单' : '成交'}记录</td></tr>`; return; }
  tb.innerHTML = data.slice().reverse().map(r => `<tr>${cols.map((c, i) => `<td class="${i === 1 ? 'sym' : ''}">${esc(r[c] ?? '—')}</td>`).join('')}</tr>`).join('');
}

/* ---------- 数据加载 ---------- */
async function api(path, opts) {
  const res = await fetch(path, opts);
  if (!res.ok) throw new Error(`${path} → HTTP ${res.status}`);
  return res.json();
}

async function loadAll() {
  $('#sideStatus').textContent = '同步中';
  try {
    const [ov, bt, ac, sg, lg] = await Promise.all([
      api('/api/overview'), api('/api/backtest'), api('/api/account'), api('/api/signals'), api('/api/ledger'),
    ]);
    state.overview = ov; state.backtest = bt; state.account = ac; state.signals = sg; state.ledger = lg;

    renderOverview(ov);
    renderBacktest(bt);
    renderAccount(ac);
    renderSignals(sg.items);
    renderLedger();
    renderEquity(ov.equity);
    $('#sideStatus').textContent = '已连接 · 数据就绪';
  } catch (e) {
    $('#sideStatus').textContent = '连接失败';
    console.error(e);
  }
}

function renderBacktest(bt) {
  const m = bt.metrics || {};
  const excess = signed(m.excess_annual_return, true);
  $('#backtestMetrics').innerHTML = [
    metricCard('年化收益', fmtPct(m.annualized_return), '样本外', m.annualized_return >= 0 ? 'v-up' : 'v-down'),
    metricCard('超额年化', excess.text, 'vs 沪深300', excess.cls),
    metricCard('夏普比率', fmtNum(m.sharpe), '', ''),
    metricCard('最大回撤', fmtPct(m.max_drawdown), '', 'v-down'),
    metricCard('卡玛比率', fmtNum(m.calmar), '', ''),
    metricCard('滚动窗口', String(m.n_windows ?? '—'), 'Walk-Forward', ''),
  ].join('');
  $('#backtestReport').textContent = bt.report || '—';
  const yearly = m.yearly_returns || {};
  yearlyChart($('#yearlyChart'), yearly, m.yearly_benchmark || null);
}

function renderAccount(ac) {
  const snap = ac.snapshot || {};
  renderAccountMetrics(snap, ac.positions || []);
  renderPositions(ac.positions || []);
  $('#localReport').textContent = ac.report || '—';
}

/* ---------- 视图切换 ---------- */
const titles = {
  overview: ['总览', '全本地量化流水线 · 实时读取真实产物'],
  backtest: ['回测分析', '高保真回测 · Walk-Forward 样本外结果'],
  account: ['本机账户', 'PaperBroker 模拟撮合账户与持仓'],
  signals: ['信号中心', '本地目标持仓信号与订单账本'],
  console: ['运行控制台', '一键触发本地流水线并查看日志'],
};
$('#nav').addEventListener('click', e => {
  const btn = e.target.closest('.nav-item');
  if (!btn) return;
  const view = btn.dataset.view;
  $$('.nav-item').forEach(b => b.classList.toggle('active', b === btn));
  $$('.view').forEach(v => v.classList.toggle('active', v.id === `view-${view}`));
  $('#pageTitle').textContent = titles[view][0];
  $('#pageSub').textContent = titles[view][1];
  if (view === 'overview') requestAnimationFrame(() => { if (state.overview) renderEquity(state.overview.equity); });
  if (view === 'backtest') requestAnimationFrame(() => { if (state.overview) renderEquity(state.overview.equity); });
});
$('#refreshBtn').addEventListener('click', e => {
  e.currentTarget.classList.add('spin');
  loadAll().finally(() => setTimeout(() => $('#refreshBtn').classList.remove('spin'), 600));
});

/* 账本 tab */
$$('.tab').forEach(btn => btn.addEventListener('click', () => {
  $$('.tab').forEach(b => b.classList.toggle('active', b === btn));
  state.ledgerTab = btn.dataset.tab;
  renderLedger();
}));

/* ---------- 一键运行 ---------- */
let pollTimer = null;
function renderRunStatus(s) {
  const badge = $('#runBadge'), log = $('#consoleLog'), btn = $('#runBtn');
  const meta = $('#runMeta');
  badge.className = 'run-badge';
  if (s.running) {
    badge.textContent = '运行中'; badge.classList.add('running');
    btn.disabled = true;
  } else if (s.returncode === 0) {
    badge.textContent = '成功'; badge.classList.add('success');
    btn.disabled = false;
  } else if (s.returncode != null) {
    badge.textContent = '失败'; badge.classList.add('error');
    btn.disabled = false;
  } else {
    badge.textContent = '空闲'; btn.disabled = false;
  }
  meta.textContent = s.command ? `${s.command} · 开始 ${s.started_at || '—'}${s.finished_at ? ' · 结束 ' + s.finished_at : ''}` : '尚未运行';
  const lines = (s.log || []).map(l => {
    const cls = /\[ERROR\]|Traceback|Error/.test(l) ? 'log-err' : /fill|完成|落盘|一致性良好|已连接/.test(l) ? 'log-ok' : '';
    return cls ? `<span class="${cls}">${esc(l)}</span>` : esc(l);
  });
  log.innerHTML = lines.length ? lines.join('\n') : '<span class="log-dim">等待运行…</span>';
  log.scrollTop = log.scrollHeight;
}

async function pollRun() {
  try { renderRunStatus(await api('/api/run/status')); } catch (e) { console.error(e); }
}
function startPolling() { if (!pollTimer) pollTimer = setInterval(pollRun, 1200); }
function stopPolling() { if (pollTimer) { clearInterval(pollTimer); pollTimer = null; } }

$('#runBtn').addEventListener('click', async () => {
  const btn = $('#runBtn');
  btn.disabled = true;
  try {
    await api('/api/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'local_run', reset_state: $('#resetCheck').checked }),
    });
    startPolling();
    pollRun();
  } catch (e) {
    alert('触发失败：' + e.message);
    btn.disabled = false;
  }
});

/* ---------- 启动 ---------- */
window.addEventListener('resize', () => { if (state.overview) renderEquity(state.overview.equity); });
loadAll();
startPolling();
