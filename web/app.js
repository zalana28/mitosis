/* MITOSIS dashboard — vanilla JS, no dependencies. */
const $ = (id) => document.getElementById(id);

const WORKER_OPTIONS = [1, 2, 4, 6, 8];
const ITEM_OPTIONS = [12, 24, 36, 48, 64];

const state = {
  data: null,
  selectedRunId: null,
  workers: 6,
  items: 36,
  postError: null,
  pollTimer: null,
  chaos: false,
  pendingPoints: new Set(),
  fusion: null,
  fusionTab: new URLSearchParams(location.search).get("tab") || "ledger",
  token: new URLSearchParams(location.search).get("token") || localStorage.getItem("mitosisToken") || "",
};

function esc(value) {
  return String(value ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

function fmt(v) {
  if (v == null || Number.isNaN(Number(v))) return '—';
  const n = Number(v);
  return n >= 1000 ? `${(n / 1000).toFixed(2)} s` : `${Math.round(n)} ms`;
}

function shortId(id, n = 12) {
  const s = String(id || '');
  return s.length > n ? `${s.slice(0, n)}…` : s;
}

function setHTML(el, html) {
  if (!el) return;
  if (el.__html === html) return;
  el.__html = html;
  el.innerHTML = html;
}

function authHeaders(extra = {}) {
  const headers = { ...extra };
  if (state.token) headers["X-Mitosis-Token"] = state.token;
  return headers;
}

async function loadFusion() {
  try {
    const res = await fetch('/api/fusion', { cache: 'no-store' });
    if (!res.ok) return;
    const body = await res.json();
    state.fusion = body.runs || {};
    renderFusion(state.data);
  } catch (err) {
    console.error('fusion load failed', err);
  }
}

async function apiState() {
  const res = await fetch('/api/state', { cache: 'no-store' });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

function selectedRun(d) {
  if (!d || !d.runs || !d.runs.length) return null;
  return d.runs.find((r) => r.run_id === state.selectedRunId) || d.runs[0];
}

/* ------------------------------------------------------------------ polling */

function schedulePoll(ms) {
  clearTimeout(state.pollTimer);
  state.pollTimer = setTimeout(poll, ms);
}

async function poll() {
  try {
    const data = await apiState();
    const wasBusy = !!(state.data && state.data.busy);
    state.data = data;
    if (!data.busy) {
      if (
        wasBusy ||
        !state.selectedRunId ||
        !data.runs.some((r) => r.run_id === state.selectedRunId)
      ) {
        state.selectedRunId = data.runs.length ? data.runs[0].run_id : null;
      }
    }
    render();
    schedulePoll(data.busy ? 300 : 2000);
  } catch (err) {
    console.error('poll failed', err);
    schedulePoll(2000);
  }
}

/* ----------------------------------------------------------------- controls */

function buildSegs() {
  const ws = $('workersSeg');
  const is = $('itemsSeg');
  ws.innerHTML = WORKER_OPTIONS.map(
    (n) => `<button type="button" data-workers="${n}">${n}</button>`
  ).join('');
  is.innerHTML = ITEM_OPTIONS.map(
    (n) => `<button type="button" data-items="${n}">${n}</button>`
  ).join('');
  ws.addEventListener('click', (event) => {
    const button = event.target.closest('button[data-workers]');
    if (!button || state.data?.busy) return;
    state.workers = Number(button.dataset.workers);
    render();
  });
  is.addEventListener('click', (event) => {
    const button = event.target.closest('button[data-items]');
    if (!button || state.data?.busy) return;
    state.items = Number(button.dataset.items);
    render();
  });
  $('chaosToggle').addEventListener('change', (event) => {
    state.chaos = event.target.checked;
    render();
  });
}

function renderSegs(busy) {
  document.querySelectorAll('#workersSeg button').forEach((button) => {
    button.setAttribute('aria-pressed', String(Number(button.dataset.workers) === state.workers));
    button.disabled = busy;
  });
  document.querySelectorAll('#itemsSeg button').forEach((button) => {
    button.setAttribute('aria-pressed', String(Number(button.dataset.items) === state.items));
    button.disabled = busy;
  });
}

async function onSubmit(event) {
  event.preventDefault();
  if (state.data?.busy) return;
  state.postError = null;
  try {
    const res = await fetch('/api/run', {
      method: 'POST',
      headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ workers: state.workers, items: state.items, chaos: state.chaos }),
    });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      state.postError = body.error || `HTTP ${res.status}`;
    }
  } catch (err) {
    state.postError = String(err);
  }
  kickPoll();
}

function kickPoll() {
  clearTimeout(state.pollTimer);
  poll();
}

async function forkLineage(pointId, origin) {
  if (!pointId || state.pendingPoints.has(pointId)) return;
  state.postError = null;
  state.pendingPoints.add(pointId);
  render();
  try {
    const res = await fetch('/api/lineage', {
      method: 'POST',
      headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ point_id: pointId, origin: origin || '' }),
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) state.postError = body.error || `HTTP ${res.status}`;
  } catch (err) {
    state.postError = String(err);
  } finally {
    state.pendingPoints.delete(pointId);
    kickPoll();
  }
}

/* ------------------------------------------------------------------ render */

function renderWarm(d) {
  const host = $('warmStats');
  const warm = d.warm;
  if (!warm) {
    setHTML(
      host,
      ['WARM DATASET', 'MEMORY MARKER', 'BOOT NONCE', 'WARM READY']
        .map(
          (k) =>
            `<div class="stat-card"><div class="k"><i></i>${k}</div><div class="v">—</div><div class="s">${esc(d.phase)}</div></div>`
        )
        .join('')
    );
    return;
  }
  const h = warm.health || {};
  const cards = [
    {
      k: 'WARM DATASET',
      v: h.data_bytes ? `${Math.round(h.data_bytes / (1024 * 1024))} MiB · RAM only` : '—',
      s: `sha256 ${shortId(h.data_sha256, 18)}`,
    },
    {
      k: 'MEMORY MARKER',
      v: h.memory_marker || '—',
      s: 'from a random 32-byte in-memory secret',
    },
    {
      k: 'BOOT NONCE',
      v: h.boot_nonce || '—',
      s: 'process birth · inherited by every clone',
    },
    {
      k: 'WARM BUILD',
      v: fmt(h.gen_ms),
      s: `health at ${fmt(warm.boot_ms)} after start`,
    },
  ];
  setHTML(
    host,
    cards
      .map(
        (c) =>
          `<div class="stat-card"><div class="k"><i></i>${c.k}</div><div class="v" title="${esc(c.v)}">${esc(c.v)}</div><div class="s" title="${esc(c.s)}">${esc(c.s)}</div></div>`
      )
      .join('')
  );
}

function sourceCardHTML(d, run, pointEvent) {
  const warm = d.warm;
  if (!warm) return `<div class="skeleton">warm source unavailable</div>`;
  const h = warm.health || {};
  const capture = run ? run.point.capture_ms : pointEvent ? pointEvent.ms : null;
  return `
    <div class="src-kicker"><span>WARM SOURCE</span><span class="src-orb"></span></div>
    <div class="src-name" title="${esc(warm.machine_id)}">${esc(warm.name || shortId(warm.machine_id))}</div>
    <div class="src-rows">
      <div><span>address</span><b>${esc(warm.address)}</b></div>
      <div><span>dataset</span><b>${h.data_bytes ? `${Math.round(h.data_bytes / (1024 * 1024))} MiB` : '—'}</b></div>
      <div><span>marker</span><b>${esc(h.memory_marker || '—')}</b></div>
      <div><span>boot nonce</span><b>${esc(h.boot_nonce || '—')}</b></div>
      <div><span>point capture</span><b>${capture != null ? fmt(capture) : '—'}</b></div>
    </div>`;
}

function workerCardHTML(rec, warmMarker, runId) {
  const ok = !rec.error;
  const results = rec.results || [];
  const shown = results
    .slice(0, 3)
    .map(
      (r) =>
        `<span class="chip hex" title="${esc(r.value)}">${esc(String(r.value).slice(0, 8))}</span>`
    )
    .join('');
  const extra = results.length > 3 ? `<span class="chip">+${results.length - 3}</span>` : '';
  const markerOk = rec.marker === warmMarker;
  const pending = rec.descendant_point && state.pendingPoints.has(rec.descendant_point);
  const fork = rec.descendant_point
    ? `<button type="button" class="fork-btn" data-fork="${esc(rec.descendant_point)}" data-origin="run ${esc(runId || '')} · replica ${rec.worker}" ${pending ? 'disabled' : ''}>${pending ? '⇥ hatching child…' : '⇥ Fork descendant'}</button>`
    : '';
  const healed = rec.recovered
    ? `<span class="chip pink" title="First clone was killed after boot; this one was re-forked from the same Point">♻ healed from injected loss · ${rec.attempts} attempts</span>`
    : '';
  return `<div class="worker-card ${ok ? 'is-done' : 'is-error'} ${rec.recovered ? 'has-recovery' : ''}" style="animation-delay:${(rec.worker || 0) * 35}ms">
    <div class="wc-head">
      <span class="wc-idx">REPLICA ${rec.worker}</span>
      <span class="wc-state">${ok ? (rec.recovered ? 'healed' : 'done') : 'error'}</span>
    </div>
    <div class="wc-machine" title="${esc(rec.machine_id || '')}">${ok ? esc(rec.machine_id || '') : esc(rec.error || 'failed')}</div>
    <div class="wc-stats">
      <div class="wc-stat"><span>ready</span><b>${fmt(rec.ready_ms)}</b></div>
      <div class="wc-stat"><span>compute</span><b>${fmt(rec.run_ms)}</b></div>
    </div>
    <div class="wc-items">
      <span class="chip ${markerOk ? 'ok' : ''}">marker ${markerOk ? '✓' : '✗'} ${esc(rec.marker || '')}</span>
      ${rec.descendant_point ? `<span class="chip ok" title="${esc(rec.descendant_point)}">⤷ ${esc(shortId(rec.descendant_point, 12))}</span>` : ''}
      ${healed}
      ${results.length ? shown + extra : ''}
    </div>
    ${fork}
  </div>`;
}

function workerCardPendingHTML(index, event) {
  if (!event) {
    return `<div class="worker-card is-pending">
      <div class="wc-head"><span class="wc-idx">REPLICA ${index}</span><span class="wc-state">pending</span></div>
      <div class="wc-machine">booting from Point…</div>
      <div class="wc-wait">waiting for a machine + address…</div>
    </div>`;
  }
  if (event.event === 'worker_error') {
    return `<div class="worker-card is-error">
      <div class="wc-head"><span class="wc-idx">REPLICA ${index}</span><span class="wc-state">error</span></div>
      <div class="wc-machine">${esc(event.error || 'failed')}</div>
    </div>`;
  }
  if (event.event === 'worker_lost') {
    return `<div class="worker-card is-pending">
      <div class="wc-head"><span class="wc-idx">REPLICA ${index}</span><span class="wc-state" style="color:var(--pink)">lost</span></div>
      <div class="wc-machine">clone killed after boot</div>
      <div class="wc-wait">controller re-forks it from the same Point…</div>
    </div>`;
  }
  if (event.event === 'worker_retry') {
    return `<div class="worker-card is-pending">
      <div class="wc-head"><span class="wc-idx">REPLICA ${index}</span><span class="wc-state" style="color:var(--pink)">re-forking</span></div>
      <div class="wc-machine">attempt ${event.next_attempt || 2} from the same Point</div>
      <div class="wc-wait">${esc(event.why || 'retrying')}</div>
    </div>`;
  }
  const done = event.event === 'worker_done';
  return `<div class="worker-card is-done">
    <div class="wc-head"><span class="wc-idx">REPLICA ${index}</span><span class="wc-state">${done ? 'done' : 'computing'}</span></div>
    <div class="wc-machine">${event.address ? esc(event.address) : 'address assigned'}</div>
    <div class="wc-stats">
      <div class="wc-stat"><span>ready</span><b>${fmt(event.ready_ms)}</b></div>
      <div class="wc-stat"><span>compute</span><b>${done ? fmt(event.run_ms) : '…'}</b></div>
    </div>
    <div class="wc-items">
      <span class="chip ${done ? 'ok' : ''}">${done ? `${event.items} items` : 'running slice'}</span>
      ${event.descendant ? `<span class="chip ok" title="${esc(event.descendant)}">⤷ ${esc(shortId(event.descendant, 12))}</span>` : ''}
      ${event.recovered ? `<span class="chip pink">♻ recovered on attempt ${event.attempt || 2}</span>` : ''}
    </div>
  </div>`;
}

function renderScene(d) {
  const run = d.busy ? null : selectedRun(d);
  const events = d.events || [];
  const byWorker = {};
  let pointEvent = null;
  if (d.busy) {
    for (const event of events) {
      if (event.event === 'point_ready') pointEvent = event;
      if (event.event && event.event.startsWith('worker_')) {
        byWorker[event.worker] = { ...(byWorker[event.worker] || {}), ...event };
      }
    }
  }
  setHTML($('sourceCard'), sourceCardHTML(d, run, pointEvent));

  let cards = [];
  if (d.busy) {
    const total = d.active ? d.active.workers : state.workers;
    for (let i = 0; i < total; i++) cards.push(workerCardPendingHTML(i, byWorker[i]));
  } else if (run) {
    const warmMarker = (run.warm && run.warm.health && run.warm.health.memory_marker) || '';
    cards = run.per_worker.map((rec) => workerCardHTML(rec, warmMarker, run.run_id));
  } else {
    cards = [`<div class="empty">No run yet — press “Fork &amp; map” to create one.</div>`];
  }
  setHTML($('workers'), cards.join(''));

  const title = $('sceneTitle');
  const meta = $('sceneMeta');
  if (d.busy) {
    const ready = Object.values(byWorker).filter((e) => e.ready_ms != null).length;
    const total = d.active ? d.active.workers : state.workers;
    title.textContent = 'Forking live…';
    meta.innerHTML = `${ready}/${total} clones ready · ${d.active ? d.active.items : state.items} items`;
  } else if (run) {
    title.textContent = 'One warm source → forked realities';
    meta.innerHTML = `run <b>${esc(run.run_id)}</b> · ${run.workers} clones · ${run.items} items`;
  } else {
    title.textContent = 'One warm source → forked realities';
    meta.textContent = 'waiting for first run';
  }
  requestAnimationFrame(drawWires);
}

function renderTimeline(d) {
  const run = d.busy ? null : selectedRun(d);
  const tiles = [];
  if (d.busy) {
    const events = d.events || [];
    const point = events.find((e) => e.event === 'point_ready');
    const ready = events.filter((e) => e.event === 'worker_ready').length;
    const done = events.filter((e) => e.event === 'worker_done').length;
    const total = d.active ? d.active.workers : state.workers;
    const elapsed = d.active ? Date.now() - d.active.started_unix * 1000 : null;
    tiles.push(['POINT CAPTURE', point ? fmt(point.ms) : '…', false]);
    tiles.push(['CLONES READY', `${ready}/${total}`, false]);
    tiles.push(['COMPUTE DONE', `${done}/${total}`, false]);
    tiles.push(['WALL', elapsed != null ? fmt(elapsed) : '…', false]);
    tiles.push(['VERIFIED', 'pending', false]);
  } else if (run) {
    const t = run.timings || {};
    const v = run.verification || {};
    tiles.push(['POINT CAPTURE', fmt(run.point.capture_ms), false]);
    tiles.push(['CLONE READY · p50', t.ready_ms ? fmt(t.ready_ms.median) : '—', false]);
    tiles.push(['COMPUTE · p50', t.run_ms ? fmt(t.run_ms.median) : '—', false]);
    tiles.push(['WALL', fmt(run.wall_ms), true]);
    tiles.push(['VERIFIED', `${v.passed || 0}/${v.checked || 0}`, !!(v.ok)]);
  } else {
    for (const k of ['POINT CAPTURE', 'CLONE READY · p50', 'COMPUTE · p50', 'WALL', 'VERIFIED'])
      tiles.push([k, '—', false]);
  }
  setHTML(
    $('timeline'),
    tiles
      .map(
        ([k, v, accent]) =>
          `<div class="tl-tile ${accent ? 'accent' : ''}"><div class="k">${k}</div><div class="v">${esc(v)}</div></div>`
      )
      .join('')
  );
}

function renderProof(d) {
  const body = $('proofBody');
  if (d.busy) {
    setHTML(body, `<div class="empty">The inheritance proofs are checked the moment the last clone answers.</div>`);
    return;
  }
  const run = selectedRun(d);
  if (!run) {
    setHTML(body, `<div class="empty">No run selected yet.</div>`);
    return;
  }
  const p = run.proof || {};
  const v = run.verification || {};
  const checks = [
    [
      !!p.markers_match,
      `Every clone reports the same <b>memory marker</b> — <code>${esc(p.marker || '—')}</code>`,
    ],
    [
      !!p.boot_nonces_match,
      `Same <b>boot nonce</b> — the original warm process resumed, not a fresh one — <code>${esc(p.boot_nonce || '—')}</code>`,
    ],
    [
      !!p.warm_key_absent,
      `<code>/app/warm.key</code> is <b>absent</b> in every clone; its secret survived only in memory`,
    ],
    [
      !!p.descendant_points,
      `Every clone left a <b>descendant Point</b> — the result is also a live, forkable state`,
    ],
    [
      !!v.ok,
      `<b>${v.passed ?? 0}/${v.checked ?? 0}</b> slice results match an <b>independent oracle</b>`,
    ],
  ];
  if (p.fault_injection) {
    const fi = p.fault_injection;
    checks.push([
      !!(fi.triggered && fi.recovered),
      `Replica ${fi.worker} was <b>killed after boot</b>; controller re-forked it from the same Point — recovered in ${fi.recover_attempts ?? '?'} attempts`,
    ]);
  }
  if (p.all_workers_ok === false) {
    checks.push([false, `Some clones failed — inspect replica cards and the error banner.`]);
  }
  let html = checks
    .map(
      ([ok, text]) =>
        `<div class="check ${ok ? 'ok' : 'bad'}"><span class="ic">${ok ? '✓' : '✗'}</span><span class="tx">${text}</span></div>`
    )
    .join('');
  const dataMb = p.data_bytes ? Math.round(p.data_bytes / (1024 * 1024)) : null;
  if (dataMb) {
    html += `<div class="check ok"><span class="ic">i</span><span class="tx">Warm dataset: <b>${dataMb} MiB</b> in RAM · <code>sha256 ${esc(shortId(p.data_sha256, 24))}</code></span></div>`;
  }
  if (v.mismatches && v.mismatches.length) {
    html += `<div class="check bad"><span class="ic">!</span><span class="tx">First mismatch: <code>${esc(JSON.stringify(v.mismatches[0]))}</code></span></div>`;
  }
  setHTML(body, html);
}

function renderBaseline(d) {
  const body = $('baselineBody');
  const baseline = d.baseline;
  if (!baseline) {
    setHTML(
      body,
      `<div class="empty">No cold baseline recorded yet. Run <code>demo/cold_baseline.py</code> on the controller to compare a fresh OCI worker against a warm clone.</div>`
    );
    return;
  }
  const run = d.busy ? null : selectedRun(d);
  const warmReady = run && run.timings && run.timings.ready_ms ? run.timings.ready_ms.median : null;
  const coldReady = baseline.median_ready_ms;
  const max = Math.max(coldReady || 0, warmReady || 0, 1);
  const rows = [];
  rows.push({
    label: 'Cold worker · fresh VM + dataset rebuilt',
    value: coldReady,
    cls: 'cold',
  });
  rows.push({
    label: 'Warm clone · from one Point',
    value: warmReady,
    cls: 'warm',
  });
  const bars = rows
    .map(
      (r) => `<div class="bar-row">
        <div class="bar-label"><span>${r.label}</span><b>${fmt(r.value)}</b></div>
        <div class="bar-track"><div class="bar-fill ${r.cls}" style="width:${r.value ? Math.max(2, (r.value / max) * 100).toFixed(1) : 0}%"></div></div>
      </div>`
    )
    .join('');
  const warmGen = (baseline.records || [])
    .map((r) => r.warm_seconds)
    .filter((x) => typeof x === 'number');
  const gen = warmGen.length ? warmGen.sort((a, b) => a - b)[Math.floor(warmGen.length / 2)] : null;
  const note = `Cold = ${baseline.workers} fresh 256 MiB OCI machines uploading the same agent and rebuilding the 128 MiB dataset${gen ? ` (dataset alone ≈ ${gen.toFixed(1)} s)` : ''}. Warm = a clone started from the captured Point; the warm process is already running. Measured in this nested lab.`;
  setHTML(body, bars + `<div class="baseline-note">${esc(note)}</div>`);
}

function renderLineage(d) {
  const body = $('lineageBody');
  const nodes = d.lineage || [];
  const pending = new Set([...(d.lineage_pending || []), ...state.pendingPoints]);
  const hint = $('lineageHint');
  if (hint) {
    hint.textContent = nodes.length
      ? `${nodes.length} descendant ${nodes.length === 1 ? 'universe' : 'universes'} hatched · every one keeps the same memory marker`
      : 'Every replica can birth a child universe from its descendant Point.';
  }
  if (!nodes.length) {
    setHTML(
      body,
      `<div class="lineage-empty empty">No descendants forked yet. Run a fork map, then press “⇥ Fork descendant” on any replica card to hatch a child universe — and fork that child again to grow the lineage.</div>`
    );
    return;
  }
  const html = nodes
    .map((node) => {
      const g = Math.min(node.generation || 1, 4);
      const busy = node.child_point && pending.has(node.child_point);
      const ok = !node.error;
      const markerOk = node.marker_ok !== false;
      return `<div class="lineage-card gen-${g}">
        <div class="lin-head">
          <span class="lin-gen">GEN ${node.generation || 1}</span>
          <span class="${ok ? 'lin-ok' : ''}" style="${ok ? '' : 'color:var(--red)'}">${ok ? (node.verified === false ? 'mismatch' : '✓ inherited') : 'error'}</span>
        </div>
        <div class="lin-origin" title="${esc(node.origin || '')}">${esc(node.origin || 'descendant')} → ${esc(shortId(node.parent_point, 14))}</div>
        ${
          ok
            ? `<div class="lin-row"><span>marker</span><b>${esc(node.marker || '—')} ${markerOk ? '✓' : '✗'}</b></div>
               ${node.item != null ? `<div class="lin-row"><span>item #${esc(node.item)}</span><b title="${esc(node.value || '')}">${esc(String(node.value || '').slice(0, 12))}… ${node.verified ? '✓' : ''}</b></div>` : ''}
               <div class="lin-row"><span>ready</span><b>${fmt(node.ready_ms)}</b></div>
               <div class="lin-row"><span>child Point</span><b title="${esc(node.child_point || '')}">${esc(shortId(node.child_point || '—', 12))}</b></div>
               ${
                 node.child_point
                   ? `<button type="button" class="fork-btn" data-fork="${esc(node.child_point)}" data-origin="gen ${node.generation || 1} · ${esc(shortId(node.id || '', 10))}" ${busy || state.data?.busy ? 'disabled' : ''}>${busy ? '⇥ hatching next generation…' : '⇥ Fork again → GEN ' + ((node.generation || 1) + 1)}</button>`
                   : ''
               }`
            : `<div class="lin-row"><span>error</span><b style="color:var(--red)">${esc(node.error)}</b></div>`
        }
      </div>`;
    })
    .join('');
  setHTML(body, html);
}


const FUSION_TABS = [
  ["ledger", "FORKBANK"],
  ["sql", "SQL"],
  ["sqlite", "SQLITE"],
  ["sqlitemerge", "SQLITE MERGE"],
  ["hot", "HOT FORK"],
  ["whatif", "WHAT-IF"],
  ["cluster", "CLUSTER SQL"],
  ["evolve", "EVOLVE"],
  ["clusterfork", "CLUSTER FORK"],
  ["realmeiosis", "REAL MEIOSIS"],
  ["precog", "PRECOG"],
  ["sentinel", "SENTINEL"],
  ["genetic", "GENETIC"],
  ["meiosis", "MEIOSIS"],
  ["sigkill", "SIGKILL"],
  ["karyogamy", "KARYOGAMY"],
  ["plasmogamy", "PLASMOGAMY"],
  ["syngamy", "SYNGAMY"],
  ["quorum", "QUORUM"],
  ["bft", "BFT"],
  ["bftx", "BFT XHOST"],
  ["bftproto", "BFT PROTO"],
];

function fusionBadge(ok) {
  return `<span class="verified-pill ${ok ? '' : 'bad'}">${ok ? 'verified' : 'check'}</span>`;
}

function fusionStats(items) {
  return `<div class="fusion-summary">${items.map(([k, v]) =>
    `<div class="fusion-stat"><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join('')}</div>`;
}

function renderFusionRun(key, entry) {
  if (!entry || !entry.data) return `<div class="empty">No evidence for ${esc(key)} yet.</div>`;
  const d = entry.data;
  const head = `<div class="fusion-row">${fusionBadge(!!entry.ok)}<span class="fusion-note">${esc(d.kind || key)} · ${entry.ok ? 'all checks passed' : 'problems: ' + esc((entry.problems || []).join('; '))}</span></div>`;
  if (key === "ledger") {
    const balances = d.readback?.balances || {};
    const rows = [];
    for (const node of Object.keys(balances)) {
      for (const [cell, v] of Object.entries(balances[node] || {})) {
        rows.push(`<tr><td>node ${esc(node)}</td><td>cell ${esc(cell)}</td><td>${esc(v.balance)}</td><td>${esc(v.expected)}</td><td>${v.ok && v.hash_ok ? '✓' : '✗'}</td></tr>`);
      }
    }
    return `${head}${fusionStats([
      ["cluster state", (d.state.cluster_bytes / 1024 / 1024).toFixed(1) + " MiB"],
      ["bytes moved", d.bytes.total_b64_bytes + " (" + (d.bytes.ratio * 100).toFixed(2) + "%)"],
      ["invariant", d.invariant.conserved ? "conserved " + d.invariant.initial_total : "BROKEN"],
      ["versions", d.versions.map(v => "V" + v.version + " " + shortId(v.nodes.a.point_id, 10)).join(" → ")],
    ])}
    <table class="fusion-table"><thead><tr><th>node</th><th>account</th><th>balance</th><th>oracle</th><th>ok?</th></tr></thead><tbody>${rows.join('')}</tbody></table>
    <div class="fusion-note">Conflicts: ${(d.conflicts || []).map(c => esc(c.txn) + " (" + (c.reasons || []).map(r => esc(r.node) + ":" + esc(r.cells.join(",")) + " " + esc(r.kind)).join(" & ") + ")").join("; ") || "none"}. Every version committed through KARYOGAMY 2PC; final V3 probed: ${Object.entries(d.probe || {}).map(([n, p]) => n + " " + (p.digest_ok ? "✓" : "✗")).join(" ")}.</div>`;
  }
  if (key === "realmeiosis") {
    const st = d.state || {};
    const mg = d.merge || {};
    const ch = d.child || {};
    const sc = d.semantic_conflict || {};
    const img = mg.images || {};
    const rows = (mg.touched || []).map(id => {
      const dec = (mg.decisions || []).filter(x => String(x.key) === String(id));
      const b = (img.base || {})[id], l = (img.left || {})[id], r = (img.right || {})[id];
      const cell = (x) => x ? `${x.balance} · ${x.tier}` : '—';
      return `<tr><td>${esc(id)}</td><td>${esc(cell(b))}</td><td>${esc(cell(l))}</td><td>${esc(cell(r))}</td><td>${dec.map(x => esc(x.column) + ': ' + esc(x.kind) + ' → ' + esc(x.merged)).join('<br>')}</td></tr>`;
    }).join('');
    const crash = (d.crash || []).map(c => `<tr><td>${esc(c.name)}</td><td>signal ${esc(c.commit_child?.signal)}</td><td>${esc((c.intent_before_recovery || {}).status || '—')}</td><td>${esc(c.recovery_result?.outcome)}</td><td>${esc(c.head_before)} → ${esc(c.head_after?.head)}</td></tr>`).join('');
    const rej = (sc.commit || {}).rejected || {};
    return `${head}${fusionStats([
      ["engine", "SQLite cluster · 2 replicas"],
      ["SQLite", st.sqlite_version || "—"],
      ["schema", "balance (additive) · tier (opaque)"],
      ["parents", "V1 (branch A) + V2 (branch B) over ancestor V0"],
      ["conflicts", (mg.conflicts || []).map(c => "account " + c.key + " " + c.column + ": " + c.kind).join(" · ") || "none"],
      ["child", "V" + ch.version + " · parents " + JSON.stringify(ch.parents || []) + " · by " + ch.committed_by],
      ["probes V3", ["a", "b"].map(n => n + " " + (d.probes?.[n]?.digest_ok && d.probes?.[n]?.integrity_ok && d.probes?.[n]?.marker_ok ? "✓" : "✗")).join(" ")],
      ["semantic conflict", sc.commit ? sc.commit.outcome + " (CHECK constraint)" : "—"],
      ["registry", "signed " + d.registry?.majority + "-of-4 · " + (d.registry?.byzantine_calls?.get ?? 0) + " lies ignored"],
      ["elapsed", fmt(d.elapsed_ms)],
    ])}
    <table class="fusion-table"><thead><tr><th>account</th><th>base · V0</th><th>left · branch A</th><th>right · branch B</th><th>three-way decision → merged</th></tr></thead><tbody>${rows}</tbody></table>
    <table class="fusion-table" style="margin-top:8px"><thead><tr><th>controller crash</th><th>commit process</th><th>intent</th><th>recovery (separate process)</th><th>head</th></tr></thead><tbody>${crash}</tbody></table>
    <div class="fusion-note">Values are read from three live worlds (forks of V0, V1 and V2) and merged by <code>mitosis.meiosis.merge3</code>: account 5's two balance changes commute and compose (${esc(img.base?.["5"]?.balance)} → ${esc(img.left?.["5"]?.balance)} and ${esc(img.right?.["5"]?.balance)} → ${esc(mg.decisions?.find(x => x.key === "5" && x.column === "balance")?.merged)}); its two tier decisions cannot, so the policy picks the fraud hold. The merged image equals the serial oracle, and the child is born by a compare-and-swap patch on a fresh fork of the ancestor, committed through KARYOGAMY 2PC. Then the case a text merge cannot express: branch C leaves ${esc(sc.balances_20?.valid_alone?.C)} and branch D leaves ${esc(sc.balances_20?.valid_alone?.D)} on account ${esc("20")}, both valid alone; composed they give ${esc(sc.balances_20?.composed ?? sc.merged_balance_20)} and SQLite's own <code>${esc(rej.error || "CHECK constraint")}</code> vetoes the child. Head stays ${esc(sc.head_before)}; nothing is published.</div>`;
  }
  if (key === "precog") {
    const runs = d.runs || {};
    const med = (x) => (x && x.median !== undefined) ? x.median + " ms" : "—";
    const rowFor = (name) => {
      const r = runs[name] || {}, s = r.summary || {};
      return `<tr><td>${esc(name)}</td><td>${esc(s.hits)} / ${esc(s.steps)} (${((s.hit_rate || 0) * 100).toFixed(0)} %)</td><td>${esc(med(s.served_ms_on_hit))}</td><td>${esc(med(s.served_ms_on_miss))}</td><td>${esc(med(s.batch_execution_ms))}</td><td>${esc(s.longest_promoted_chain)}</td><td>${esc(s.universes_discarded)}</td><td>${esc(med(s.speculation_ms))}</td></tr>`;
    };
    const strip = (name) => (runs[name]?.steps || []).map(st =>
      `<span class="pre-step ${st.hit ? 'hit' : 'miss'}" title="step ${st.step}: request ${st.req} · predicted [${(st.predicted || []).join(', ')}] · ${st.hit ? 'already answered: served in ' + st.served_ms + ' ms (the batch took ' + st.batch_ms + ' ms inside its own universe)' : 'executed on the primary in ' + st.served_ms + ' ms'}">${st.hit ? '✓' : '·'}</span>`).join('');
    const sk = runs.skewed?.summary || {}, un = runs.uniform?.summary || {};
    return `${head}${fusionStats([
      ["what", "answers before it is asked"],
      ["skewed stream", sk.hits + " / " + sk.steps + " requests predicted · served in " + med(sk.served_ms_on_hit) + " instead of " + med(sk.served_ms_on_miss)],
      ["control stream", un.hits + " / " + un.steps + " predicted (uniform)"],
      ["one request", (d.state?.transfers_per_batch || 0).toLocaleString() + " SQLite transfers · median " + med(sk.batch_execution_ms)],
      ["longest promoted chain", sk.longest_promoted_chain + " universes in a row"],
      ["discarded", (sk.universes_discarded || 0) + " universes · no rollback"],
      ["price", med(sk.speculation_ms) + " background / request"],
      ["elapsed", fmt(d.elapsed_ms)],
    ])}
    <table class="fusion-table"><thead><tr><th>request stream</th><th>predicted</th><th>served on a hit</th><th>served on a miss</th><th>batch execution</th><th>longest chain</th><th>discarded</th><th>speculation</th></tr></thead><tbody>${rowFor("skewed")}${rowFor("uniform")}</tbody></table>
    <div class="fusion-note">Skewed stream, one box per request (✓ = the future had already happened in a forked universe):<div class="pre-steps">${strip("skewed")}</div></div>
    <div class="fusion-note">Before each request arrives the live service is captured as a Virtax Point and forked into one universe per prediction; each universe <em>executes</em> its predicted batch — writes included. A universe that guessed right is promoted to primary (its state is the post-request state), the rest are discarded with no compensation log. Every step is checked against a sequential oracle, so a hit is indistinguishable from having run the request in order. Traces come from fixed seeds and the predictor only sees past requests; speculation pays only when idle time covers fork + execution (${esc(sk.ready_within_ms ? Object.entries(sk.ready_within_ms).map(([ms, n]) => n + " within " + ms + " ms").join(", ") : "")}).</div>`;
  }
  if (key === "sentinel") {
    const g = d.guard || {}, s = g.summary || {}, a = d.audit || {}, b = d.bisect || {}, bl = d.blame || {}, h = d.heal || {}, c = d.control || {};
    const med = (x) => (x && x.median !== undefined) ? x.median + " ms" : "—";
    const quiet = c.if_crashes_were_patched_out || {};
    const deployed = c.as_deployed || {};
    const strip = (g.steps || []).map(st => {
      const cls = st.outcome === "promoted" ? "hit" : st.why === "crashed" ? "bad" : "warn";
      const mark = st.outcome === "promoted" ? "✓" : st.why === "crashed" ? "✕" : "!";
      const why = st.outcome === "promoted" ? "promoted: the future became reality"
        : st.why === "crashed" ? "the future died: the process never answered, the universe was destroyed, reality untouched"
        : "rejected: " + ((st.verdict || {}).reasons || []).join("; ") + "; universe destroyed, reality untouched";
      return `<span class="pre-step ${cls}" title="request ${st.req} (${st.kind}): ${why}">${mark}</span>`;
    }).join("");
    const rejected = (g.steps || []).filter(st => st.outcome !== "promoted").map(st =>
      `<tr><td>#${esc(st.req)}</td><td>${esc(st.kind)}</td><td>${st.why === "crashed" ? "died — " + esc(st.error) : "answered — total " + esc(st.future?.total) + ", stores " + (st.future?.stores_consistent ? "agree" : "disagree") + ", integrity " + esc(st.future?.integrity)}</td><td>${st.why === "crashed" ? "destroyed (no answer)" : "destroyed (" + esc(((st.verdict || {}).reasons || []).join("; ")) + ")"}</td><td>${st.reality_untouched ? "unchanged" : "CHANGED"}</td></tr>`).join("");
    const probes = (b.probes || []).map(p =>
      `<tr><td>${esc(p.lo)}–${esc(p.hi)}</td><td>${esc(p.mid)}</td><td>${p.bad ? "below the floor" : "healthy"}</td><td>${p.bad ? esc(p.lo) + "–" + esc(p.mid) : esc(p.mid + 1) + "–" + esc(p.hi)}</td></tr>`).join("");
    const rows = (bl.rows || []).map(r =>
      `<tr><td>${esc(r.account)}</td><td>${esc(r.before)}</td><td>${esc(r.after)}</td><td>${r.delta > 0 ? "+" : ""}${esc(r.delta)}</td></tr>`).join("");
    return `${head}${fusionStats([
      ["what", "runs every request in the future first — then finds and undoes what slipped through"],
      ["requests guarded", s.requests + " · " + s.promoted + " promoted · " + s.commits + " commits (one Point per promotion)"],
      ["futures destroyed", (s.discarded_crashed || 0) + " crashed + " + (s.discarded_corrupt || 0) + " corrupt · reality untouched each time: " + (s.discards_left_reality_untouched ? "yes" : "NO")],
      ["reality", s.reality_equals_oracle ? "equals the sequential oracle at every step" : "MISMATCH"],
      ["price of guarding", med(s.guard_ms) + " per request (" + med(s.ready_ms) + " of it is the fork; the request itself runs in " + med(s.future_ms) + ")"],
      ["audit at HEAD", a.passed ? "passed" : (a.reasons || []).join("; ")],
      ["bisect", (b.probes || []).length + " probes over " + esc(b.commits) + " commits → request #" + esc(b.culprit) + " (up to " + esc(b.linear_scan_would_need_up_to) + " forks for a linear scan)"],
      ["heal", h.equals_oracle && h.passes_audit ? "history rewritten without #" + esc(h.skipped) + " · min balance " + esc(h.state?.min_balance) + " · " + ((h.heal_ms || 0) / 1000).toFixed(1) + " s" : "FAILED"],
      ["unprotected", deployed.died === false ? "survived the trace" : "died at request #" + esc(deployed.request) + " · with crashes patched out: " + esc(quiet.minted) + " minted and an account at " + esc(quiet.min_balance) + " while every store agreed"],
      ["elapsed", fmt(d.elapsed_ms)],
    ])}
    <table class="fusion-table"><thead><tr><th>request</th><th>kind</th><th>what the future did</th><th>verdict</th><th>reality after</th></tr></thead><tbody>${rejected}</tbody></table>
    <div class="fusion-note">One box per request (✓ promoted · ✕ the future died · ! rejected):<div class="pre-steps">${strip}</div></div>
    <table class="fusion-table" style="margin-top:8px"><thead><tr><th>commits in range</th><th>probe</th><th>verdict</th><th>new range</th></tr></thead><tbody>${probes}</tbody></table>
    <table class="fusion-table" style="margin-top:8px"><thead><tr><th>blame: account</th><th>before request ${esc(bl.culprit)}</th><th>after</th><th>delta</th></tr></thead><tbody>${rows}</tbody></table>
    <div class="fusion-note">The service writes to a file, a counter in memory and SQLite in a fixed order and cannot roll back. Before reality runs a request, MITOSIS captures it as a Point and runs the request in one forked universe; only a future that answers and passes every check (${esc((d.state?.guard_checks || []).join(" · "))}) is promoted, so a failed write only ever happened inside a machine that no longer exists. Every promotion leaves a Point, so the service has a commit history. A rule the guard did not know about — ${esc(d.state?.audit_rule_added_later)} — fails at HEAD (${esc(a.min_balance)}). MITOSIS forks the middle commit and halves the range each time, shows the exact rows the culprit changed, then forks the last good commit and replays the rest of the history without it: the result equals the sequential oracle and passes the audit.</div>`;
  }
  if (key === "genetic") {
    const s = d.summary || {}, sw = d.offline_sweep || {}, inds = d.individuals || [];
    const byId = Object.fromEntries(inds.map(x => [x.id, x]));
    const lineage = [];
    for (let x = byId[(s.champion || {}).id]; x && lineage.length < 12; x = byId[(x.parents || [])[0]]) lineage.push(x);
    const randomBest = (s.random_search_best || {}).fitness;
    const pct = s.champion && randomBest ? ((s.champion.fitness / randomBest - 1) * 100).toFixed(1) + " %" : "—";
    const vetoed = (by) => inds.filter(x => (x.live || {}).vetoed_by === by).length;
    const gens = (s.per_generation || []).map(g =>
      `<tr><td>${esc(g.generation)}${g.generation === 1 ? " (founders)" : ""}</td><td>${esc(g.viable)} / ${esc(s.population)}</td><td>${esc(g.best_fitness)}</td><td>${g.best_fitness > randomBest ? "✓ above random search" : "below random search"}</td></tr>`).join("");
    const lineageRows = lineage.map(x =>
      `<tr><td>${esc(x.generation)}</td><td>#${esc(x.id)} · ${esc(x.kind)}</td><td>${esc(x.fitness)}</td><td>${x.kind === "child" ? (x.inherited_from_a || []).map(m => m ? "A" : "B").join(" ") : "— (random genome)"}</td><td>${x.kind === "child" ? esc(x.mutation.kind) + " at locus " + esc(x.mutation.locus) : "—"}</td></tr>`).join("");
    return `${head}${fusionStats([
      ["what", "a genetic search whose every individual is a running machine"],
      ["champion", s.champion ? esc(s.champion.fitness) + " fees · individual #" + esc(s.champion.id) + " · generation " + esc(s.champion.generation) : "—"],
      ["random search", randomBest + " fees at the same budget of " + esc((s.evaluated || {}).baseline) + " machines"],
      ["result", s.evolved_beats_random ? "evolution ahead by " + esc(pct) : (s.evolved_beats_random === false ? "random search ahead" : "—")],
      ["first → last generation", esc((s.fitness_by_generation || [])[0]) + " → " + esc((s.fitness_by_generation || []).slice(-1)[0])],
      ["lethal", vetoed("SQLite CHECK constraint") + " refused by SQLite's CHECK · " + vetoed("solvency floor") + " refused by the floor"],
      ["born from a merge", esc(s.crossover_births) + " children · " + esc(s.delta_composed_cells) + " cells composed by merge3"],
      ["organisms", esc(s.organisms) + " machines · ready in " + ((s.organism_ready_ms || {}).median != null ? s.organism_ready_ms.median + " ms" : "—")],
      ["offline sweep", sw.evolved_wins + " of " + sw.seeds + " other seeds: evolution ahead (median +" + esc(sw.median_margin) + ")"],
      ["elapsed", fmt(d.elapsed_ms)],
    ])}
    <table class="fusion-table"><thead><tr><th>generation</th><th>viable</th><th>best fitness (fees)</th><th>vs random search (${esc(randomBest)})</th></tr></thead><tbody>${gens}</tbody></table>
    <table class="fusion-table" style="margin-top:8px"><thead><tr><th>gen</th><th>ancestors of the champion</th><th>fitness</th><th>loci inherited from A / B</th><th>mutation</th></tr></thead><tbody>${lineageRows}</tbody></table>
    <div class="fusion-note">Every individual is a machine forked from one ancestor Point that holds the same SQLite ledger. A gene moves money between two of the ${esc((d.state || {}).gene_accounts)} most active accounts and pays a fee to the house; fitness is the house balance, read with a real query. Random search: ${esc((s.evaluated || {}).baseline)} random genomes, each expressed in its own fork. Evolution: ${esc(s.population)} founders, then ${esc((s.generations || 1) - 1)} generations of ${esc(s.population)} children. A child inherits each locus from one of the two fittest parents — a gamete is the parent's <em>live</em> image minus the genes not inherited — is born from a three-way merge of two gametes and a compare-and-swap patch on a fork of the ancestor, and carries one mutation expressed as guarded SQL. An impossible mutant is refused by SQLite's own <code>CHECK(balance &gt;= 0)</code>, an insolvent one by the floor. Both arms used the same budget and the same machines; the seed was fixed before the run, and the offline verifier replays every genome, mask, mutation and verdict from it.</div>`;
  }
  if (key === "meiosis") {
    return `${head}${fusionStats([
      ["parents", "V" + d.branches["tx-a"].version + " (tx-a) + V" + d.branches["tx-b"].version + " (tx-b)"],
      ["child", "V3 · parents " + JSON.stringify(d.merge.child_commit.parents)],
      ["conflict", (d.merge.conflicts || []).map(c => c.node + ":" + c.cell + " → " + c.resolution).join(", ") || "none"],
      ["bytes moved", d.bytes.total_b64_bytes + " (" + (d.bytes.ratio * 100).toFixed(2) + "%)"],
      ["probe V3", Object.entries(d.probe || {}).map(([n, p]) => n + " " + (p.digest_ok ? "✓" : "✗")).join(" ")],
    ])}
    <div class="fusion-note">Decisions node a: ${(d.merge.decisions.a || []).map(x => "cell " + x.cell + "=" + x.choice).join(", ")} · node b: ${(d.merge.decisions.b || []).map(x => "cell " + x.cell + "=" + x.choice).join(", ")}.</div>`;
  }
  if (key === "sigkill" || key === "karyogamy") {
    const rows = (d.scenarios || []).map(s => {
      const child = s.commit_child ? `rc ${s.commit_child.returncode} / signal ${s.commit_child.signal}` : esc(s.failpoint);
      return `<tr><td>${esc(s.name)}</td><td>${child}</td><td>${esc((s.intent_before_recovery || {}).status || "—")}</td><td>${esc(s.recovery ? s.recovery.outcome : (s.recovery_result || {}).outcome)}</td><td>${esc(s.head_after ? s.head_after.head : "")}</td></tr>`;
    }).join('');
    const probes = d.probes || {};
    const probeRow = Object.entries(probes).map(([v, p]) => v + ": " + Object.entries(p).map(([n, x]) => n + " " + (x.digest_ok ? "✓" : "✗")).join(" ")).join(" · ");
    return `${head}${fusionStats([
      ["kind", key === "sigkill" ? "real SIGKILL + separate recovery process" : "staged Points + durable intent + in-process failpoints"],
      ["head", String(d.ledger_final ? d.ledger_final.head : (d.ledger_versions?.head ?? "—"))],
      ["probes", probeRow || "—"],
      ["elapsed", fmt(d.elapsed_ms)],
    ])}
    <table class="fusion-table"><thead><tr><th>scenario</th><th>child</th><th>intent</th><th>recovery</th><th>head</th></tr></thead><tbody>${rows}</tbody></table>
    <div class="fusion-note">Crash outcomes: rolled-back means the partial staged Point was deleted; rolled-forward publishes both staged Points; already-committed is idempotent. No partial version is visible at any point.</div>`;
  }
  if (key === "plasmogamy") {
    return `${head}${fusionStats([
      ["cluster state", (d.state.cluster_bytes / 1024 / 1024).toFixed(1) + " MiB"],
      ["bytes moved", d.bytes.total_b64_bytes + " (" + (d.bytes.ratio * 100).toFixed(2) + "%)"],
      ["conflicts", (d.conflicts || []).map(c => c.txn + ": " + (c.reasons || []).map(r => r.node + ":" + r.cells.join(",") + " " + r.kind).join(" & ")).join("; ")],
      ["versions", d.versions.map(v => "V" + v.version).join(" → ")],
      ["final probe", Object.entries(d.final_probe || {}).map(([n, p]) => n + " " + (p.digest_ok ? "✓" : "✗")).join(" ")],
    ])}
    <div class="fusion-note">Two-node transaction chain: V0 → V1 (tx-0/1/2 merged) → V2 (tx-3 rebased) → V3 (tx-3 merged). Read hashes change to committed values after rebase.</div>`;
  }
  if (key === "syngamy") {
    const probeOk = d.final_probe && d.state?.oracle_digests?.v2
      ? d.final_probe.digest === d.state.oracle_digests.v2
      : null;
    return `${head}${fusionStats([
      ["cluster state", (d.state.data_bytes / 1024 / 1024).toFixed(0) + " MiB"],
      ["bytes moved", d.bytes.total_b64_bytes + " (" + (d.bytes.ratio * 100).toFixed(2) + "%)"],
      ["conflict", (d.conflicts || []).map(c => c.txn + " on cells " + c.cells.join(",")).join("; ") || "none"],
      ["versions", d.versions.map(v => "V" + v.version + " " + shortId(v.point_id, 10)).join(" → ")],
      ["final probe", probeOk === true ? "V2 digest == oracle ✓" : probeOk === false ? "mismatch" : "—"],
    ])}
    <div class="fusion-note">Single-VM dirty-cell merge: four transactions fork from V0; tx-3 conflicts on cell 11 and is rebased; 64 MiB state merged by moving only dirty cells.</div>`;
  }
  if (key === "sql") {
    const q = d.queries || {};
    const cellRows = [
      ["SELECT balance · a/1 (final)", q.final_a1],
      ["SELECT balance · b/2 (final)", q.final_b2],
      ["SELECT balance · a/1 (time travel V1)", q.v1_a1_time_travel],
      ["SELECT SUM(balance) · a+b", q.final_sum],
    ].map(([label, rec]) => {
      const val = rec && rec.rows && rec.rows[0] ? rec.rows[0][0] : "—";
      return `<tr><td>${esc(label)}</td><td>${esc(val)}</td><td>${rec && rec.hash_ok ? '✓' : rec ? '—' : '✗'}</td></tr>`;
    }).join('');
    return `${head}${fusionStats([
      ["cluster state", (d.nodes.length * d.state.cells_per_node * d.state.cell_bytes / 1048576).toFixed(1) + " MiB"],
      ["nodes × cells", d.nodes.length + " nodes × " + d.state.cells_per_node + " × " + (d.state.cell_bytes / 1024) + " KiB"],
      ["committed", (d.versions || []).map(v => "V" + v.version).join(" → ")],
      ["conflicts", (d.conflicts || []).map(c => c.txn + ": " + (c.reasons || []).map(r => r.node + ":" + r.cells.join(",") + " " + r.kind).join(" & ")).join("; ") || "none"],
      ["final a1", q.final_a1 ? q.final_a1.rows[0][0] : "—"],
      ["SUM", q.final_sum ? q.final_sum.rows[0][0].toLocaleString() : "—"],
      ["time travel a1 @V1", q.v1_a1_time_travel ? q.v1_a1_time_travel.rows[0][0] : "—"],
    ])}
    <table class="fusion-table"><thead><tr><th>query</th><th>result</th><th>hash</th></tr></thead><tbody>${cellRows}</tbody></table>
    <div class="fusion-note">Typed SQL over cells: ${Object.entries(d.sql || {}).map(([k, v]) => esc(k) + " = " + esc(v)).join(" · ")}. tx-2 conflicts on a/1 and is rebased; V1/V2 committed through KARYOGAMY 2PC with oracle-matching digests.</div>`;
  }
  if (key === "sqlite") {
    const st = d.state || {};
    const r = d.run || {};
    const ver = r.verification || {};
    const rows = (r.results || []).map(entry => {
      const expected = d.oracle ? d.oracle[String(entry.index)] : null;
      const ok = expected && JSON.stringify(entry.value) === JSON.stringify(expected);
      return `<tr><td>item ${esc(entry.index)}</td><td>partition ${esc(entry.value?.partition)}</td><td>${esc(entry.value?.transfers)} transfers</td><td>${esc(shortId(entry.value?.digest, 18))}</td><td>${ok ? '✓' : '✗'}</td></tr>`;
    }).join('');
    return `${head}${fusionStats([
      ["engine", st.engine || "SQLite"],
      ["SQLite", st.sqlite_version || "—"],
      ["accounts", st.accounts + " × integer balance"],
      ["workload", st.items + " items × " + st.transfers_per_item + " transfers / " + st.partition_accounts + "-account partition"],
      ["workers", r.workers + " clones · " + fmt(r.wall_ms) + " wall"],
      ["oracle", (ver.passed || 0) + "/" + (ver.checked || 0) + " passed"],
      ["total balance", st.initial_total?.toLocaleString() + " conserved"],
      ["descendant Points", (r.proof?.descendants || []).length],
    ])}
    <table class="fusion-table"><thead><tr><th>item</th><th>partition</th><th>transaction</th><th>partition digest</th><th>oracle</th></tr></thead><tbody>${rows}</tbody></table>
    <div class="fusion-note">Real stdlib SQLite database open in RAM inside the warm VM; clones inherit its B-tree pages through one Virtax Point. Each clone runs BEGIN IMMEDIATE/COMMIT ACID transfers inside a disjoint partition; an independent controller oracle plus the offline verifier recompute every digest and the conserved total (${esc(st.initial_total)}). Warm DB pages: ${esc(st.warm_db_pages)}; teardown: ${esc((d.teardown?.errors || []).length)} errors.</div>`;
  }
  if (key === "sqlitemerge") {
    const st = d.state || {};
    const br = d.branches || {};
    const mv = d.merge_v1 || {};
    const rv = d.rebase_v2 || {};
    const conflict = (d.conflicts || [])[0] || {};
    const rows = [
      ["V0 initial", d.ledger?.versions?.["0"]?.node?.sqlite?.point_id, st.oracle_digests?.v0, "—"],
      ["branch A (A1–A4)", br.a?.point, br.a?.value?.digest, br.a?.value?.total],
      ["branch B (B1+B2)", br.b?.point, br.b?.value?.digest, br.b?.value?.total],
      ["V1 merged (A + B2)", mv.point, mv.run?.value?.digest, mv.run?.value?.total],
      ["V2 rebased (V1 + B1)", rv.point, rv.run?.value?.digest, rv.run?.value?.total],
    ].map(([label, point, digest, total]) => `<tr><td>${esc(label)}</td><td>${esc(shortId(point, 16))}</td><td>${esc(shortId(digest, 18))}</td><td>${esc(total)}</td></tr>`).join('');
    return `${head}${fusionStats([
      ["engine", st.engine || "SQLite"],
      ["SQLite", st.sqlite_version || "—"],
      ["accounts", st.accounts + " · total " + (st.initial_total || 0).toLocaleString()],
      ["conflict", conflict.account !== undefined ? "account " + conflict.account + " · " + conflict.left?.txn + " vs " + conflict.right?.txn + " → " + conflict.resolution : "none"],
      ["V1 merge", (mv.applied_accounts || 0) + " rows · B txns " + JSON.stringify(mv.nonconflicting_b_txns)],
      ["V2 rebase", "B txns " + JSON.stringify(rv.rebased_txns)],
      ["probes V1/V2", ["v1", "v2"].map(v => v + " " + (d.probes?.[v]?.digest_ok && d.probes?.[v]?.total_ok ? "✓" : "✗")).join(" ")],
      ["wall", fmt((br.wall_ms || 0) + (mv.ready_ms || 0) + (rv.ready_ms || 0))],
    ])}
    <table class="fusion-table"><thead><tr><th>version / branch</th><th>Point</th><th>DB digest</th><th>total</th></tr></thead><tbody>${rows}</tbody></table>
    <div class="fusion-note">Real in-memory SQLite DB forked into two worlds from one Point; row-level conflict detected on account ${esc(conflict.account)} (${esc(conflict.left?.txn)} vs ${esc(conflict.right?.txn)}). Non-conflicting changes are merged into V1 via compare-and-swap SQL patch; the conflicting branch transaction is rebased on V1 as real SQLite ACID transactions into V2. Fresh forks from V1/V2 Points return the oracle digests (total conserved ${esc(st.initial_total)}).</div>`;
  }
  if (key === "hot") {
    const st = d.state || {};
    const cap = d.capture || {};
    const clones = d.clones || [];
    const rows = clones.map(c => `<tr><td>clone ${esc(c.clone)}</td><td>${esc(c.status1?.journal_count)} → ${esc(c.status2?.journal_count)}</td><td>${esc(c.status2?.integrity)}</td><td>${c.contiguous ? '✓' : '✗'}</td><td>${esc(c.status2?.total?.toLocaleString?.() ?? c.status2?.total)}</td><td>${esc(shortId(c.descendant_point, 14))}</td></tr>`).join('');
    return `${head}${fusionStats([
      ["engine", st.engine || "SQLite + writer thread"],
      ["SQLite", st.sqlite_version || "—"],
      ["accounts", st.accounts + " · total " + (st.initial_total || 0).toLocaleString()],
      ["capture", "journal " + cap.journal_before + " → " + cap.journal_after + " (" + fmt(cap.capture_ms) + ")"],
      ["writer active during capture", cap.writer_kept_writing ? "yes" : "no"],
      ["clones", clones.length + " · all advanced " + (d.clones_advanced_all ? "✓" : "✗")],
      ["integrity", clones.every(c => c.integrity_ok) ? "all PRAGMA integrity_check = ok" : "FAILED"],
      ["distinct worlds", d.distinct_digests],
      ["elapsed", fmt(d.elapsed_ms)],
    ])}
    <table class="fusion-table"><thead><tr><th>clone</th><th>journal s1 → s2</th><th>integrity</th><th>contiguous</th><th>total</th><th>descendant Point</th></tr></thead><tbody>${rows}</tbody></table>
    <div class="fusion-note">Live in-memory SQLite DB with a background writer thread; the Point is captured mid-workload (journal advances during capture) and every clone inherits both the open DB and the running writer thread, keeps writing independently with contiguous journal, zero negative balances, conserved total, and a distinct live state/digest. PRAGMA integrity_check = ok on every clone.</div>`;
  }
  if (key === "whatif") {
    const st = d.state || {};
    const branches = d.branches || {};
    const rows = (d.ranking || []).map(pid => {
      const b = branches[pid] || {};
      return `<tr><td>${esc(pid)}${pid === d.winner ? ' ★ winner' : ''}</td><td>${esc(b.value?.score)}</td><td>${esc(shortId(b.value?.digest, 18))}</td><td>${esc(shortId(b.point, 14))}</td><td>${b.oracle_ok && b.txns_ok && b.marker_ok ? '✓' : '✗'}</td></tr>`;
    }).join('');
    return `${head}${fusionStats([
      ["engine", st.engine || "SQLite"],
      ["SQLite", st.sqlite_version || "—"],
      ["accounts", st.accounts + " · total " + (st.initial_total || 0).toLocaleString()],
      ["worlds", Object.keys(branches).length + " parallel counterfactual branches"],
      ["score metric", d.score_metric],
      ["winner", d.winner + " · score " + d.winner_score],
      ["branch wall", fmt(d.branches_wall_ms)],
      ["winner Point", shortId(d.winner_point, 18)],
      ["probe", d.probe?.digest_ok && d.probe?.total_ok && d.probe?.score_ok ? "digest ✓ total ✓ score ✓" : "✗"],
    ])}
    <table class="fusion-table"><thead><tr><th>plan</th><th>score</th><th>final DB digest</th><th>descendant Point</th><th>oracle</th></tr></thead><tbody>${rows}</tbody></table>
    <div class="fusion-note">One real in-memory SQLite DB forked into 4 parallel what-if worlds from one Point; each executes a different real ACID transaction plan. The controller independently scores the fee-account balance, ranks the worlds (${esc((d.ranking || []).join(' > '))}), promotes the winning descendant Point to canonical V1 and re-probes it from a fresh fork; losers remain as Points for further exploration.</div>`;
  }
  if (key === "cluster") {
    const st = d.state || {};
    const cr = d.crash || {};
    const co = d.commit || {};
    const rows = [
      ["V0 pair", d.v0_points?.a, d.v0_points?.b, st.oracle_digests?.v0, "initial"],
      ["crash pair (prepare both → SIGKILL A)", "—", "—", cr.b_aborted_digest_ok ? "B aborted, no partial state" : "FAILED", cr.kill_a?.signal || "—"],
      ["V1 pair (retry from V0, 2PC commit)", co.v1_points?.a, co.v1_points?.b, co.commit_a?.digest, "committed"],
    ].map(([label, pa, pb, digest, status]) => `<tr><td>${esc(label)}</td><td>${esc(shortId(pa, 14))}</td><td>${esc(shortId(pb, 14))}</td><td>${esc(shortId(digest, 18))}</td><td>${esc(status)}</td></tr>`).join('');
    return `${head}${fusionStats([
      ["engine", st.engine || "SQLite cluster"],
      ["SQLite", st.sqlite_version || "—"],
      ["accounts / total", st.accounts + " · " + (st.initial_total || 0).toLocaleString()],
      ["transaction", "T1 · " + JSON.stringify(st.txn?.transfers)],
      ["crash", cr.b_aborted_digest_ok && cr.b_total_ok && cr.pending_cleared ? "A SIGKILLed while prepared → B aborted to V0 (no partial)" : "FAILED"],
      ["2PC retry", co.a_digest_ok && co.b_digest_ok ? "both replicas committed V1 digest" : "FAILED"],
      ["probes V1 pair", ["a", "b"].map(n => n + " " + (d.probes?.[n]?.digest_ok && d.probes?.[n]?.marker_ok ? "✓" : "✗")).join(" ")],
      ["elapsed", fmt(d.elapsed_ms)],
    ])}
    <table class="fusion-table"><thead><tr><th>phase</th><th>node A Point</th><th>node B Point</th><th>digest / state</th><th>status</th></tr></thead><tbody>${rows}</tbody></table>
    <div class="fusion-note">Two replicated in-memory SQLite VMs. Node A is SIGKILLed while both nodes hold a real prepared SQLite transaction; survivor B aborts to the V0 digest with pending cleared. A fresh pair forked from the V0 Point retries the same transaction with 2PC prepare→commit on both replicas, capturing V1 as a pair of Points; fresh forks from V1 return the oracle digest and markers. Total conserved; no partial state after the crash.</div>`;
  }
  if (key === "evolve") {
    const st = d.state || {};
    const r1 = d.round1 || {};
    const r2 = d.round2 || {};
    const rowsFor = (round, branches, winner) => (round.ranking || []).map(pid => {
      const b = branches?.[pid] || {};
      return `<tr><td>${esc(pid)}${pid === winner ? ' ★' : ''}</td><td>${esc(round.scores?.[pid])}</td><td>${esc(shortId(b.point, 14))}</td><td>${b.oracle_ok && b.txns_ok && b.marker_ok ? '✓' : '✗'}</td></tr>`;
    }).join('');
    return `${head}${fusionStats([
      ["engine", st.engine || "SQLite"],
      ["SQLite", st.sqlite_version || "—"],
      ["gen 1", "winner " + r1.winner + " · score " + r1.scores?.[r1.winner] + " · " + fmt(d.r1_wall_ms)],
      ["gen 2", "winner " + r2.winner + " · score " + r2.scores?.[r2.winner] + " · " + fmt(d.r2_wall_ms)],
      ["V1 Point", shortId(d.v1_point, 18)],
      ["V2 Point", shortId(d.v2_point, 18)],
      ["probe V2", ["digest_ok", "total_ok", "score_ok", "marker_ok"].map(k => d.probe?.[k] ? "✓" : "✗").join(" ")],
      ["elapsed", fmt(d.elapsed_ms)],
    ])}
    <table class="fusion-table"><thead><tr><th>gen 1 plan</th><th>score</th><th>descendant Point</th><th>oracle</th></tr></thead><tbody>${rowsFor(r1, d.r1_branches, r1.winner)}</tbody></table>
    <table class="fusion-table" style="margin-top:8px"><thead><tr><th>gen 2 plan</th><th>score</th><th>descendant Point</th><th>oracle</th></tr></thead><tbody>${rowsFor(r2, d.r2_branches, r2.winner)}</tbody></table>
    <div class="fusion-note">Two generations of counterfactual SQLite search: V0 forks into P1–P4; winner P3 becomes V1; V1 forks into Q1–Q4; winner Q3 becomes V2. Every plan executes real SQLite ACID transactions and remains as a Point; scores are fee-account balances checked by the independent oracle; a fresh fork from V2 returns the oracle digest, total and score. Ledger: V0 → V1 (${esc(r1.winner)}) → V2 (${esc(r2.winner)}).</div>`;
  }
  if (key === "clusterfork") {
    const st = d.state || {};
    const br = d.branches || {};
    const rows = ["T1", "T2"].map(key => {
      const b = br[key] || {};
      return `<tr><td>${esc(key)} · ${esc(JSON.stringify(st.txns?.[key]?.transfers))}</td><td>${esc(shortId(b.v1_points?.a, 14))}</td><td>${esc(shortId(b.v1_points?.b, 14))}</td><td>${esc(shortId(b.commit?.a?.digest, 18))}</td><td>${b.prepare_ok && b.commit_ok && b.markers_ok && d.probes?.[key]?.a?.digest_ok && d.probes?.[key]?.b?.digest_ok ? '✓' : '✗'}</td></tr>`;
    }).join('');
    return `${head}${fusionStats([
      ["engine", st.engine || "SQLite cluster"],
      ["SQLite", st.sqlite_version || "—"],
      ["accounts / total", st.accounts + " · " + (st.initial_total || 0).toLocaleString()],
      ["V0 pair", shortId(d.v0_points?.a, 14) + " / " + shortId(d.v0_points?.b, 14)],
      ["forked clusters", "2 independent 2-node clusters"],
      ["V1 Points", "4 distinct descendant Points"],
      ["probes", ["T1", "T2"].map(k => k + " " + (["a", "b"].every(n => d.probes?.[k]?.[n]?.digest_ok && d.probes?.[k]?.[n]?.marker_ok) ? "✓" : "✗")).join(" ")],
      ["elapsed", fmt(d.elapsed_ms)],
    ])}
    <table class="fusion-table"><thead><tr><th>branch / 2PC txn</th><th>V1 Point A</th><th>V1 Point B</th><th>digest</th><th>oracle</th></tr></thead><tbody>${rows}</tbody></table>
    <div class="fusion-note">A two-node replicated SQLite cluster (V0 = pair of Points) forked into two isolated 2-node clusters; T1 and T2 each commit a different real SQLite transaction with 2PC prepare→commit on both replicas, capturing two distinct V1 Point pairs. Fresh forks from all four V1 Points read the matching oracle digest, conserved total and inherited markers. Both worlds stay alive as paired Points.</div>`;
  }
  if (key === "bft" || key === "bftx") {
    const v1 = d.commits?.v1 || {};
    const v2 = d.commits?.v2 || {};
    const od = d.one_honest_down || {};
    const headSummary = (h) => {
      if (!h) return "—";
      return Object.entries(h).map(([k, v]) => k + "=" + (v && typeof v === "object" ? v.head : v)).join(" ");
    };
    const topoLabel = (key === "bftx" ? "4 separate Boxd hosts over HTTPS · " : "") + d.topology?.replicas + " replicas = " + d.topology?.honest + " honest + " + d.topology?.byzantine + " Byzantine";
    return `${head}${fusionStats([
      ["topology", topoLabel],
      ["quorum", d.topology?.quorum],
      ["V1 / V2", (v1.outcome || "—") + " heads " + headSummary(v1.honest_heads) + " · " + (v2.outcome || "—") + " heads " + headSummary(v2.honest_heads)],
      ["forged writes", (d.forged_write?.no_signature_status ?? "—") + " / " + (d.forged_write?.garbage_signature_status ?? "—")],
      ["Byzantine served", (d.byzantine_calls?.get ?? 0) + " GET · " + (d.byzantine_calls?.put ?? 0) + " fake PUT acks"],
      ["fencing", d.fencing ? d.fencing.status + " " + (d.fencing.body?.error || "") + " (head stays " + d.fencing.head_after + ")" : "—"],
      ["one honest down", (od && od.result) || "—"],
    ])}
    <table class="fusion-table"><thead><tr><th>commit</th><th>outcome</th><th>term</th><th>honest heads</th><th>state digest a</th><th>state digest b</th></tr></thead><tbody>
      <tr><td>V1 · tx-1</td><td>${esc(v1.outcome)}</td><td>${esc(v1.term)}</td><td>${esc(headSummary(v1.honest_heads))}</td><td>${esc(shortId(v1.state_digests?.a, 16))}</td><td>${esc(shortId(v1.state_digests?.b, 16))}</td></tr>
      <tr><td>V2 · tx-2</td><td>${esc(v2.outcome)}</td><td>${esc(v2.term)}</td><td>${esc(headSummary(v2.honest_heads))}</td><td>${esc(shortId(v2.state_digests?.a, 16))}</td><td>${esc(shortId(v2.state_digests?.b, 16))}</td></tr>
    </tbody></table>
    <div class="fusion-note">4-replica signed KARYOGAMY 2PC (3f+1, f=1): controller RSA-SHA256 signs each write, replicas verify with the public key; each replica HMAC-signs its GET responses; client requires 3-of-4 signed agreement. A Byzantine replica signs a higher-term fake with its own valid key and fake-acks writes — the 3 honest buckets win and every read matches the oracle. Losing one honest replica fails closed (<code>${esc((od && od.error) || "QuorumUnavailable")}</code>).${key === "bftx" ? " Hosts: " + esc((d.topology?.urls || []).join(", ")) : ""}</div>`;
  }
  if (key === "bftproto") {
    const c = d.checks || {};
    return `${head}${fusionStats([
      ["topology", d.topology?.replicas + " replicas = " + d.topology?.honest + " honest + " + d.topology?.byzantine + " Byzantine"],
      ["majority", String(d.topology?.majority)],
      ["forged write", (c.forged_write_no_signature_status ?? "—") + " / " + (c.forged_write_garbage_signature_status ?? "—")],
      ["honest head", String(c.head_after_write_0) + " → " + String(c.head_after_write_1)],
      ["Byzantine term/value", String(d.byzantine?.fake_term) + " / head " + String(d.byzantine?.fake_value?.head)],
      ["Byzantine ignored", c.byzantine_ignored ? "yes (served " + c.byzantine_gets_served + " GETs, " + c.byzantine_puts_fake_acked + " fake acks)" : "NO"],
      ["one honest down", c.one_honest_down],
    ])}
    <div class="fusion-note">Protocol proof: controller signatures reject forged writes (403), per-replica HMAC responses require a strict 3-of-4 bucket, a higher-term Byzantine lie cannot change a read, and 2 faults (1 crash + 1 liar) fail closed: ${esc(c.one_honest_down_error || "")}.</div>`;
  }
  if (key === "quorum") {
    return `${head}${fusionStats([
      ["replicas", (d.replicas || []).map(r => r.id).join(", ")],
      ["V1 heads", Object.entries(d.replica_heads_after_v1 || {}).map(([k, v]) => k + "=" + v).join(" ")],
      ["V2 after kill r3", Object.entries(d.replica_heads_after_v2 || {}).map(([k, v]) => k + "=" + v).join(" ")],
      ["fencing", d.fencing ? d.fencing.status + " " + (d.fencing.body?.error || "") + " (stale term " + d.fencing.stale_term + ")" : "—"],
      ["orphan GC", d.gc ? "removed " + (d.gc.removed || []).length + ", kept " + d.gc.kept_count : "—"],
      ["no quorum", d.noquorum ? d.noquorum.commit_error : "—"],
    ])}
    <div class="fusion-note">Quorum-ledger KARYOGAMY: commit survives losing one replica; stale-term writes are fenced (409); a staged Point with no intent is garbage-collected; with 1/3 replicas commit and read raise QuorumUnavailable and no intent is written.</div>`;
  }
  return `${head}<div class="fusion-note">${esc(JSON.stringify(d).slice(0, 300))}</div>`;
}

function renderFusion(d) {
  const tabs = $('fusionTabs');
  const body = $('fusionBody');
  if (!tabs || !body) return;
  const fusion = state.fusion || {};
  const available = FUSION_TABS.filter(([k]) => fusion[k]);
  if (!available.length) {
    setHTML(tabs, '');
    setHTML(body, `<div class="empty">Fusion evidence not loaded yet — the runs appear here after the server reads evidence/.</div>`);
    return;
  }
  if (!available.some(([k]) => k === state.fusionTab)) state.fusionTab = available[0][0];
  setHTML(tabs, available.map(([k, label]) => `<button type="button" role="tab" data-fusion-tab="${k}" aria-selected="${state.fusionTab === k}" class="${fusion[k].ok ? '' : 'fusion-bad'}">${label}</button>`).join(''));
  tabs.querySelectorAll('button').forEach(btn => btn.addEventListener('click', () => { state.fusionTab = btn.dataset.fusionTab; renderFusion(); }));
  const entry = fusion[state.fusionTab];
  setHTML(body, renderFusionRun(state.fusionTab, entry));
  const hint = $('fusionHint');
  if (hint) hint.textContent = `${available.length} fusion runs recorded · offline verifier checks each oracle, invariant and signed BFT record`;
  // Deep link `/?tab=<id>#fusion`: land on the evidence once, after the first render.
  if (location.hash === '#fusion' && !state.fusionScrolled) {
    state.fusionScrolled = true;
    const panel = $('fusion');
    if (panel) panel.scrollIntoView();
  }
}

function renderHistory(d) {
  const body = $('historyBody');
  const runs = d.runs || [];
  if (!runs.length) {
    setHTML(body, `<div class="empty">Runs will appear here as evidence.</div>`);
    return;
  }
  const selected = selectedRun(d);
  const html = runs
    .slice(0, 12)
    .map((run) => {
      const v = run.verification || {};
      const when = new Date(run.started_unix * 1000);
      return `<button type="button" class="run-row ${selected && selected.run_id === run.run_id ? 'is-selected' : ''}" data-run="${esc(run.run_id)}">
        <span>${run.workers} clones</span>
        <span>${run.items} items</span>
        <span class="run-time">${fmt(run.wall_ms)}</span>
        <span><b>${esc(when.toLocaleTimeString())}</b> · ${esc(run.run_id)} · Point ${fmt(run.point.capture_ms)}</span>
        <span class="verified-pill ${v.ok ? '' : 'bad'}">${v.ok ? 'verified' : 'check'} ${v.passed ?? 0}/${v.checked ?? 0}</span>
      </button>`;
    })
    .join('');
  setHTML(body, html);
  body.querySelectorAll('.run-row').forEach((row) => {
    row.addEventListener('click', () => {
      state.selectedRunId = row.dataset.run;
      render();
    });
  });
}

function render() {
  const d = state.data;
  if (!d) return;
  const busy = !!d.busy;
  const phasePill = $('phasePill');
  phasePill.classList.toggle('is-busy', busy);
  phasePill.classList.toggle('is-error', !!d.error);
  $('phaseText').textContent = d.error
    ? 'lab error'
    : busy
      ? d.phase === 'forking'
        ? 'forking…'
        : d.phase
      : 'warm · ready';

  const error = d.error || state.postError;
  const banner = $('errorBanner');
  banner.hidden = !error;
  banner.textContent = error || '';

  $('oracleBadge').textContent = d.oracle_ms ? `oracle ${Math.round(d.oracle_ms)} ms` : 'oracle —';

  renderSegs(busy);
  const chaosToggle = $('chaosToggle');
  if (chaosToggle) {
    chaosToggle.checked = state.chaos;
    chaosToggle.disabled = busy;
  }
  const btn = $('runBtn');
  btn.disabled = busy || !!d.error;
  btn.classList.toggle('is-busy', busy);
  btn.querySelector('.btn-label').textContent = busy ? 'Forking…' : 'Fork & map';
  $('controlNote').textContent = busy
    ? `Capturing a Point and forking ${d.active ? d.active.workers : state.workers} clones from it…`
    : 'Each click captures a fresh Point and allocates real Virtax machines.';

  renderWarm(d);
  renderScene(d);
  renderTimeline(d);
  renderLineage(d);
  renderFusion(d);
  renderProof(d);
  renderBaseline(d);
  renderHistory(d);
  $('footMeta').textContent = `warm ${d.warm ? shortId(d.warm.machine_id, 14) : '—'} · updated ${new Date().toLocaleTimeString()}`;
}

function drawWires() {
  const scene = $('forkScene');
  const svg = $('wires');
  const src = $('sourceCard');
  if (!scene || !svg || !src || window.innerWidth < 980) {
    if (svg) svg.innerHTML = '';
    return;
  }
  const cards = [...document.querySelectorAll('.worker-card')];
  if (!cards.length) {
    svg.innerHTML = '';
    return;
  }
  const sb = scene.getBoundingClientRect();
  const a = src.getBoundingClientRect();
  const x1 = a.right - sb.left;
  const y1 = a.top + a.height * 0.42 - sb.top;
  const paths = cards
    .map((card, i) => {
      const r = card.getBoundingClientRect();
      const x2 = r.left - sb.left;
      const y2 = r.top + r.height / 2 - sb.top;
      const dx = Math.max(36, (x2 - x1) * 0.55);
      const color = i % 2 ? '#5ad1ff' : '#b9ff66';
      return `<path class="wire" style="animation-delay:-${(i % 5) * 0.2}s" stroke="${color}" d="M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}"/>`;
    })
    .join('');
  svg.setAttribute('viewBox', `0 0 ${sb.width} ${sb.height}`);
  svg.innerHTML = paths;
}

function init() {
  buildSegs();
  $('runForm').addEventListener('submit', onSubmit);
  document.addEventListener('click', (event) => {
    const button = event.target.closest('[data-fork]');
    if (!button || button.disabled) return;
    forkLineage(button.dataset.fork, button.dataset.origin || '');
  });
  window.addEventListener('resize', () => requestAnimationFrame(drawWires));
  loadFusion();
  poll();
}

document.addEventListener('DOMContentLoaded', init);

// `?tab=<id>&only=fusion`: show nothing but the evidence panel (for sharing and screenshots).
if (new URLSearchParams(location.search).get("only") === "fusion") {
  const isolate = () => document.body.classList.add("only-fusion");
  if (document.body) isolate(); else addEventListener("DOMContentLoaded", isolate);
}
