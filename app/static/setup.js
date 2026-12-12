/* Pool & Spa: first-run setup.
 *
 * A short walk through the settings that depend on the pool: what it has, which
 * circuits guests may switch, the temperature limits and the weather's zip code.
 * It edits a copy of the settings (GET /api/config as the owner) and saves once, at
 * the end (PUT /api/config with equipment.setup_done). Nothing is switched on the
 * pool. Everything here, and more, can be changed later in Settings.
 *
 * Needs window.PoolApp (app.js) and window.PoolOwner (owner.js).
 * Panel-provided labels are only ever set as text, never as HTML.
 */
(() => {
  'use strict';

  const App = window.PoolApp;
  const O = window.PoolOwner;
  const $ = (id) => document.getElementById(id);
  const dlg = $('setup-dlg');
  if (!App || !O || !dlg || typeof dlg.showModal !== 'function') return;
  const { h } = O;
  const body = $('setup-body');
  const title = $('setup-h');
  const back = $('setup-back');
  const next = $('setup-next');
  const msgBox = $('setup-msg');

  let draft = null;      // the settings being edited
  let version = null;    // the version they were loaded from
  let limitsWas = null;  // their limits
  let panel = null;      // GET /api/advanced: the panel's devices
  let picks = [];        // one per circuit guests could get: { key, name, use, toggle, unnamed }
  let step = 0;
  let loading = false;
  let saving = false;
  let tapsFrom = 0;      // ignore taps until then: the button under the finger just changed
  let loadSeq = 0;

  const facts = () => O.facts(draft && draft.equipment);
  const connected = () => { const s = App.state(); return !!s && s.connected !== false; };

  // ---------- pieces ----------
  /** Texts say "hot tub"; the owner may have picked "Spa". */
  const T = (text) => App.spaText(text, draft ? facts().spaName : undefined);
  const note = (text) => h('p', { class: 'note', text });
  const heading = (text) => h('h3', { class: 'set-sec-title', text });

  function check(label, on, onchange, extra) {
    return h('label', { class: 'check' },
      h('input', { type: 'checkbox', checked: on, ...(extra || {}), onchange: (e) => onchange(e.currentTarget.checked) }),
      h('span', { text: label }));
  }

  function showErr(slot, text) {
    const n = body.querySelector(`[data-err="${CSS.escape(slot)}"]`);
    if (n) { n.textContent = text || ''; n.hidden = !text; }
  }
  const errSlot = (slot) => h('p', { class: 'field-err', 'data-err': slot, role: 'alert', hidden: true });

  function say(text) {
    msgBox.textContent = text || '';
    msgBox.hidden = !text;
  }

  // ---------- steps: { title, when, draw() -> nodes, check() -> error slots } ----------
  function drawPool() {
    const f = facts();
    const eq = draft.equipment;
    const lights = (panel.lights || []);
    const redraw = (k, v) => { eq[k] = v; render('eq-' + k); };
    const choice = (k, question, hint, options = [[true, 'Yes'], [false, 'No']], now = f[k]) => h('fieldset', { class: 'chk-set setup-q' },
      h('legend', { class: 'setup-q-title', text: question }), note(hint),
      h('div', { class: 'segmented setup-yn' }, options.map(([v, label]) => h('button', {
        type: 'button', class: 'seg', 'data-kind': 'pool', 'data-fid': now === v ? 'eq-' + k : null,
        'aria-pressed': String(now === v), onclick: () => redraw(k, v),
      }, h('span', { class: 'seg-main', text: label })))));
    return [
      note(O.foundText(f)),
      f.panelSpa ? choice('spa', T('Does it have a hot tub?'), T('No hides everything about the hot tub.')) : null,
      f.spa ? choice('spa_name', 'What do guests call it?', 'The name on the page.', [['Hot Tub', 'Hot Tub'], ['Spa', 'Spa']], f.spaName) : null,
      f.panelHeater ? choice('heater', f.heatPump ? 'Is there a heater besides the heat pump?' : 'Does it have a heater?',
        f.heatPump ? 'Usually a gas heater. The panel can\'t always tell whether one is there.'
          : 'Usually gas, switched by the panel. The panel can\'t always tell whether one is there.') : null,
      f.heatPump ? choice('chiller', 'Is the heat pump also a chiller?', O.chillerNote(f)) : null,
      lights.length > 1 ? h('label', { class: 'field' }, h('span', { class: 'field-label', text: 'Which light can guests control?' }),
        O.select({ onchange: (e) => { eq.light = e.currentTarget.value; } },
          lights.map((l) => [l.key, l.label || l.key]), eq.light || lights[0].key)) : null,
    ];
  }

  function drawSwitches() {
    const f = facts();
    const row = (p) => {
      const t = p.toggle;
      const name = () => O.squash(t.label) || p.name;
      const box = check(p.name, p.use, (on) => { p.use = on; render('pick-' + p.key); }, { 'data-fid': 'pick-' + p.key });
      box.classList.add('setup-pick');
      return h('li', { class: 'tg-card' }, box,
        p.missing ? [note('This is no longer on the panel. Untick it to remove it.'), errSlot('gone-' + p.key)] : null,
        !f.spa && !t.modes.includes('pool') ? note(T('Only for the hot tub, so guests won\'t see it.')) : null,
        p.kind === 'scene' ? note('A OneTouch scene: guests could run everything it switches.') : null,
        p.use ? [
          h('label', { class: 'field' }, h('span', { class: 'field-label', text: 'Name guests see' }),
            h('input', { type: 'text', maxlength: '30', autocomplete: 'off', value: t.label,
              oninput: (e) => { t.label = e.currentTarget.value; } }), errSlot('name-' + p.key)),
          p.missing ? null : showModes(t) ? h('div', { class: 'chk-group chk-inline', role: 'group', 'aria-label': `${name()}: for the` },
            [['pool', 'For the pool'], ['spa', T('For the hot tub')]].map(([m, label]) => check(label, t.modes.includes(m), (on) => {
              t.modes = ['pool', 'spa'].filter((x) => (x === m ? on : t.modes.includes(x)));
            }))) : null,
          showModes(t) ? errSlot('modes-' + p.key) : null,
          f.cover ? check('Lock when covered', t.lock_when_covered, (on) => { t.lock_when_covered = on; }) : null,
        ] : null);
    };
    const named = picks.filter((p) => !p.unnamed || p.use);
    const rest = picks.filter((p) => p.unnamed && !p.use);
    return [
      note('Pick what guests may switch, such as bubbles or a waterfall. The light and the temperatures have their own controls.'
        + (f.spa ? T(' What is for the hot tub only works while it is on; what is for the pool, while it is off.') : '')
        + (f.cover ? ' "Lock when covered" keeps one off unless the pool cover is fully open.' : '')),
      named.length ? h('ul', { class: 'tg-list' }, named.map(row))
        : h('p', { class: 'note empty', text: 'The panel has no named circuits to offer.' }),
      rest.length ? h('details', { class: 'setup-more', open: moreOpen, ontoggle: (e) => { moreOpen = e.currentTarget.open; } },
        h('summary', { text: `Circuits without a name (${rest.length})` }),
        note('Give them a name in the iAqualink app to make them easier to recognize. Unused slots show up here too.'),
        h('ul', { class: 'tg-list' }, rest.map(row))) : null,
      errSlot('picks'),
    ];
  }
  let moreOpen = false;

  /** Pool / hot tub mode matters with a hot tub, or for a toggle that is only in that mode. */
  const showModes = (t) => facts().spa || !t.modes.includes('pool');

  function checkSwitches() {
    const errs = {};
    const used = picks.filter((p) => p.use);
    for (const p of used) {
      if (!O.squash(p.toggle.label)) errs['name-' + p.key] = 'Give it a name.';
      if (p.missing) errs['gone-' + p.key] = 'Untick it: guests can\'t use a circuit the panel doesn\'t have.';
      if (!p.toggle.modes.length) errs['modes-' + p.key] = 'Pick at least one.';
    }
    if (used.length > O.MAX_TOGGLES) errs.picks = `At most ${O.MAX_TOGGLES}.`;
    return errs;
  }

  function drawTemps() {
    const f = facts();
    const L = draft.limits;
    return [
      note(`How far guests can turn the temperatures (${O.unit()}).`),
      h('div', { class: 'limits-grid' }, O.limitFields(f).map(([k, label]) => h('div', { class: 'lim' },
        h('label', { class: 'field-label', for: 'setup-' + k, text: label }),
        h('div', { class: 'num-unit' },
          h('input', { type: 'number', inputmode: 'numeric', step: '1', class: 'num-input', id: 'setup-' + k,
            value: L[k] == null ? '' : String(L[k]),
            oninput: (e) => { L[k] = e.currentTarget.value === '' ? null : Number(e.currentTarget.value); } }),
          h('span', { class: 'unit-suffix', text: '°' })),
        errSlot('limits.' + k)))),
      f.heater ? check(f.twoHeaters ? 'Let guests use High Heat for the pool' : 'Let guests heat the pool with the heater',
        draft.temp_control.pool_high_heat !== false, (on) => { draft.temp_control.pool_high_heat = on; }) : null,
      f.heater ? note('Heating a pool this way can be costly, so guests are asked to confirm.'
        + (f.spa ? T(' The hot tub can be heated either way.') : '')) : null,
    ];
  }

  function drawWeather() {
    const w = draft.weather;
    const field = (k, label, extra) => h('label', { class: 'field' }, h('span', { class: 'field-label', text: label }),
      h('input', { type: 'text', autocomplete: 'off', spellcheck: 'false', value: w[k] || '', ...extra,
        oninput: (e) => {
          w[k] = e.currentTarget.value.trim() || (k === 'zip' ? null : '');
          if (k === 'zip') w.lat = w.lon = null;   // they would win over the zip
        } }), errSlot('weather.' + k));
    return [
      note('For the forecast at the top of the page. Leave the zip code empty for no weather.' + O.coordsNote(w)),
      field('zip', 'Zip or postal code', { maxlength: '10' }),
      field('country', 'Country (two letters)', { maxlength: '2', autocapitalize: 'none' }),
      field('label', 'Name guests see (optional)', { maxlength: '40', placeholder: 'The town' }),
    ];
  }

  function checkWeather() {
    const w = draft.weather;
    const errs = {};
    if (w.zip && !O.ZIP_RE.test(w.zip)) errs['weather.zip'] = O.ZIP_MSG;
    if (!O.COUNTRY_RE.test(w.country || 'us')) errs['weather.country'] = O.COUNTRY_MSG;
    return errs;
  }

  const STEPS = [
    { title: 'Your pool', when: () => true, draw: drawPool, check: () => ({}) },
    { title: 'Switches for guests', when: () => true, draw: drawSwitches, check: checkSwitches },
    { title: 'Temperature limits', when: () => O.limitFields(facts()).length > 0, draw: drawTemps,
      check: () => O.limitErrors(draft.limits, facts()) },
    { title: 'Weather', when: () => true, draw: drawWeather, check: checkWeather },
  ];
  const steps = () => STEPS.filter((s) => s.when());

  // ---------- drawing ----------
  /** Redraw the current step; `fid` gets the focus back. */
  function render(fid) {
    // Once read, the panel isn't needed again until Save: a short outage loses nothing.
    const ready = O.unlocked() && draft && panel;
    const list = ready ? steps() : [];
    step = Math.min(step, Math.max(0, list.length - 1));
    const cur = list[step];
    body.textContent = '';
    $('setup-actions').hidden = !ready;
    $('setup-count').hidden = !ready;
    if (!O.unlocked()) {
      title.textContent = 'Set up your pool';
      const box = h('div', { class: 'owner-sec' });
      body.append(box);
      O.renderOwnerBox(box, 'setup');
      return;
    }
    if (!ready) {
      title.textContent = 'Set up your pool';
      body.append(note(connected() ? 'Reading your panel…' : 'Waiting for the pool controller to answer. Setup needs to see what your panel has.'));
      if (!loading && connected() && loadErr) {
        body.append(h('p', { class: 'form-msg', role: 'alert', text: loadErr }),
          h('button', { type: 'button', class: 'btn-secondary', onclick: load }, 'Try again'));
      }
      return;
    }
    title.textContent = cur.title;
    $('setup-count').textContent = `Step ${step + 1} of ${list.length}`;
    body.append(...cur.draw().flat().filter(Boolean));
    back.disabled = step === 0 || saving;
    next.disabled = saving;
    next.textContent = saving ? 'Saving…' : step === list.length - 1 ? 'Save and finish' : 'Next';
    const n = fid && body.querySelector(`[data-fid="${CSS.escape(fid)}"]`);
    if (n) n.focus({ preventScroll: true });
  }

  function go(d) {
    say('');
    step += d;
    tapsFrom = Date.now() + 400;
    render();
    body.closest('dialog').scrollTop = 0;
    title.focus({ preventScroll: true });
  }

  // ---------- loading ----------
  let loadErr = '';

  function buildPicks() {
    const items = (panel.switches || []).flatMap((g) => g.items || []).filter((d) => d.kind === 'aux' || d.kind === 'scene');
    const spa = facts().spa;
    const taken = new Map(draft.guest_toggles.map((t) => [t.key, t]));
    // What guests have now comes first, in its order, then the rest of the panel.
    const order = (d) => { const i = draft.guest_toggles.findIndex((t) => t.key === d.key); return i < 0 ? Infinity : i; };
    // Saved for a circuit that has since gone. Lights aren't listed here but are fine.
    const here = new Set([...items, ...(panel.lights || []),
      ...(panel.switches || []).flatMap((g) => g.items || [])].map((d) => d.key));
    const gone = draft.guest_toggles.filter((t) => !here.has(t.key))
      .map((t) => ({ key: t.key, name: t.label || t.key, kind: 'gone', use: true, missing: true, unnamed: false, toggle: O.clone(t) }));
    return items.map((d) => {
      const name = d.label || d.key;
      const t = taken.get(d.key);
      return {
        key: d.key, name, kind: d.kind, use: !!t,
        // "Aux3", "Aux V1", "Extra Aux", "OneTouch 4": the panel's own names for a slot.
        unnamed: !!d.placeholder || name === d.key || /^(aux ?[b-d]?\d+|extra aux|onetouch ?\d+)$/i.test(name.trim()),
        toggle: t ? O.clone(t) : { id: '', key: d.key, label: name.slice(0, 30).trim(), modes: spa ? ['pool', 'spa'] : ['pool'],
          conflicts: [], lock_when_covered: facts().cover },
      };
    }).concat(gone).sort((a, b) => (order(a) === order(b) ? 0 : order(a) - order(b)));
  }

  async function load() {
    if (!O.unlocked() || !connected()) { render(); return; }
    const seq = ++loadSeq;
    loading = true;
    loadErr = '';
    draft = panel = null;
    step = 0;
    say('');
    render();
    try {
      const [cfg, adv] = await Promise.all([O.req('GET', '/api/config'), O.req('GET', '/api/advanced')]);
      if (seq !== loadSeq) return;
      version = cfg.version;
      draft = O.clone(cfg);
      delete draft.version;
      panel = adv;
      limitsWas = O.clone(draft.limits);
      picks = buildPicks();
    } catch (e) {
      if (seq !== loadSeq) return;
      if (e.status === 401 || e.status === 403) O.ownerLost(e.status);
      loadErr = `Couldn't read the panel: ${e.message}`;
    } finally {
      if (seq === loadSeq) {
        loading = false;
        render();
        // The PIN form (or Try again) that had the focus is gone.
        if (document.activeElement === document.body) title.focus({ preventScroll: true });
      }
    }
  }

  // ---------- saving ----------
  /** The guest toggles chosen, with any the list can't show (a light, say). */
  function chosenToggles(f) {
    const byId = new Map(picks.filter((p) => p.toggle.id).map((p) => [p.toggle.id, p]));
    const used = picks.filter((p) => p.use);
    const ids = new Set(draft.guest_toggles.map((t) => t.id));
    const out = [];
    // The saved ones keep their order, then the new ones.
    for (const t of draft.guest_toggles) {
      const p = byId.get(t.id);
      if (!p) out.push(O.clone(t));
      else if (p.use) out.push({ ...O.clone(p.toggle), label: O.squash(p.toggle.label) });
    }
    for (const p of used.filter((x) => !x.toggle.id)) {
      const t = { ...O.clone(p.toggle), label: O.squash(p.toggle.label) };
      const base = O.slug(t.label) || 'toggle';
      t.id = base;
      for (let n = 2; ids.has(t.id); n += 1) t.id = `${base.slice(0, 27)}_${n}`;
      ids.add(t.id);
      if (!f.spa) t.modes = ['pool'];
      out.push(t);
    }
    for (const t of out) t.conflicts = (t.conflicts || []).filter((id) => out.some((o) => o.id === id));
    return out;
  }

  async function save() {
    const f = facts();
    const doc = O.clone(draft);
    doc.version = version;
    doc.equipment.setup_done = true;
    doc.guest_toggles = chosenToggles(f);
    O.keepHiddenLimits(doc.limits, limitsWas, f);
    // The Hot Tub On step that caps the set point follows the limit it was made from.
    for (const s of doc.hot_tub_on) if (s.action === 'spa_setpoint_max' && s.value === limitsWas.spa_max) s.value = doc.limits.spa_max;
    saving = true;
    say('');
    render();
    try {
      const saved = await O.req('PUT', '/api/config', doc, 60000);
      saving = false;
      O.saved(saved);
      dlg.close();
      App.refresh();
      App.toast('All set. You can change any of this in Settings.');
    } catch (e) {
      saving = false;
      if (e.status === 401 || e.status === 403) { O.ownerLost(e.status); say('Nothing was saved.'); return; }
      render();
      if (e.status === 409) {
        say('The settings changed while you were here (or the panel reported something new), so nothing was saved. Close setup and start again.');
      } else {
        say(e.status === 503 ? "The server has nowhere to save settings, so nothing was saved. Check that its /data volume is there and writable."
          : `Couldn't save: ${e.message}`);
      }
    }
  }
  // ---------- events ----------
  next.addEventListener('click', () => {
    if (saving || !draft || Date.now() < tapsFrom) return;
    const list = steps();
    const errs = list[step].check();
    for (const n of body.querySelectorAll('[data-err]')) showErr(n.dataset.err, errs[n.dataset.err]);
    if (Object.keys(errs).length) {
      const first = body.querySelector('[data-err]:not([hidden])');
      if (first) first.scrollIntoView({ block: 'center' });
      return;
    }
    if (step < list.length - 1) go(1); else save();
  });
  back.addEventListener('click', () => { if (step > 0 && !saving && Date.now() >= tapsFrom) go(-1); });
  $('setup-close').addEventListener('click', () => dlg.close());
  $('setup-open').addEventListener('click', () => open());

  async function open() {
    if (dlg.open) return;
    dlg.showModal();
    title.focus({ preventScroll: true });
    await load();
  }

  // Unlocked (or locked) while this is open, or the controller answered at last.
  function wake() {
    if (dlg.open && !loading && !saving && O.unlocked() && connected() && !draft && !loadErr) load();
  }
  O.onOwner(() => {
    if (!dlg.open) return;
    if (!O.unlocked()) { loadSeq += 1; loading = false; loadErr = ''; draft = panel = null; render(); } else wake();
  });
  let wasConnected = null;
  App.subscribe(() => {
    if (!dlg.open) return;
    if (connected() !== wasConnected) { wasConnected = connected(); if (!draft) { render(); wake(); } }
  });

  window.PoolSetup = { open };
})();
