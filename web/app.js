/* Waterline page logic. Talks only to the local bench server (ui.py). Every number here comes
   from bench.py's counts-only output; sample text is sent in and comes back only as a final text
   the person opens with "On this page". */
(() => {
  'use strict';
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  const TOKEN = ($('meta[name="waterline-token"]') || {}).content || '';
  const ROUND_CEILING = 50, STALL_ROUNDS = 5, MAX_BYTES = 4 * 1024 * 1024;   // as in bench.py
  const MIN_P = 10, MAX_P = 50, DEFAULT_P = 50, STEP_P = 5;   // the pass line, in % (bench.py: 10% to 50%)
  const S = {
    busy: false, job: null, samples: [], quota: null, pass: DEFAULT_P, seq: 0,
    live: null, file: null, offline: false, histories: {}, claudeKey: false,
    rewriter: 't5', catalog: null,   // catalog: local model servers with their models, and cloud services, from /api/rewriters
  };
  // the judges: free detectors on this Mac that score each round but never steer
  const JUDGES = [['gpttrace', 'GPTTrace'], ['conpara', 'ConPara']];
  const REWRITERS = { t5: 'T5', opus: 'Claude Opus 5.5', sonnet: 'Claude Sonnet 5.5', haiku: 'Claude Haiku 5.5' };
  const CLAUDE_PRICE = { opus: '$4 in, $20 out', sonnet: '$2 in, $10 out', haiku: '$0.10 in, $0.50 out' };   // per million tokens
  // a rewriter's name for messages: a built-in one, or the model of SERVER:MODEL
  const rewriterName = (id) => REWRITERS[id] || (typeof id === 'string' && id.includes(':') ? id.slice(id.indexOf(':') + 1) : 'T5');
  const mesh = () => window.WaterlineMesh || { setEnergy() {}, pulse() {} };

  // ---------------------------------------------------------------- small helpers
  const el = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  };
  const svgEl = (tag, attrs = {}) => {
    const n = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const k in attrs) n.setAttribute(k, attrs[k]);
    return n;
  };
  const num = (v) => (v === '' || v == null || Number.isNaN(Number(v)) ? null : Number(v));
  const fmtN = (n) => (n == null ? '--' : Math.round(n).toLocaleString('en-US'));
  const pct = (p) => (p == null ? '--' : (p * 100).toFixed(1));
  const linePct = (th) => String(+(th * 100).toFixed(1));   // a pass line: 0.35 -> "35"
  const fmtBig = (n) => {
    if (n == null) return '--';
    const a = Math.abs(n);
    if (a >= 1e7) return (n / 1e6).toFixed(1) + 'M';
    if (a >= 1e6) return (n / 1e6).toFixed(2) + 'M';
    if (a >= 1e4) return Math.round(n / 1e3) + 'k';
    return fmtN(n);
  };
  const fmtSecs = (s) => {
    if (s == null) return '--';
    s = Math.max(0, Math.round(s));
    if (s < 60) return s + 's';
    if (s < 3600) return Math.floor(s / 60) + 'm ' + String(s % 60).padStart(2, '0') + 's';
    return Math.floor(s / 3600) + 'h ' + String(Math.floor((s % 3600) / 60)).padStart(2, '0') + 'm';
  };
  const fmtWhen = (iso) => {
    if (!iso) return '';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '';
    const time = d.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' });
    const today = new Date();
    if (d.toDateString() === today.toDateString()) return time;
    return d.toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric' }) + ', ' + time;
  };
  const fmtDay = (iso) => {
    if (!iso) return '';
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso);        // a plain date is a calendar day, not UTC midnight
    const d = m ? new Date(+m[1], +m[2] - 1, +m[3]) : new Date(iso);
    return Number.isNaN(d.getTime()) ? '' : d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
  };
  const plural = (n, one, many) => `${fmtN(n)} ${n === 1 ? one : (many || one + 's')}`;
  const countWords = (t) => { const s = t.trim(); return s ? s.split(/\s+/).length : 0; };
  const countChars = (t) => { let n = 0; for (const _ of t) n++; return n; };

  // ---------------------------------------------------------------- server calls
  async function api(path, body) {
    const opt = body === undefined ? { cache: 'no-store' } : {
      method: 'POST', cache: 'no-store',
      headers: { 'Content-Type': 'application/json', 'X-Waterline-Token': TOKEN },
      body: JSON.stringify(body),
    };
    let r;
    try {
      r = await fetch(path, opt);
    } catch (e) {
      setOffline(true);
      throw new Error("The bench server isn't answering. Reload the page; if that doesn't help, run ./run.sh ui in Terminal.");
    }
    setOffline(false);
    let data = {};
    try { data = await r.json(); } catch (e) { /* not JSON */ }
    if (!r.ok) {
      const err = new Error(data.error || `The bench server answered ${r.status}.`);
      err.data = data; err.status = r.status;
      throw err;
    }
    return data;
  }

  function setOffline(off) {
    if (S.stale || S.offline === off) return;
    S.offline = off;
    $('#offline').hidden = !off;
  }
  function serverRestarted() {
    // a new server start means a new page token: every button would be refused until a reload
    if (S.stale) return;
    S.stale = true;
    if (es) es.close();
    const reload = el('button', 'btn btn-line', 'Reload');
    reload.type = 'button';
    reload.addEventListener('click', () => location.reload());
    $('#offline').replaceChildren(document.createTextNode('The bench server restarted. Reload this page to keep going. '), reload);
    $('#offline').hidden = false;
  }

  function toast(title, text, tone = '') {
    const box = $('#toasts');
    const t = el('div', 'toast');
    if (tone) t.dataset.tone = tone;
    t.append(el('b', '', title), document.createTextNode(text || ''));
    box.append(t);
    while (box.children.length > 4) box.firstChild.remove();
    setTimeout(() => { t.classList.add('out'); setTimeout(() => t.remove(), 350); }, 6500);
  }

  // ---------------------------------------------------------------- the pass line picker
  // id: the group (#id-n shows the value, #id-range is the slider, .step buttons move by data-step)
  function picker(id, min, max, step, def, show, onSet) {
    const range = $(`#${id}-range`), out = $(`#${id}-n`), steps = $$(`#${id} .step`);
    let value = def;
    function set(n) {
      n = Number(n);
      if (!Number.isFinite(n)) n = def;
      n = Math.max(min, Math.min(max, min + Math.round((n - min) / step) * step));
      value = n;
      out.value = show(n);
      out.textContent = show(n);
      range.value = String(n);
      range.style.setProperty('--fill', ((n - min) / (max - min) * 100).toFixed(1) + '%');
      steps.forEach((b) => { b.disabled = Number(b.dataset.step) < 0 ? n <= min : n >= max; });
      onSet(n);
    }
    steps.forEach((b) => b.addEventListener('click', () => set(value + Number(b.dataset.step))));
    range.addEventListener('input', () => set(range.value));
    return set;
  }
  const setPass = picker('pass', MIN_P, MAX_P, STEP_P, DEFAULT_P, (n) => n + '%', (n) => {
    S.pass = n;
    $$('.pass-echo').forEach((e) => { e.textContent = n + '%'; });
    if (!S.busy && S.live && !S.live.sample && !S.live.pts.length) drawChart($('#chart'), [], n / 100);   // the empty chart shows the line
  });

  // ---------------------------------------------------------------- the rewriter picker
  // One control, one menu: "On this computer" (T5 and the models in your local model apps),
  // "Another computer" (servers added by hand in rewriters.json) and "Cloud" (Claude, and one row
  // for each other service, which opens that service's own list of models).
  const rwBtn = $('#rw-btn'), rwMenu = $('#rw-menu');
  const servers = () => (S.catalog && S.catalog.servers) || [];
  const clouds = () => (S.catalog && S.catalog.cloud) || [];
  const MODEL_ID = /^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}$/;
  function rewriterChoice() { return S.rewriter; }
  function rewriterInfo(id) {
    if (id === 't5') return { kind: 't5', name: 'T5 paraphraser', tag: 'on this computer' };
    if (REWRITERS[id]) return { kind: 'claude', name: REWRITERS[id], tag: 'cloud' };
    const cut = id.indexOf(':');
    const cl = clouds().find((c) => c.name === id.slice(0, cut));
    if (cl) return { kind: 'cloud', name: id.slice(cut + 1), server: cl, remote: true, tag: cl.label };
    const sv = servers().find((s) => s.name === id.slice(0, cut)) || { label: id.slice(0, cut), remote: false };
    return { kind: 'local', name: id.slice(cut + 1), server: sv, remote: !!sv.remote, tag: sv.remote ? 'another computer' : sv.label };
  }
  function updateRewriter() {
    const hint = $('#rw-hint'), tag = $('#rw-tag');
    const i = rewriterInfo(S.rewriter);
    $('#rw-name').textContent = i.name;
    tag.textContent = i.tag;
    tag.dataset.tone = hint.dataset.tone = i.kind === 'claude' || i.remote ? 'cloud' : '';
    if (i.kind === 'cloud') {
      hint.textContent = `${i.name} runs in the cloud at ${i.server.label}: the sentences being rewritten are sent to ${i.server.label}, with your own ${i.server.label} key, and billed to it. The fact lock still checks every sentence.`;
      return;
    }
    if (i.kind === 't5') hint.textContent = 'T5 rewrites on this computer. Only the scoring leaves it, to Sapling.';
    else if (i.kind === 'claude') hint.textContent = `${i.name} runs in Anthropic's cloud: the sentences being rewritten are sent to Anthropic, with your own Anthropic key, and billed to it. The fact lock still checks every sentence.`;
    else if (i.remote) hint.textContent = `${i.name} runs in ${i.server.label} on another computer: the sentences being rewritten are sent there. The fact lock still checks every sentence.`;
    else hint.textContent = `${i.name} rewrites on this computer, in ${i.server.label}. Only the scoring leaves it, to Sapling. The fact lock still checks every sentence.`;
  }
  function pickRewriter(id) {
    S.rewriter = id;
    updateRewriter();
    closeRwMenu(true);
  }
  function rwItem(id, name, tag, opts = {}) {
    const b = el('button');
    b.type = 'button';
    b.setAttribute('role', 'menuitemradio');
    b.setAttribute('aria-checked', String(id === S.rewriter));
    b.dataset.id = id;
    b.disabled = !!opts.disabled;
    const t = el('span', '', tag);
    if (opts.tone) t.dataset.tone = opts.tone;
    b.append(el('b', '', name), t);
    return b;
  }
  function renderRwMenu() {
    const here = [rwItem('t5', 'T5 paraphraser', 'free')];
    const away = [];
    let found = 0;
    for (const sv of servers()) {
      for (const m of sv.models || []) {
        found += !sv.remote;
        (sv.remote ? away : here).push(rwItem(`${sv.name}:${m}`, m, sv.label, sv.remote ? { tone: 'cloud' } : {}));
      }
    }
    const idle = servers().filter((sv) => !sv.remote && sv.running && !(sv.models || []).length).map((sv) => sv.label);
    const nodes = [el('div', 'rw-group', 'On this computer'), ...here];
    if (!S.catalog) nodes.push(el('p', 'rw-note', 'Looking for local models…'));
    else if (!found) nodes.push(el('p', 'rw-note', idle.length
      ? `${idle.join(' and ')} ${idle.length > 1 ? 'are' : 'is'} running but ${idle.length > 1 ? 'have' : 'has'} no models yet. Download one there and it shows up here.`
      : 'To use a model of your own, start Ollama or LM Studio. Its models show up here.'));
    if (away.length) nodes.push(el('div', 'rw-group', 'Another computer'), ...away);
    nodes.push(el('div', 'rw-group', 'Cloud'));
    for (const id of ['opus', 'sonnet', 'haiku']) {
      nodes.push(rwItem(id, REWRITERS[id], S.claudeKey ? CLAUDE_PRICE[id] : 'needs a key', { disabled: !S.claudeKey }));
    }
    if (S.claudeKey) nodes.push(el('p', 'rw-note', 'Prices are per million tokens. The sentences being rewritten are sent to Anthropic.'));
    else {
      const p = el('p', 'rw-note', 'Claude needs an Anthropic key: run ');
      p.append(el('code', '', './setup.sh --key anthropic'), ' in Terminal.');
      nodes.push(p);
    }
    for (const c of clouds()) {   // one row a service: its models are in its own sheet, however many there are
      const mine = S.rewriter.startsWith(`${c.name}:`);
      const b = el('button', 'rw-cloud');
      b.type = 'button';
      b.setAttribute('role', 'menuitem');
      b.setAttribute('aria-haspopup', 'dialog');
      if (mine) b.setAttribute('aria-current', 'true');
      b.dataset.act = 'cloud';
      b.dataset.name = c.name;
      b.append(el('b', '', `${c.label}…`), el('span', '', mine ? S.rewriter.slice(c.name.length + 1) : c.key ? 'choose a model' : 'needs a key'));
      nodes.push(b);
    }
    const more = el('button', 'rw-more');
    more.type = 'button';
    more.setAttribute('role', 'menuitem');
    more.dataset.act = 'servers';
    more.append(el('b', '', 'Local model servers…'), el('span', '', 'Add one at another address'));
    nodes.push(more);
    rwMenu.replaceChildren(...nodes);
  }
  function placeRwMenu() {
    const r = rwBtn.getBoundingClientRect(), w = rwMenu.offsetWidth, h = rwMenu.offsetHeight;
    const below = r.bottom + 6 + h <= innerHeight || r.top - 6 - h < 0;
    rwMenu.style.left = `${Math.max(8, Math.min(r.left, innerWidth - w - 8))}px`;
    rwMenu.style.top = `${Math.max(8, Math.min(below ? r.bottom + 6 : r.top - 6 - h, innerHeight - h - 8))}px`;
  }
  function closeRwMenu(focusBack) {
    if (rwMenu.hidden) return;
    rwMenu.hidden = true;
    rwBtn.setAttribute('aria-expanded', 'false');
    if (focusBack) rwBtn.focus();
  }
  async function loadCatalog() {
    try {
      const c = await api('/api/rewriters');
      S.catalog = c;
      S.claudeKey = !!c.claude_key;
    } catch (e) { if (!S.catalog) S.catalog = { servers: [] }; }
    updateRewriter();
  }
  async function showRwMenu() {
    if (!rwMenu.hidden) return closeRwMenu(true);
    renderRwMenu();
    rwMenu.hidden = false;
    rwBtn.setAttribute('aria-expanded', 'true');
    placeRwMenu();
    (rwMenu.querySelector('[aria-checked="true"], [aria-current="true"]') || rwMenu.querySelector('button:not(:disabled)')).focus();
    await loadCatalog();   // a model app started since the page loaded shows up now
    if (rwMenu.hidden) return;
    const inMenu = rwMenu.contains(document.activeElement);
    const at = inMenu && document.activeElement.dataset.id, atCloud = inMenu && document.activeElement.dataset.name;
    renderRwMenu();
    placeRwMenu();
    if (inMenu) (rwMenu.querySelector(at ? `[data-id="${CSS.escape(at)}"]` : atCloud ? `[data-name="${CSS.escape(atCloud)}"]` : '.rw-more') || rwMenu.querySelector('button:not(:disabled)')).focus();
  }
  rwBtn.addEventListener('click', showRwMenu);
  rwMenu.addEventListener('click', (e) => {
    const b = e.target.closest('button');
    if (!b || b.disabled) return;
    if (b.dataset.act === 'servers') { closeRwMenu(false); showServers(); }
    else if (b.dataset.act === 'cloud') { closeRwMenu(false); showCloud(b.dataset.name); }
    else pickRewriter(b.dataset.id);
  });
  rwMenu.addEventListener('keydown', (e) => {
    const items = $$('button:not(:disabled)', rwMenu);
    const i = items.indexOf(document.activeElement);
    if (e.key === 'Escape') { e.preventDefault(); closeRwMenu(true); }
    else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      items[(i + (e.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length].focus();
    } else if (e.key === 'Home' || e.key === 'End') {
      e.preventDefault();
      items[e.key === 'Home' ? 0 : items.length - 1].focus();
    } else if (e.key === 'Tab') closeRwMenu(false);
  });
  document.addEventListener('click', (e) => {
    if (!rwMenu.hidden && !rwMenu.contains(e.target) && !rwBtn.contains(e.target)) closeRwMenu(false);
  });
  window.addEventListener('scroll', () => closeRwMenu(false), { passive: true });
  window.addEventListener('resize', () => closeRwMenu(false));

  // the sheet behind a cloud service's row: its models to pick from, or how to add its key
  let cloudAsk = 0;
  async function showCloud(name, fresh) {
    const c = clouds().find((x) => x.name === name);
    if (!c) return;
    const ask = ++cloudAsk;
    const intro = el('p', 'fine', `A model at ${c.label} rewrites in the cloud: the sentences being rewritten are sent to ${c.label} (${c.host}) with your own ${c.label} key, and billed to that key at ${c.label}'s prices. Nothing else is sent. The fact lock still checks every sentence.`);
    if (!c.key) {
      const how = el('p', 'cl-how', `${c.label} needs its own API key first. Make one at ${c.keys_at}, then run `);
      how.append(el('code', '', c.key_cmd), ' in Terminal and paste the key at the hidden prompt. It is saved only in .env in the bench folder, never on this page. A chat subscription such as ChatGPT or Gemini does not include an API key.');
      const again = el('button', 'btn btn-soft', 'I have added the key');
      again.type = 'button';
      again.addEventListener('click', async () => {
        again.disabled = true;
        await loadCatalog();
        showCloud(name, true);
      });
      openSheet(`${c.label} models`, '', [intro, how, again]);
      return;
    }
    const find = el('input', 'cl-find');
    find.type = 'search'; find.placeholder = 'Find a model'; find.autocomplete = 'off'; find.spellcheck = false;
    find.setAttribute('aria-label', `Find a ${c.label} model`);
    const note = el('p', 'cl-msg', `Asking ${c.label} for its models…`);
    note.setAttribute('role', 'status');
    const list = el('div', 'cl-list');
    list.setAttribute('role', 'group');
    list.setAttribute('aria-label', `${c.label} models`);
    list.hidden = true;
    const form = el('form', 'srv-form cl-form');
    form.noValidate = true;
    const fields = el('div', 'fields');
    const typed = el('input');
    typed.name = 'model'; typed.maxLength = 200; typed.placeholder = 'the name the service gives it'; typed.autocomplete = 'off'; typed.spellcheck = false;
    const lt = el('label', '', 'Or type a model name ');
    lt.append(typed);
    const use = el('button', 'btn btn-soft', 'Use this model');
    use.type = 'submit';
    fields.append(lt, use);
    const warn = el('p', 'srv-msg', '');
    warn.setAttribute('role', 'status');
    form.append(fields, warn);
    const choose = (model) => {
      S.rewriter = `${name}:${model}`;
      updateRewriter();
      closeSheet();
      rwBtn.focus();
    };
    form.addEventListener('submit', (e) => {
      e.preventDefault();
      const m = typed.value.trim();
      if (!MODEL_ID.test(m)) { warn.textContent = 'Type the model name exactly as the service writes it, such as the names in its own model list.'; return; }
      choose(m);
    });
    let models = [], order = '';
    const SHOWN = 60;
    const draw = () => {
      const q = find.value.trim().toLowerCase();
      const hits = models.filter((m) => m.toLowerCase().includes(q));
      const current = S.rewriter.startsWith(`${name}:`) ? S.rewriter.slice(name.length + 1) : '';
      list.replaceChildren(...hits.slice(0, SHOWN).map((m) => {
        const b = el('button', 'cl-item', m);
        b.type = 'button';
        b.setAttribute('aria-pressed', String(m === current));
        b.addEventListener('click', () => choose(m));
        return b;
      }));
      list.hidden = !hits.length;
      note.textContent = !models.length ? `${c.label} listed no models to rewrite with. You can still type a model name below.`
        : !hits.length ? 'No model with that in its name.'
        : hits.length > SHOWN ? `${plural(hits.length, 'model')}${order}. Showing the first ${SHOWN}: type to narrow them down.`
        : `${plural(hits.length, 'model')}${q ? '' : order}.`;
    };
    find.addEventListener('input', draw);
    openSheet(`${c.label} models`, '', [intro, find, note, list, form]);
    find.focus();
    let r;
    try {
      r = await api('/api/models', { server: name, fresh: !!fresh });
    } catch (e) {
      if (ask === cloudAsk && note.isConnected) note.textContent = e.message;
      return;
    }
    if (ask !== cloudAsk || !note.isConnected) return;   // closed, or another sheet since
    if (r.state === 'ok') { models = r.models || []; order = r.dated ? ', newest first' : ''; draw(); return; }
    if (r.state === 'nokey') { await loadCatalog(); showCloud(name); return; }
    note.dataset.tone = 'warn';
    if (r.state === 'badkey') {
      note.textContent = `${c.label} refused the key. Replace it: run `;
      note.append(el('code', '', c.key_cmd), ' in Terminal.');
    } else if (r.state === 'off') note.textContent = `Couldn't reach ${c.label}. Check the connection and open this again, or type a model name below.`;
    else note.textContent = `${c.label} didn't send a model list. You can still type a model name below.`;
  }

  // the sheet behind "Local model servers…": what the bench looks for, and one more at another address
  function showServers(msg) {
    const intro = el('p', 'fine', 'A local model runs in a model app on this computer. The bench looks for Ollama and LM Studio at their usual addresses. If your app answers somewhere else, add its address here: any server that takes the OpenAI chat format works. Models you download in the app then show up in the Rewriter menu.');
    const list = el('ul', 'srv-list');
    for (const sv of servers()) {
      const li = el('li');
      const n = (sv.models || []).length;
      const state = el('span', 'srv-state', sv.running ? `Running, ${plural(n, 'model')}` : 'Not answering');
      state.dataset.on = sv.running ? 'yes' : 'no';
      li.append(el('b', '', sv.label + (sv.remote ? ' (another computer)' : '')), el('code', '', sv.url), state);
      if (sv.custom) {
        const x = el('button', 'btn btn-line', 'Remove');
        x.type = 'button';
        x.addEventListener('click', () => changeServers({ action: 'remove', name: sv.name }, x));
        li.append(x);
      }
      list.append(li);
    }
    const form = el('form', 'srv-form');
    form.noValidate = true;
    const fields = el('div', 'fields');
    const name = el('input'), url = el('input');
    name.name = 'name'; name.maxLength = 24; name.placeholder = 'e.g. llamacpp'; name.autocomplete = 'off'; name.spellcheck = false;
    url.name = 'url'; url.maxLength = 300; url.placeholder = 'http://127.0.0.1:8080/v1'; url.autocomplete = 'off'; url.spellcheck = false;
    const ln = el('label', '', 'Name '), lu = el('label', '', 'Address on this computer ');
    ln.append(name); lu.append(url);
    const add = el('button', 'btn btn-soft', 'Add server');
    add.type = 'submit';
    fields.append(ln, lu, add);
    const note = el('p', 'srv-msg', msg || '');
    note.setAttribute('role', 'status');
    form.append(fields, note);
    form.addEventListener('submit', (e) => {
      e.preventDefault();
      const n = name.value.trim().toLowerCase(), u = url.value.trim();
      if (!n || !u) { note.textContent = 'Give the server a short name and its address.'; return; }
      changeServers({ action: 'add', name: n, url: u }, add);
    });
    openSheet('Local model servers', '', [intro, list, form]);
  }
  async function changeServers(body, btn) {
    btn.disabled = true;
    try {
      const c = await api('/api/servers', body);
      S.catalog = c;
      S.claudeKey = !!c.claude_key;
      if (S.rewriter.includes(':') && ![...servers(), ...clouds()].some((s) => s.name === S.rewriter.slice(0, S.rewriter.indexOf(':')))) S.rewriter = 't5';
      updateRewriter();
      showServers(body.action === 'add' ? '' : '');
    } catch (e) {
      btn.disabled = false;
      const note = $('.srv-msg');
      if (note) note.textContent = e.message;
    }
  }

  function runOptions() {
    const box = $('#box');
    const o = { threshold: S.pass / 100, rewriter: rewriterChoice() };
    if (!box.elements.judges.checked) o.judges = false;
    for (const k of ['topk', 'retries']) {
      const v = box.elements[k].value.trim();
      if (v !== '') o[k] = v;
    }
    return o;
  }

  // ---------------------------------------------------------------- the box: text or a file
  const ta = $('#sample');
  const form = $('#box');
  const formMsg = $('#form-msg');

  function say(text, tone = '') {
    formMsg.textContent = text;
    formMsg.dataset.tone = tone;
  }

  function updateCount() {
    if (S.file) {
      $('#count').textContent = `${plural(S.file.words, 'word')} · ${fmtN(S.file.chars)} characters`;
    } else {
      const t = ta.value;
      $('#count').textContent = t.trim() ? `${plural(countWords(t), 'word')} · ${fmtN(countChars(t))} characters` : '0 words';
    }
  }
  let countTimer = 0;
  ta.addEventListener('input', () => { clearTimeout(countTimer); countTimer = setTimeout(updateCount, 120); if (formMsg.dataset.tone === 'bad') say(''); });
  ta.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); form.requestSubmit(); }
  });

  function toB64(u8) {
    let s = '';
    for (let i = 0; i < u8.length; i += 0x8000) s += String.fromCharCode.apply(null, u8.subarray(i, i + 0x8000));
    return btoa(s);
  }

  async function takeFile(f) {
    if (!f) return;
    if (!/\.(txt|md)$/i.test(f.name)) { say(`${f.name} isn't a .txt or .md file. Save the text as .txt and drop that.`, 'bad'); return; }
    if (f.size > MAX_BYTES) { say(`${f.name} is over 4 MB. Split it into smaller samples.`, 'bad'); return; }
    const buf = new Uint8Array(await f.arrayBuffer());
    let text;
    try { text = new TextDecoder('utf-8', { fatal: true }).decode(buf); } catch (e) { say(`${f.name} isn't UTF-8 text. Save it as UTF-8 and try again.`, 'bad'); return; }
    if (!text.trim()) { say(`${f.name} is empty.`, 'bad'); return; }
    S.file = { name: f.name, b64: toB64(buf), words: countWords(text), chars: countChars(text), size: f.size };
    text = null;
    $('#file-name').textContent = f.name;
    $('#file-meta').textContent = `${plural(S.file.words, 'word')} · ${(f.size / 1024).toFixed(1)} KB`;
    $('#file-chip').hidden = false;
    ta.hidden = true;
    say('');
    updateCount();
  }

  function clearFile() {
    S.file = null;
    $('#file-chip').hidden = true;
    ta.hidden = false;
    $('#file').value = '';
    updateCount();
  }
  $('#file-x').addEventListener('click', () => { clearFile(); ta.focus(); });
  $('#file').addEventListener('change', (e) => takeFile(e.target.files[0]));

  let dragDepth = 0;
  const hasFiles = (e) => e.dataTransfer && Array.from(e.dataTransfer.types || []).includes('Files');
  window.addEventListener('dragenter', (e) => { if (!hasFiles(e)) return; e.preventDefault(); dragDepth++; document.body.classList.add('dragging'); });
  window.addEventListener('dragover', (e) => { if (!hasFiles(e)) return; e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; });
  window.addEventListener('dragleave', (e) => { if (!hasFiles(e)) return; dragDepth = Math.max(0, dragDepth - 1); if (!dragDepth) document.body.classList.remove('dragging'); });
  window.addEventListener('drop', (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    dragDepth = 0;
    document.body.classList.remove('dragging');
    takeFile(e.dataTransfer.files[0]);
    $('#top').scrollIntoView({ behavior: 'smooth' });
  });

  function updateGo() {
    const norun = form.elements.norun.checked;
    $('#go-label').textContent = norun ? 'Add the sample' : S.busy ? 'Add it (a run is going)' : 'Run the bench';
  }
  form.elements.norun.addEventListener('change', updateGo);

  function shake() {
    form.classList.remove('shake');
    void form.offsetWidth;
    form.classList.add('shake');
  }

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const els = form.elements;
    const name = els.name.value.trim();
    if (name && !/^(?!.*__)[A-Za-z0-9][A-Za-z0-9_-]{0,39}$/.test(name)) { say('A sample name can use up to 40 letters, digits, - and _, starting with a letter or digit, with no double underscore.', 'bad'); els.name.focus(); return; }
    const payload = { fields: {}, run: !els.norun.checked, options: runOptions() };
    for (const k of ['model', 'genre', 'topic', 'generated_by', 'created', 'source', 'prompt', 'notes']) {
      const v = els[k].value.trim();
      if (v) payload.fields[k] = v;
    }
    if (name) payload.name = name;
    if (S.file) {
      payload.file = { name: S.file.name, b64: S.file.b64 };
    } else {
      if (!ta.value.trim()) { say('Paste a sample or drop a file first.', 'bad'); shake(); ta.focus(); return; }
      payload.text = ta.value;
    }
    const go = $('#go');
    go.disabled = true;
    $('#go-label').textContent = 'Adding';
    say('');
    try {
      const r = await api('/api/add', payload);
      const a = r.added;
      ta.value = '';
      clearFile();
      for (const k of ['model', 'genre', 'topic', 'generated_by', 'created', 'source', 'prompt', 'notes', 'name']) els[k].value = '';
      const tail = r.note ? ' ' + r.note : r.job ? ` Running now, until its AI score drops below ${S.pass}%.` : ' Not run yet: press Run it on its card when you want.';
      say(`${a.name} added: ${plural(a.words, 'word')}, ${fmtN(a.chars)} characters.${tail}`, 'ok');
      toast(`${a.name} added`, r.job ? 'The bench is working on it.' : (r.note || 'Ready when you are.'), 'pass');
      refreshSamples();
      if (r.job) setTimeout(() => $('#run').scrollIntoView({ behavior: 'smooth' }), 350);
    } catch (err) {
      say(err.message, 'bad');
      if (err.data && err.data.existing) addRerunOffer(err.data.existing);
    } finally {
      go.disabled = false;
      updateGo();
    }
  });

  function addRerunOffer(name) {
    const b = el('button', 'btn btn-soft', `Run ${name} again`);
    b.type = 'button';
    b.style.marginLeft = '12px';
    b.style.minHeight = '44px';
    b.addEventListener('click', () => startJob('rerun', name));
    formMsg.append(b);
  }

  // ---------------------------------------------------------------- Sapling credits
  function setMeter(id, left, limit, sub) {
    $('#' + id).textContent = left == null ? '--' : fmtBig(left);
    const bar = $('#' + id + '-bar');
    const frac = left != null && limit ? Math.max(0, Math.min(1, left / limit)) : 0;
    bar.style.transform = `scaleX(${frac.toFixed(4)})`;
    bar.dataset.tone = frac < 0.05 ? 'bad' : frac < 0.15 ? 'low' : '';
    $('#' + id + '-sub').textContent = sub;
  }

  function renderQuota(q) {
    if (!q) return;
    S.quota = q;
    const dot = $('#pill-dot');
    if (!q.ok) {
      dot.dataset.tone = 'bad';
      $('#pill-left').textContent = 'offline';
      $('#pill-u').textContent = '';
      $('#pill').setAttribute('aria-label', 'Sapling credits: unknown right now. Go to the credits section');
      $('#rail-quota').textContent = 'Unknown';
      $('#rail-quota-sub').textContent = q.error || '';
      setMeter('m-day', null, null, q.error || '');
      setMeter('m-month', null, null, '');
      $('#m-runs').textContent = '--';
      $('#m-checked').textContent = q.checked ? `Tried at ${fmtWhen(q.checked)}.` : '';
      return;
    }
    const day = num(q.remaining_day), dayLim = num(q.daily_limit);
    const mon = num(q.remaining_month), monLim = num(q.monthly_quota);
    const main = day != null ? day : mon;
    const mainLim = day != null ? dayLim : monLim;
    $('#pill-left').textContent = fmtBig(main);
    $('#pill-u').textContent = day != null ? 'left today' : 'left this month';
    $('#pill').setAttribute('aria-label', `Sapling credits: ${main == null ? 'no limit reported' : `${fmtBig(main)} characters ${day != null ? 'left today' : 'left this month'}`}. Go to the credits section`);
    const frac = main != null && mainLim ? main / mainLim : 1;
    dot.dataset.tone = q.api_access === false ? 'bad' : frac < 0.15 ? 'low' : 'ok';
    $('#rail-quota-k').textContent = day != null ? 'Sapling today' : 'Sapling this month';
    $('#rail-quota').textContent = main == null ? 'No limit reported' : `${fmtBig(main)} left`;
    $('#rail-quota-sub').textContent = q.api_access === false
      ? `Blocked: ${q.blocked_reason || q.message || 'see Sapling status'}`
      : day != null && q.resets_at ? `Resets ${fmtWhen(q.resets_at)}` : '';
    setMeter('m-day', day, dayLim, day == null ? 'Sapling reports no daily limit for this key.'
      : `${fmtN(q.used_today)} used of ${fmtN(dayLim)}${q.resets_at ? ` · resets ${fmtWhen(q.resets_at)}` : ''}`);
    setMeter('m-month', mon, monLim, mon == null ? 'Sapling reports no monthly quota for this key.'
      : `${fmtN(q.used_month)} used of ${fmtN(monLim)}${q.month_start ? ` · month started ${fmtDay(q.month_start)}` : ''}`);
    const sized = S.samples.filter((s) => s.chars);
    const avg = sized.length ? sized.reduce((a, s) => a + s.chars, 0) / sized.length : 7000;
    const perRound = avg * 1.05;
    const spend = [day, mon].filter((v) => v != null);
    const can = spend.length ? Math.min(...spend) : null;
    $('#m-runs').textContent = can == null ? '--' : fmtN(Math.floor(can / perRound));
    $('#m-runs-sub').textContent = `Rounds of a ${fmtN(avg)}-character sample: each round is one scoring. A run also scores the original once, and twice more after a pass.`;
    $('#m-checked').textContent = q.checked ? `Checked at ${fmtWhen(q.checked)}. Checking is free.` : '';
  }

  async function refreshQuota(fresh) {
    try {
      renderQuota(await api('/api/quota' + (fresh ? '?fresh=1' : '')));
    } catch (e) { /* the offline banner says it */ }
  }
  $('#m-refresh').addEventListener('click', async () => {
    const b = $('#m-refresh');
    b.disabled = true;
    await refreshQuota(true);
    b.disabled = false;
  });

  // ---------------------------------------------------------------- score chart
  // pts: [{label, p, stab}] in order; th: threshold (0-1)
  function drawChart(svg, pts, th, emptyText) {
    const W = 640, H = 280, L = 46, R = 18, T = 18, B = 36;
    svg.replaceChildren();
    if (svg.id === 'chart') drawKey(pts);
    const y = (p) => T + (1 - p) * (H - T - B);
    const slots = Math.max(pts.length - 1, 5);
    const x = (i) => L + (W - L - R) * i / slots;
    const defs = svgEl('defs');
    const grad = svgEl('linearGradient', { id: 'area-g', x1: '0', y1: '0', x2: '0', y2: '1' });
    grad.append(svgEl('stop', { offset: '0', 'stop-color': '#d6f08c', 'stop-opacity': '0.22' }),
      svgEl('stop', { offset: '1', 'stop-color': '#d6f08c', 'stop-opacity': '0' }));
    defs.append(grad);
    svg.append(defs);
    svg.append(svgEl('rect', { class: 'zone-ai', x: L, y: y(1), width: W - L - R, height: y(th) - y(1) }));
    svg.append(svgEl('rect', { class: 'zone-human', x: L, y: y(th), width: W - L - R, height: y(0) - y(th) }));
    for (const g of [0, 0.25, 0.5, 0.75, 1]) {
      svg.append(svgEl('line', { class: 'grid-l', x1: L, x2: W - R, y1: y(g), y2: y(g) }));
      const t = svgEl('text', { class: 'axis-t', x: L - 10, y: y(g) + 3.5, 'text-anchor': 'end' });
      t.textContent = Math.round(g * 100) + '%';
      svg.append(t);
    }
    svg.append(svgEl('line', { class: 'th-l', x1: L, x2: W - R, y1: y(th), y2: y(th) }));
    const tt = svgEl('text', { class: 'th-t', x: W - R, y: y(th) - 7, 'text-anchor': 'end' });
    tt.textContent = `HUMAN BELOW ${Math.round(th * 100)}%`;
    svg.append(tt);
    if (!pts.length) {
      const e = svgEl('text', { class: 'empty-t', x: (L + W - R) / 2, y: H / 2 - 8, 'text-anchor': 'middle' });
      e.textContent = emptyText || 'Scores show up here, one point per round.';
      svg.append(e);
      return;
    }
    const d = pts.map((p, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${y(p.p).toFixed(1)}`).join(' ');
    svg.append(svgEl('path', { class: 'area', d: `${d} L${x(pts.length - 1).toFixed(1)},${y(0)} L${x(0)},${y(0)} Z`, fill: 'url(#area-g)' }));
    svg.append(svgEl('path', { class: 'ln', d }));
    pts.forEach((p, i) => {
      const last = i === pts.length - 1;
      const cls = p.stab ? 'pt pt-stab' : p.p < th ? 'pt pt-human' : 'pt pt-ai';
      svg.append(svgEl('circle', { class: cls + (last ? ' pt-last' : ''), cx: x(i), cy: y(p.p), r: last ? 6 : 4.5 }));
      const lt = svgEl('text', { class: 'axis-t', x: x(i), y: H - B + 20, 'text-anchor': 'middle' });
      lt.textContent = p.label;
      svg.append(lt);
    });
    const lp = pts[pts.length - 1];
    const vt = svgEl('text', { class: 'val-t', x: x(pts.length - 1), y: y(lp.p) - 14, 'text-anchor': pts.length > 1 ? 'middle' : 'start' });
    vt.textContent = pct(lp.p) + '%';
    // the judges: dashed lines under the Sapling line (they score, they don't steer)
    const first = svg.querySelector('.area');
    JUDGES.forEach(([id], n) => {
      const js = pts.map((p, i) => [i, p.j && typeof p.j[id] === 'number' ? p.j[id] : null]).filter((q) => q[1] != null);
      if (!js.length) return;
      const g = svgEl('g');
      g.append(svgEl('path', { class: `ln-j ln-j${n}`, d: js.map(([i, v], k) => `${k ? 'L' : 'M'}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(' ') }));
      js.forEach(([i, v]) => g.append(svgEl('circle', { class: `pt-j pt-j${n}`, cx: x(i), cy: y(v), r: 3 })));
      svg.insertBefore(g, first);
    });
    svg.append(vt);
  }

  // the key under the big chart, shown once a judge has scored
  function drawKey(pts) {
    const key = $('#chart-key');
    const seen = JUDGES.filter(([id]) => pts.some((p) => p.j && typeof p.j[id] === 'number'));
    key.hidden = !seen.length;
    if (!seen.length) return;
    const item = (cls, text) => { const s = el('span'); s.append(el('i', cls), document.createTextNode(text)); return s; };
    key.replaceChildren(item('', 'Sapling (steers the rewriting)'),
      ...seen.map(([id, label]) => item(`k-j k-j${JUDGES.findIndex((j) => j[0] === id)}`, `${label} (judge on this Mac)`)));
  }
  function judgesText(a, b) {
    const parts = JUDGES.filter(([id]) => a && b && typeof a[id] === 'number' && typeof b[id] === 'number')
      .map(([id, label]) => `${label} ${pct(a[id])}% to ${pct(b[id])}%`);
    return parts.length ? ` Judges: ${parts.join(', ')}.` : '';
  }

  function historyPoints(h) {
    const pts = [];
    let stab = 0;
    for (const r of h.rounds || []) {
      if (r.noop || r.ai_prob == null) continue;
      if (r.round === 'stability') { stab++; pts.push({ label: 'R' + stab, p: r.ai_prob, stab: true }); }
      else pts.push({ label: String(r.round), p: r.ai_prob, stab: false, j: r.judges || null });
    }
    return pts;
  }

  function drawSpark(svg, pts, th) {
    const W = 300, H = 54, P = 5;
    svg.replaceChildren();
    if (!pts.length) return;
    const y = (p) => P + (1 - p) * (H - 2 * P);
    const x = (i) => P + (W - 2 * P) * (pts.length === 1 ? 0.5 : i / (pts.length - 1));
    svg.append(svgEl('line', { class: 's-th', x1: 0, x2: W, y1: y(th), y2: y(th) }));
    if (pts.length > 1) svg.append(svgEl('path', { class: 's-ln', d: pts.map((p, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${y(p.p).toFixed(1)}`).join(' ') }));
    pts.forEach((p, i) => svg.append(svgEl('circle', { class: 's-pt', cx: x(i), cy: y(p.p), r: 2.6 })));
  }

  // ---------------------------------------------------------------- live run panel
  const Live = {
    reset(title, cmd) {
      S.live = { sample: null, current: null, pts: [], th: S.pass / 100, max: ROUND_CEILING, round: null, chars: null, lock: [0, 0], damage: null, results: [], lastMsg: null, stopping: false, stopped: null, stoppedSample: null, events: 0, rechecks: 0, done: null, started: null };
      $('#live-title').textContent = title;
      $('#live-cmd').textContent = cmd || '';
      $('#run-list').replaceChildren();
      this.offer(null);
      this.score(null);
      this.stats();
      drawChart($('#chart'), [], S.pass / 100);
    },
    badge(tone, text) { const b = $('#live-badge'); b.dataset.tone = tone; b.textContent = text; },
    status(text) { $('#status').textContent = text; },
    offer(name) {
      // the run panel's Open final text button, for the sample it last finished
      const b = $('#open-final');
      b.hidden = !name;
      b.dataset.sample = name || '';
      b.textContent = name ? `Open ${name}'s final text` : 'Open final text';
    },
    score(p) {
      const L = S.live;
      $('#score-n').textContent = p == null ? '--' : pct(p);
      $('#score').dataset.tone = p == null ? 'idle' : p < L.th ? 'human' : 'ai';
      $('#score-sub').textContent = `Human below ${Math.round(L.th * 100)}%`;
    },
    stats(seconds) {
      const L = S.live;
      $('#st-round').replaceChildren(document.createTextNode(L.round == null ? '--' : String(L.round)), ...(L.round == null ? [] : [el('small', '', `of ${L.max} at most`)]));
      $('#st-chars').textContent = fmtN(L.chars);
      if (seconds !== undefined) $('#st-time').textContent = fmtSecs(seconds);
      const [rw, kept] = L.lock;
      $('#st-lock').replaceChildren(document.createTextNode(L.round ? plural(rw, 'sentence') : '--'), ...(L.round ? [el('small', '', `rewritten, ${fmtN(kept)} kept as written`)] : []));
      const d = L.damage;
      if (!d) $('#st-damage').textContent = '--';
      else {
        const total = d.numbers + d.names + d.junk;
        $('#st-damage').replaceChildren(document.createTextNode(total ? 'Some' : 'None'), el('small', '', `${d.numbers} numbers · ${d.names} names · ${d.junk} junk`));
      }
    },
    line(text) {
      const pre = $('#log');
      const atEnd = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 30;
      pre.append(document.createTextNode(text + '\n'));
      if (pre.childNodes.length > 2500) for (let i = 0; i < 500; i++) pre.firstChild.remove();
      if (atEnd) pre.scrollTop = pre.scrollHeight;
    },
    note(text, tone, label) {
      const li = el('li');
      if (tone) li.dataset.tone = tone;
      li.append(el('b', '', label || ''), document.createTextNode(text));
      $('#run-list').append(li);
    },
    begin(job, replay) {
      S.job = job;
      this.reset(job.label, job.cmd);
      S.live.started = job.started;
      $('#log').textContent = '';
      $('#run-h').textContent = 'Live run';
      $('#run-sub').textContent = 'Each round shows up here as Sapling scores it.';
      if (job.ended) return;
      this.badge('run', 'Running');
      this.status('Starting the bench.');
      setBusy(true);
      startClock();
      if (!replay) $('#run').scrollIntoView({ behavior: 'smooth' });
    },
    event(ev, replay) {
      const L = S.live;
      if (ev.kind === 'quota') { renderQuota({ ok: true, ...ev, checked: new Date().toISOString() }); return; }
      if (ev.kind === 'added') { refreshSamples(); return; }
      if (!L) return;
      L.events++;
      switch (ev.kind) {
        case 'sample':
          L.sample = ev.sample; L.current = ev.sample; L.resuming = !!ev.resuming; L.pts = []; L.th = ev.threshold ?? 0.5; L.max = ev.max_rounds ?? ROUND_CEILING;
          if (!L.stopping) this.badge('run', 'Running');
          L.round = null; L.chars = null; L.lock = [0, 0]; L.damage = null;
          $('#live-title').textContent = ev.resuming ? `${ev.sample}, picking up where it stopped` : ev.sample;
          this.score(null); this.stats();
          drawChart($('#chart'), [], L.th);
          this.status(ev.resuming ? `${ev.sample}: picking up from its last saved round, with the pass line it started with (${linePct(L.th)}%).` : `${ev.sample}: ${plural(ev.words, 'word')}, passing below ${linePct(L.th)}%. Scoring the original on Sapling.`);
          markLiveCard();
          if (ev.resuming) {
            // the rounds scored before the stop are in the same run's log: put them on the chart first
            const name = ev.sample;
            history(name).then((h) => {
              const L2 = S.live;
              if (!L2 || L2.sample !== name) return;
              const old = historyPoints(h);
              const seen = new Set(old.map((p) => p.label));
              L2.pts = old.concat(L2.pts.filter((p) => !seen.has(p.label)));
              const last = L2.pts[L2.pts.length - 1];
              if (last) this.score(last.p);
              drawChart($('#chart'), L2.pts, L2.th);
            }).catch(() => {});
          }
          break;
        case 'rewriting':
          this.status(`Rewriting round ${ev.round}. The fact lock checks every sentence.`);
          railRunning(`Round ${ev.round}`);
          break;
        case 'score': {
          if (ev.round === 'stability') L.pts.push({ label: 'R' + ev.n, p: ev.ai_prob, stab: true });
          else {
            L.pts.push({ label: String(ev.round), p: ev.ai_prob, stab: false, j: ev.judges || null });
            L.round = ev.round;
            if (ev.rewritten != null) { L.lock[0] += ev.rewritten; L.lock[1] += ev.kept; }
            if (ev.numbers_changed != null) L.damage = { numbers: ev.numbers_changed, names: ev.names_lost, junk: ev.junk };
          }
          L.chars = ev.cum_chars;
          this.score(ev.ai_prob);
          this.stats();
          drawChart($('#chart'), L.pts, L.th);
          const human = ev.ai_prob < L.th;
          if (ev.round === 'stability') this.status(`Re-score ${ev.n}: ${pct(ev.ai_prob)}%. Checking that the pass holds.`);
          else if (ev.round === 0) this.status(`The original scored ${pct(ev.ai_prob)}%. ${human ? 'It already reads human.' : 'Starting the rewrites.'}`);
          else this.status(`Round ${ev.round}: ${pct(ev.ai_prob)}%. ${human ? 'It reads human now.' : ev.round >= L.max ? `That was round ${L.max}, the most a run takes.` : 'Still reads AI.'}`);
          railRunning(`${ev.round === 'stability' ? 'Re-score' : 'Round ' + ev.round}: ${pct(ev.ai_prob)}%`);
          break;
        }
        case 'noop':
          this.status(`Attempt ${ev.attempt} came back unchanged, so it doesn't count as a round. Trying again.`);
          break;
        case 'result': {
          L.results.push(ev);
          L.round = ev.rounds; L.chars = ev.chars;
          L.damage = { numbers: ev.numbers_changed, names: ev.names_lost, junk: ev.junk };
          this.score(ev.prob_final);   // the recorded final: without a pass, the lowest score, not the last
          this.stats(ev.seconds);
          const dmg = ev.numbers_changed + ev.names_lost + ev.junk;
          const span = `${pct(ev.prob_start)}% to ${pct(ev.prob_final)}%`;
          let tone, msg;
          if (ev.passed === 'yes') { tone = 'pass'; msg = `Passed in ${plural(ev.rounds, 'round')}: ${span}, no facts changed.`; }
          else if (ev.detector_pass === 'yes') { tone = 'warn'; msg = `Reads human (${span}) but ${dmg} ${dmg === 1 ? 'fact' : 'facts'} changed, so it doesn't count as a pass.`; }
          else {
            tone = 'fail';
            const kept = ev.best_round == null || ev.best_round === ev.rounds ? ''
              : ` The final text is ${ev.best_round === 0 ? 'the original' : `round ${ev.best_round}`}, its lowest score.`;
            if (ev.stop === 'stalled') msg = `Stopped after ${plural(ev.rounds, 'round')}: ${STALL_ROUNDS} in a row didn't beat its lowest score, ${pct(ev.prob_final)}%.${kept}`;
            else if (ev.stop === 'ceiling') msg = `Stopped at ${plural(ev.rounds, 'round')}, the most a run takes. Its lowest score was ${pct(ev.prob_final)}%.${kept}`;
            else if (ev.stop === 'noop') msg = `Stopped after ${plural(ev.rounds, 'round')}: the rewriter stopped changing the text. Its lowest score was ${pct(ev.prob_final)}%.${kept}`;
            else msg = `Still reads AI after ${plural(ev.rounds, 'round')}: ${span}.`;
          }
          msg += judgesText(ev.judges_start, ev.judges_final);
          if (ev.usd != null && ev.usd !== '') msg += ` ${REWRITERS[ev.rewriter] || 'Claude'} cost about $${Number(ev.usd).toFixed(2)}.`;
          else if (ev.rewriter && !REWRITERS[ev.rewriter]) msg += ` Rewritten by ${rewriterName(ev.rewriter)}.`;
          L.lastMsg = { tone: tone === 'warn' ? 'warn' : tone, badge: ev.passed === 'yes' ? 'Passed' : ev.detector_pass === 'yes' ? 'Facts changed' : 'Not passed', text: `${ev.sample}: ${msg}` };
          L.current = null;
          this.offer(ev.sample);
          if (!L.stopping) { this.badge(L.lastMsg.tone, L.lastMsg.badge); this.status(L.lastMsg.text); }
          if (!replay) refreshSamples();
          this.note(msg, tone === 'warn' ? 'fail' : tone, ev.sample);
          if (!replay) {
            toast(`${ev.sample} ${ev.passed === 'yes' ? 'passed' : 'finished'}`, msg, tone === 'warn' ? 'warn' : tone);
            if (ev.passed === 'yes') mesh().pulse();
          }
          break;
        }
        case 'recheck':
          L.rechecks++;
          this.note(`Re-check: ${pct(ev.ai_prob)}% (${ev.verdict}), ${Number(ev.hours).toFixed(1)}h after the pass.`, ev.verdict === 'human' ? 'pass' : 'fail', ev.sample);
          this.status(`Re-checked ${ev.sample}: ${pct(ev.ai_prob)}% (${ev.verdict}).`);
          break;
        case 'skip':
          this.note(ev.reason === 'already run' ? 'Already run, so skipped. Use Run it again on its card.' : ev.reason === 'already recorded' ? 'Its last run was already recorded, so nothing was run again.' : `Skipped: ${ev.reason}.`, '', ev.sample);
          if (L.current === ev.sample) L.current = null;
          break;
        case 'stopping':
          L.stopping = true;
          stopButtonSent();
          this.badge('warn', 'Stopping');
          this.status('Stopping after the step in progress, before the next Sapling call.');
          break;
        case 'stopped': {
          L.stopped = ev.reason;
          L.stoppedSample = L.current;
          this.badge('warn', 'Stopped');
          this.status(this.stoppedText());
          if (!replay) toast('Run stopped', ev.reason === 'stopped by you' ? 'Stopped at a safe point.' : ev.reason, 'warn');
          break;
        }
        case 'done':
          L.done = ev.spent;
          break;
        default:
          break;
      }
    },
    stoppedText() {
      // "Resume" only when a checkpoint was really left: a run stopped before its first score has none
      const L = S.live;
      const head = L.stopped === 'stopped by you' ? 'Stopped, as you asked.' : `Stopped: ${L.stopped}.`;
      const s = L.stoppedSample && S.samples.find((x) => x.name === L.stoppedSample);
      if (!s) return head;
      // scored in this run (or resumed): bench.py checkpoints after every score, so there is a checkpoint
      const saved = s.paused || L.resuming || L.pts.length > 0;
      return saved
        ? `${head} Progress is saved after every scored round; Resume on its card picks up from there.`
        : `${head} ${s.name} hadn't been scored yet, so there's nothing to resume.`;
    },
    end(job, replay) {
      const L = S.live;
      S.job = job;
      stopClock();
      setBusy(false);
      if (!L) return;
      $('#st-time').textContent = fmtSecs((job.ended || Date.now() / 1000) - job.started);
      if (!L.stopped && job.stopped && job.code !== 0) {
        // stopped before bench.py could say so (very early, or ended by the page's last resort)
        L.stopped = 'stopped by you';
        L.stoppedSample = L.current;
        this.badge('warn', 'Stopped');
        if (!replay) toast('Run stopped', 'Stopped at a safe point.', 'warn');
      }
      if (L.stopped) this.status(this.stoppedText());
      else if (job.code !== 0) {
        this.badge('fail', 'Error');
        this.status(`The run ended with an error (exit code ${job.code}). The run log below says why.`);
        if (!replay) toast('Run ended with an error', 'Open the run log for the reason.', 'bad');
      } else if (!L.results.length) {
        this.badge('idle', 'Done');
        const bits = [];
        if (L.rechecks) bits.push(`${plural(L.rechecks, 're-check')} done`);
        this.status(`Done. ${job.label === 'Run everything new' ? 'No new samples to run.' : ''} ${bits.join(', ')}${L.done != null ? ` Spent ${fmtN(L.done)} characters.` : ''}`.replace(/\s+/g, ' ').trim());
        if (!replay) toast('Done', job.label, '');
      } else {
        // finished on its own, also when Stop came after the last Sapling call
        if (L.lastMsg) { this.badge(L.lastMsg.tone, L.lastMsg.badge); this.status(L.lastMsg.text); }
        if (L.done != null) this.status($('#status').textContent + ` Spent ${fmtN(L.done)} characters this run.`);
      }
      if (!replay) {
        refreshSamples().then(() => { if (S.live === L && L.stopped) this.status(this.stoppedText()); });
        refreshQuota(true);
      }
    },
  };

  let clock = 0;
  function startClock() {
    stopClock();
    const tick = () => { if (S.live && S.live.started) $('#st-time').textContent = fmtSecs(Date.now() / 1000 - S.live.started); };
    tick();
    clock = setInterval(tick, 1000);
  }
  function stopClock() { clearInterval(clock); clock = 0; }

  function setBusy(b) {
    S.busy = b;
    $('#stop').hidden = !b;
    $('#stop').disabled = false;
    $('#stop').textContent = 'Stop the run';
    $$('.cmd[data-job]').forEach((c) => { c.disabled = b; });
    $$('.card [data-act="run"], .card [data-act="rerun"]').forEach((c) => { c.disabled = b; });
    mesh().setEnergy(b ? 1.7 : 1);
    updateGo();
    if (b) railRunning('Starting'); else railIdle();
  }

  function railRunning(sub) {
    const s = $('#rail-state');
    s.replaceChildren(el('span', 'live-dot'), document.createTextNode(S.live && S.live.sample ? `Running ${S.live.sample}` : 'Running'));
    s.dataset.tone = 'run';
    $('#rail-state-sub').textContent = sub || '';
  }
  function railIdle() {
    const s = $('#rail-state');
    s.textContent = 'Idle';
    s.dataset.tone = '';
    $('#rail-state-sub').textContent = 'Ready for a sample';
  }

  function stopButtonSent() {
    const b = $('#stop');
    b.disabled = true;
    b.textContent = 'Stopping…';
  }
  $('#stop').addEventListener('click', async () => {
    const b = $('#stop');
    b.disabled = true;
    try {
      await api('/api/stop', {});
      if (S.busy && S.live && !S.live.stopped) { stopButtonSent(); Live.status('Stopping at the next safe point.'); }
    } catch (e) { toast('Could not stop', e.message, 'bad'); b.disabled = false; }
  });

  async function startJob(action, sample) {
    try {
      const body = { action };
      if (sample) body.sample = sample;
      if (action !== 'recheck') body.options = runOptions();
      await api('/api/run', body);
    } catch (e) { toast("Couldn't start that", e.message, 'bad'); }
  }

  // ---------------------------------------------------------------- last run (shown before anything runs)
  async function showLastRun() {
    if (S.job) return;
    const done = S.samples.filter((s) => s.last && s.last.timestamp).sort((a, b) => a.last.timestamp.localeCompare(b.last.timestamp));
    const s = done[done.length - 1];
    if (!s) { Live.reset('No run yet', ''); Live.badge('idle', 'Idle'); Live.status('Paste a sample above and press Run the bench.'); return; }
    let h;
    try { h = await history(s.name); } catch (e) { return; }
    if (S.job) return;
    const last = s.last;
    Live.reset(`Last run · ${s.name}`, '');
    $('#run-h').textContent = 'Last run';
    $('#run-sub').textContent = 'The most recent finished run. A new run replaces this view live.';
    const L = S.live;
    L.th = (h.config && h.config.threshold) || 0.5;
    L.max = (h.config && h.config.max_rounds) || ROUND_CEILING;
    L.pts = historyPoints(h);
    L.round = num(last.rounds_used);
    L.chars = num(last.chars_used);
    const fl = h.final && h.final.fact_lock;
    if (fl) L.lock = [(fl.accepted_first_try || 0) + (fl.accepted_after_retry || 0), fl.kept_original || 0];
    L.damage = { numbers: num(last.numbers_changed) || 0, names: num(last.names_lost) || 0, junk: num(last.junk_fragments) || 0 };
    Live.score(num(last.prob_final));
    Live.stats(num(last.seconds_active));
    drawChart($('#chart'), L.pts, L.th);
    const passed = last.passed === 'yes', det = last.detector_pass === 'yes';
    Live.badge(passed ? 'pass' : det ? 'warn' : 'fail', passed ? 'Passed' : det ? 'Facts changed' : 'Not passed');
    Live.offer(s.output ? s.name : null);
    Live.status(`${s.name} ${passed ? 'passed' : det ? 'read human but changed facts' : 'still read AI'} after ${plural(L.round || 0, 'round')}, on ${fmtDay(last.timestamp)}: ${pct(num(last.prob_start))}% to ${pct(num(last.prob_final))}%.`);
  }

  // ---------------------------------------------------------------- samples
  async function history(name) {
    const h = await api('/api/history?sample=' + encodeURIComponent(name));
    S.histories[name] = h;
    return h;
  }

  function heldText(s) {
    const last = s.last;
    if (!last || last.detector_pass !== 'yes') return '';
    const checks = (s.rechecks || []).filter((c) => c.hours != null && c.ai_prob != null).sort((a, b) => a.hours - b.hours);
    if (!checks.length) return 'not re-checked yet';
    const th = (S.histories[s.name] && S.histories[s.name].config && S.histories[s.name].config.threshold) || 0.5;
    const flip = checks.find((c) => c.ai_prob >= th);
    const span = (h) => (h < 0.05 ? 'right after the pass' : h < 48 ? `${h.toFixed(1)}h after the pass` : `${(h / 24).toFixed(1)} days after the pass`);
    if (!flip) return `still human ${span(checks[checks.length - 1].hours)} (${plural(checks.length, 'check')})`;
    return flip.hours < 0.05 ? 'flipped back to AI on an immediate re-score' : `flipped back to AI ${span(flip.hours)}`;
  }

  function sampleState(s) {
    if (S.busy && S.live && S.live.current === s.name) return ['run', 'Running'];
    if (s.paused) return ['warn', 'Paused'];
    if (!s.last) return ['idle', 'Not run yet'];
    if (s.last.passed === 'yes') return ['pass', 'Passed'];
    if (s.last.detector_pass === 'yes') return ['warn', 'Facts changed'];
    return ['fail', 'Still reads AI'];
  }

  function renderCards() {
    const box = $('#cards');
    box.replaceChildren();
    $('#cards-empty').hidden = S.samples.length > 0;
    const list = S.samples.slice().reverse();
    for (const s of list) {
      const card = el('article', 'card');
      card.dataset.sample = s.name;
      const [tone, label] = sampleState(s);
      if (tone === 'run') card.classList.add('is-live');
      const head = el('div', 'card-head');
      const badge = el('span', 'badge', label);
      badge.dataset.tone = tone;
      head.append(el('h3', 'card-name', s.name), badge);
      card.append(head);

      const last = s.last;
      const score = el('div', 'card-score');
      if (last) {
        const arrow = svgEl('svg', { class: 'arrow', viewBox: '0 0 22 12', 'aria-hidden': 'true' });
        arrow.append(svgEl('path', { d: 'M1 6h18M15 2l4 4-4 4' }));
        const to = el('span', 'to', pct(num(last.prob_final)) + '%');
        to.dataset.tone = last.detector_pass === 'yes' ? 'human' : 'ai';
        score.append(el('span', 'from', pct(num(last.prob_start)) + '%'), arrow, to);
      } else {
        score.append(el('span', 'none', s.paused ? 'Stopped partway. Resume picks up where it stopped.' : 'Waiting for its first run.'));
      }
      card.append(score);

      const spark = svgEl('svg', { class: 'spark', viewBox: '0 0 300 54', preserveAspectRatio: 'none', 'aria-hidden': 'true' });
      card.append(spark);
      if (last || s.paused) {
        const h = S.histories[s.name];
        const paint = (hh) => drawSpark(spark, historyPoints(hh), (hh.config && hh.config.threshold) || 0.5);
        if (h) paint(h); else history(s.name).then(paint).catch(() => {});
      }

      const facts = el('dl', last ? 'card-facts' : 'card-facts is-plan');
      const fact = (k, v) => { const d = el('div'); d.append(el('dt', '', k), el('dd', '', v)); facts.append(d); };
      if (last) {
        const dmg = (num(last.numbers_changed) || 0) + (num(last.names_lost) || 0) + (num(last.junk_fragments) || 0);
        fact('Rounds', last.rounds_used || '0');
        fact('Characters', fmtN(num(last.chars_used)));
        fact('Time', fmtSecs(num(last.seconds_active)));
        fact('Damage', dmg ? `${dmg} found` : 'None');
      } else {
        fact('Words', fmtN(s.words));
        fact('Characters', fmtN(s.chars));
        fact('Per round', fmtBig(s.chars * 1.05));
        fact('Provenance', s.provenance);
      }
      card.append(facts);

      const bits = [`${plural(s.words, 'word')}`];
      if (s.added) bits.push(`added ${fmtDay(s.added)}`);
      if (last) bits.push(`${plural(s.runs, 'run')}`);
      const note = el('p', 'card-note', bits.join(' · '));
      const held = heldText(s);
      if (held) { note.append(document.createTextNode(' · held: ')); note.append(el('b', '', held)); }
      card.append(note);

      const acts = el('div', 'card-actions');
      const mk = (cls, text, act) => { const b = el('button', 'btn ' + cls, text); b.type = 'button'; b.dataset.act = act; b.setAttribute('aria-label', `${text}: ${s.name}`); acts.append(b); return b; };
      if (!last || s.paused) mk('btn-soft', s.paused ? 'Resume it' : 'Run it', 'run');
      else mk('btn-soft', 'Run it again', 'rerun');
      if (last || s.paused) mk('btn-line', 'Round table', 'table');
      if (s.output) {
        const b = mk('btn-line has-menu', 'Open final text', 'open');
        b.setAttribute('aria-haspopup', 'menu');
        b.setAttribute('aria-expanded', 'false');
      }
      acts.querySelectorAll('[data-act="run"], [data-act="rerun"]').forEach((b) => { b.disabled = S.busy; });
      card.append(acts);
      box.append(card);
    }
    renderRailLast();
  }

  function markLiveCard() {
    // the running card says Running; every other card shows its own state again
    $$('.card').forEach((c) => {
      const live = S.busy && S.live && c.dataset.sample === S.live.current;
      c.classList.toggle('is-live', live);
      const s = S.samples.find((x) => x.name === c.dataset.sample);
      if (!live && !s) return;
      const [tone, label] = live ? ['run', 'Running'] : sampleState(s);
      const b = c.querySelector('.badge');
      b.dataset.tone = tone;
      b.textContent = label;
    });
  }

  function renderRailLast() {
    const done = S.samples.filter((s) => s.last && s.last.timestamp).sort((a, b) => a.last.timestamp.localeCompare(b.last.timestamp));
    const s = done[done.length - 1];
    const b = $('#rail-last');
    if (!s) { b.textContent = 'None yet'; b.dataset.tone = ''; $('#rail-last-sub').textContent = ''; return; }
    const passed = s.last.passed === 'yes';
    b.textContent = `${s.name} ${passed ? 'passed' : s.last.detector_pass === 'yes' ? 'changed facts' : 'still reads AI'}`;
    b.dataset.tone = passed ? 'pass' : 'fail';
    $('#rail-last-sub').textContent = `${pct(num(s.last.prob_start))}% to ${pct(num(s.last.prob_final))}% · ${plural(num(s.last.rounds_used) || 0, 'round')}`;
  }

  $('#cards').addEventListener('click', (e) => {
    const b = e.target.closest('button[data-act]');
    if (!b) return;
    const name = b.closest('.card').dataset.sample;
    if (b.dataset.act === 'table') openTable(name);
    else if (b.dataset.act === 'open') showOpenMenu(name, b);
    else startJob(b.dataset.act, name);
  });

  let samplesTimer = 0;
  let samplesWaiting = [];
  function refreshSamples() {
    clearTimeout(samplesTimer);
    return new Promise((resolve) => {
      samplesWaiting.push(resolve);
      samplesTimer = setTimeout(async () => {
        const waiting = samplesWaiting;
        samplesWaiting = [];
        try {
          const r = await api('/api/samples');
          S.samples = r.samples;
          S.histories = {};
          renderCards();
          renderQuota(S.quota);
          if (!S.job) showLastRun();
        } catch (e) { /* offline banner */ }
        waiting.forEach((w) => w());
      }, 150);
    });
  }

  // ---------------------------------------------------------------- the sheet: command output and round tables
  const sheet = $('#sheet');
  function openSheet(title, cmd, body) {
    $('#sheet-h').textContent = title;
    $('#sheet-cmd').textContent = cmd || '';
    $('#sheet-body').replaceChildren(...body);
    if (!sheet.open) sheet.showModal();
  }
  // closing clears the sheet, so a final text shown in it goes with it (the close event alone can come late)
  function closeSheet() { sheet.close(); $('#sheet-body').replaceChildren(); }
  $('#sheet-x').addEventListener('click', closeSheet);
  sheet.addEventListener('click', (e) => { if (e.target === sheet) closeSheet(); });
  sheet.addEventListener('cancel', () => $('#sheet-body').replaceChildren());   // Escape
  sheet.addEventListener('close', () => { if (!sheet.open) $('#sheet-body').replaceChildren(); });

  // ---------------------------------------------------------------- Open final text: a .txt file, or on this page
  const IS_MAC = /Mac/.test(navigator.userAgent);
  const openMenu = $('#open-menu');
  let menuFor = null;   // { name, btn } while the menu is open
  $('#open-menu-app').textContent = IS_MAC ? 'Opens in TextEdit, read-only' : 'Opens in your text editor, read-only';

  function closeOpenMenu(focusBack) {
    if (!menuFor) return;
    openMenu.hidden = true;
    menuFor.btn.setAttribute('aria-expanded', 'false');
    if (focusBack) menuFor.btn.focus();
    menuFor = null;
  }
  function showOpenMenu(name, btn) {
    const again = menuFor && menuFor.btn === btn;
    closeOpenMenu(false);
    if (again) return;   // a second press closes it
    menuFor = { name, btn };
    btn.setAttribute('aria-expanded', 'true');
    openMenu.hidden = false;
    const r = btn.getBoundingClientRect(), w = openMenu.offsetWidth, h = openMenu.offsetHeight;
    const below = r.bottom + 6 + h <= innerHeight || r.top - 6 - h < 0;
    openMenu.style.left = `${Math.max(8, Math.min(r.left, innerWidth - w - 8))}px`;
    openMenu.style.top = `${below ? r.bottom + 6 : r.top - 6 - h}px`;
    openMenu.querySelector('button').focus();
  }
  openMenu.addEventListener('click', (e) => {
    const b = e.target.closest('button[data-how]');
    if (!b || !menuFor) return;
    const { name, btn } = menuFor;
    closeOpenMenu(false);
    if (b.dataset.how === 'page') showFinal(name, btn);
    else openFinal(name, btn);
  });
  openMenu.addEventListener('keydown', (e) => {
    const items = $$('button', openMenu);
    const i = items.indexOf(document.activeElement);
    if (e.key === 'Escape') { e.preventDefault(); closeOpenMenu(true); }
    else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      items[(i + (e.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length].focus();
    } else if (e.key === 'Tab') closeOpenMenu(false);
  });
  document.addEventListener('click', (e) => {
    if (menuFor && !openMenu.contains(e.target) && !menuFor.btn.contains(e.target)) closeOpenMenu(false);
  });
  window.addEventListener('scroll', () => closeOpenMenu(false), { passive: true });
  window.addEventListener('resize', () => closeOpenMenu(false));

  async function showFinal(name, btn) {
    // the one place the page shows sample text: a final text the person asked to read here
    if (btn) btn.disabled = true;
    try {
      const r = await api('/api/final', { sample: name });
      const pre = el('pre', 'final-text', r.text);
      pre.tabIndex = 0;
      const copy = el('button', 'btn btn-line', 'Copy text');
      copy.type = 'button';
      copy.addEventListener('click', async () => {
        try {
          await navigator.clipboard.writeText(r.text);
          toast('Copied', `${name}'s final text is on the clipboard.`, 'pass');
        } catch (e) {   // no clipboard access: select it for the keyboard instead
          const range = document.createRange();
          range.selectNodeContents(pre);
          getSelection().removeAllRanges();
          getSelection().addRange(range);
          toast('Text selected', `Press ${IS_MAC ? '\u2318C' : 'Ctrl+C'} to copy it.`, '');
        }
      });
      const bar = el('div', 'final-bar');
      bar.append(el('span', 'final-meta', `${plural(r.words, 'word')} · ${fmtN(r.chars)} characters · read-only`), copy);
      openSheet(`${name}'s final text`, r.file, [bar, pre]);
    } catch (e) {
      toast("Couldn't show the final text", e.message, 'bad');
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function openFinal(name, btn) {
    // the server opens the saved file in TextEdit; only its name comes back
    if (btn) btn.disabled = true;
    try {
      const r = await api('/api/open', { sample: name });
      toast(`Opened ${name}'s final text`, `In ${r.app}, read-only. It's saved at ${r.file}.`, '');
    } catch (e) {
      toast("Couldn't open the final text", e.message, 'bad');
    } finally {
      if (btn) btn.disabled = false;
    }
  }
  $('#open-final').addEventListener('click', (e) => showOpenMenu(e.currentTarget.dataset.sample, e.currentTarget));

  async function runQuick(action, sample, btn) {
    if (btn) { btn.disabled = true; btn.classList.add('is-busy'); }
    try {
      const body = { action };
      if (sample) body.sample = sample;
      const r = await api('/api/quick', body);
      for (const ev of r.events || []) if (ev.kind === 'quota') renderQuota({ ok: true, ...ev, checked: new Date().toISOString() });
      const pre = el('pre', '', r.lines.join('\n') || '(no output)');
      pre.tabIndex = 0;
      const parts = [pre];
      if (r.code !== 0) parts.unshift(el('p', 'form-msg', `Finished with exit code ${r.code}.`));
      openSheet(r.label, r.cmd, parts);
    } catch (e) {
      toast("Couldn't run that", e.message, 'bad');
    } finally {
      if (btn) { btn.disabled = false; btn.classList.remove('is-busy'); }
    }
  }

  $$('.cmd').forEach((b) => b.addEventListener('click', () => {
    if (b.dataset.job) startJob(b.dataset.job);
    else runQuick(b.dataset.quick, null, b);
  }));

  async function openTable(name) {
    let h;
    try { h = await history(name); } catch (e) { toast("Couldn't load the rounds", e.message, 'bad'); return; }
    const th = (h.config && h.config.threshold) || 0.5;
    const table = el('table');
    const head = el('tr');
    const jcols = JUDGES.filter(([id]) => h.rounds.some((r) => r.judges && typeof r.judges[id] === 'number'));
    for (const c of ['Round', 'AI score', 'Reads as', ...jcols.map((j) => j[1]), 'Rewrite', 'Fact lock', 'Words changed', 'Characters', 'Total']) head.append(el('th', '', c));
    const thead = el('thead'); thead.append(head);
    const tbody = el('tbody');
    let stab = 0;
    for (const r of h.rounds) {
      const tr = el('tr');
      const label = r.noop ? 'no change' : r.round === 'stability' ? `re-score ${++stab}` : String(r.round);
      const reads = r.ai_prob == null ? '' : r.ai_prob < th ? 'human' : 'AI';
      const cell = (v, n) => { const td = el('td', n ? 'n' : '', v); tr.append(td); return td; };
      cell(label, true);
      cell(r.ai_prob == null ? '--' : pct(r.ai_prob) + '%', true);
      const rd = el('td'); const sp = el('span', reads === 'human' ? 't-human' : 't-ai', reads); rd.append(sp); tr.append(rd);
      for (const [id] of jcols) cell(r.judges && typeof r.judges[id] === 'number' ? pct(r.judges[id]) + '%' : '', true);
      cell(r.action || (r.round === 0 ? 'original' : ''));
      cell(r.rewritten == null ? '' : `${r.rewritten} rewritten, ${r.kept} kept`);
      cell(r.changed_share == null ? '' : (r.changed_share * 100).toFixed(1) + '%', true);
      cell(fmtN(r.chars), true);
      cell(fmtN(r.cum_chars), true);
      tbody.append(tr);
    }
    table.append(thead, tbody);
    const save = el('button', 'btn btn-line', 'Save it as files');
    save.type = 'button';
    save.style.marginTop = '16px';
    save.addEventListener('click', () => runQuick('table', name, save));
    const who = `Rewriter: ${rewriterName(h.config && h.config.rewriter)}${h.final && h.final.usd != null ? `, about $${Number(h.final.usd).toFixed(2)}` : ''}. ${jcols.length ? 'The judge columns are free detectors on this Mac: they score each round but never steer. ' : ''}`;
    const fine = el('p', 'fine', `Run ${h.run || ''}. Pass line ${linePct(th)}%. ${who}Save it as files runs /bench table ${name}, which writes the table and a plot into results/. This table shows scores and counts only; the text itself is under Open final text.`);
    const wrap = el('div');
    wrap.style.overflowX = 'auto';
    wrap.append(table);
    openSheet(`${name}, round by round`, `/bench table ${name}`, h.rounds.length ? [wrap, fine, save] : [el('p', 'empty', 'No rounds logged yet.')]);
  }

  // ---------------------------------------------------------------- live stream
  function handle(it, replay) {
    if (it.type === 'job_start') Live.begin(it.data, replay);
    else if (it.type === 'line') { if (S.live) Live.line(it.data); }
    else if (it.type === 'event') Live.event(it.data, replay);
    else if (it.type === 'job_end') Live.end(it.data, replay);
  }

  let es = null;
  function connect() {
    if (es) es.close();
    es = new EventSource('/api/stream?since=' + S.seq);
    es.onopen = () => setOffline(false);
    es.onmessage = (m) => {
      let it;
      try { it = JSON.parse(m.data); } catch (e) { return; }
      if (it.type === 'hello') { if (S.boot && it.boot !== S.boot) serverRestarted(); return; }
      if (it.seq <= S.seq) return;
      S.seq = it.seq;
      handle(it, false);
    };
    es.onerror = async () => {
      // EventSource reconnects by itself; the hello message on reconnect tells a restart apart
      try {
        const r = await fetch('/api/ping', { cache: 'no-store' });
        setOffline(!r.ok);
      } catch (e) { setOffline(true); }
    };
  }

  // ---------------------------------------------------------------- start
  async function init() {
    setPass(DEFAULT_P);
    updateCount();
    updateGo();
    let st;
    try { st = await api('/api/state'); } catch (e) { return; }
    S.samples = st.samples || [];
    S.seq = st.seq || 0;
    S.boot = st.boot;
    S.claudeKey = !!st.claude_key;
    updateRewriter();
    loadCatalog();   // local model servers, in the background: the page doesn't wait for them
    renderCards();
    if (st.quota) renderQuota(st.quota);
    if (st.job) {
      for (const it of st.items || []) handle(it, true);
      if (st.busy && !S.busy) setBusy(true);
      markLiveCard();
    } else {
      showLastRun();
    }
    connect();
    refreshQuota(false);
    setInterval(() => { if (!document.hidden && !S.busy) refreshQuota(false); }, 60000);
  }
  init();
})();
