// The Zoom Tracker page. Everything shown is put in with textContent: names come from uploads and from Zoom.
'use strict';

const POLL_MS = 3000;
const MAX_FILE = 5 * 1024 * 1024;
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const GONE = "Zoom Tracker isn't running. Open it from its icon. If you were recording, it is still going.";
const TITLES = {home: 'Zoom Tracker', recording: 'Recording - Zoom Tracker', building: 'Building your report - Zoom Tracker',
  finished: 'Your report is ready - Zoom Tracker', failed: "The report couldn't be built - Zoom Tracker"};

const $ = (id) => document.getElementById(id);

const ui = {
  state: null,       // the last good /api/state
  sessions: null,    // the last good /api/sessions
  watch: sessionStorage.getItem('watch'),  // the recording whose report this tab is waiting for or showing
  view: null,
  looked: false,     // the first look for a report already being built
  problem: '',
  starting: false, startedId: null, startError: '',
  confirmStop: false, stopping: null, stopError: '',
  confirmDelete: null, busy: {}, errors: {},       // by session id
  typedName: false,
};
// The class list: what is saved for `savedFor`, and the draft not yet saved.
const list = {savedFor: null, saved: 0, asking: null, changing: false, preview: null, pending: false, saving: false,
  error: '', seq: 0, file: ''};  // file: the uploaded file the preview came from

// ---- the server ------------------------------------------------------------------------------------

// A reply that isn't 200 is thrown: {status, message, retry}. status 0 means nothing answered.
async function call(method, url, body, timeout) {
  const options = {method, cache: 'no-store'};
  if (body !== undefined) {
    options.body = JSON.stringify(body);
    options.headers = {'X-Zoom-Tracker': '1', 'Content-Type': 'application/json'};
  }
  if (timeout) options.signal = AbortSignal.timeout(timeout);
  let response, data;
  try {
    response = await fetch(url, options);
    data = await response.json();
  } catch {
    throw {status: 0, message: GONE};
  }
  if (!response.ok) {
    const said = String(data.error || 'Something went wrong.');  // some come from the recorder in lower case
    throw {status: response.status, message: said[0].toUpperCase() + said.slice(1), retry: data.retry === true};
  }
  return data;
}

const get = (url) => call('GET', url, undefined, 30000);

// Start takes up to 20 s, so no time limit. "Busy saving" answers are asked again a few times.
async function post(url, body) {
  for (let tries = 1; ; tries++) {
    try {
      return await call('POST', url, body);
    } catch (e) {
      if (!e.retry || tries >= 5) throw e;
      await new Promise((done) => setTimeout(done, 1000));
    }
  }
}

// ---- polling ---------------------------------------------------------------------------------------

let timer = null, polling = false, again = false;
let generation = 0;  // goes up with every action; an answer asked for before it is out of date

async function poll() {
  if (polling) { again = true; return; }
  polling = true;
  clearTimeout(timer);
  const asked = generation;
  let state = null, sessions = null, problem = '';
  try {
    for (const read of [async () => { state = await get('/api/state'); },
      async () => { sessions = (await get('/api/sessions')).sessions; }]) {
      try {
        await read();
      } catch (e) {
        if (e.retry) continue;  // keep what is shown
        throw e;
      }
    }
  } catch (e) {
    problem = e.status === 403 ? e.message + ' If you were recording, it is still going.' : e.message;
  }
  if (asked === generation) {
    ui.problem = problem;
    if (!problem) {
      forgetGone();
      apply(state, sessions);
    }
    render();
  }
  polling = false;
  if (again || asked !== generation) { again = false; poll(); } else timer = setTimeout(poll, POLL_MS);
}

// An action that got no answer said so under its button; the server answers again.
function forgetGone() {
  if (ui.startError === GONE) ui.startError = '';
  if (ui.stopError === GONE) ui.stopError = '';
  for (const id of Object.keys(ui.errors)) if (ui.errors[id] === GONE) delete ui.errors[id];
  if (list.error === GONE) {
    list.error = '';
    if ($('paste').value.trim() && !list.preview) pasted();  // ask for the preview again
  }
}

// After an action: what is on its way is out of date.
function refresh() {
  generation++;
  render();
  poll();
}

function watch(id) {
  ui.watch = id;
  if (id) sessionStorage.setItem('watch', id); else sessionStorage.removeItem('watch');
}

function apply(state, sessions) {
  if (state) {
    ui.state = state;
    const active = state.active;
    if (active && !ui.starting) watch(active.id);  // start() watches the one that did start
    if (!active || active.id !== ui.stopping || active.state !== 'recording') ui.stopping = null;
    if (!active || active.state !== 'recording') { ui.confirmStop = false; ui.stopError = ''; }
    if (ui.startedId) { ui.starting = false; ui.startedId = null; }
    fillName();
  }
  if (sessions) ui.sessions = sessions;
  if (state && sessions) {
    if (!ui.looked && !state.active && !ui.watch) {  // a reload while a report is being built
      const building = sessions.find((s) => s.state === 'finishing');
      if (building) watch(building.id);
    }
    ui.looked = true;
  }
  if (sessions && ui.watch && !(ui.state && ui.state.active)) {
    const found = sessions.find((s) => s.id === ui.watch);
    if (!found || found.state === 'interrupted') watch(null);  // Home shows the notice
  }
  if (ui.state && list.savedFor !== seminarName()) lookUpList();
}

// ---- showing it ------------------------------------------------------------------------------------

function text(node, value) {
  if (node.textContent !== value) node.textContent = value;
}

// Text that is hidden when there is none.
function note(node, value) {
  text(node, value || '');
  node.hidden = !value;
}

function make(tag, className, content) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (content !== undefined) node.textContent = content;
  return node;
}

function niceDate(date) {
  const [year, month, day] = date.split('-').map(Number);
  return `${day} ${MONTHS[month - 1]} ${year}`;
}

const two = (n) => String(n).padStart(2, '0');

function clockTime(iso) {
  if (!iso) return '–';
  const at = new Date(iso);
  return `${two(at.getHours())}:${two(at.getMinutes())}:${two(at.getSeconds())}`;
}

function duration(seconds) {
  const minutes = Math.floor(seconds / 60);
  if (minutes < 1) return 'less than a minute';
  if (minutes < 60) return `${minutes} min`;
  return `${Math.floor(minutes / 60)} h ${two(minutes % 60)} min`;
}

const count = (value) => (value === null || value === undefined ? '–' : String(value));
const title = (s) => s.seminar || 'Unnamed recording';
const reportUrl = (id, kind) => '/report/' + encodeURIComponent(id) + '/' + kind;
const watched = () => (ui.sessions || []).find((s) => s.id === ui.watch);

function pickView() {
  if (!ui.state) return null;
  if (ui.starting) return 'home';  // a start that fails must not look like a failed report
  const active = ui.state.active;
  if (active) return active.state === 'finishing' ? 'building' : 'recording';
  const found = ui.watch && watched();
  if (found) {
    if (found.state === 'finishing') return 'building';
    if (found.state === 'done') return found.files.html ? 'finished' : 'failed';
    if (found.state === 'failed') return 'failed';
  }
  return ui.watch && ui.view ? ui.view : 'home';  // nothing newer is known yet
}

function render() {
  note($('problem'), ui.problem);
  $('loading').hidden = !!ui.state || !!ui.problem;
  const view = pickView();
  if (view === null) return;
  const changed = view !== ui.view;
  ui.view = view;
  for (const name of Object.keys(TITLES)) $('view-' + name).hidden = name !== view;
  if (view === 'home') renderHome();
  if (view === 'recording') renderRecording();
  if (view === 'building') renderBuilding();
  if (view === 'finished') renderFinished();
  if (view === 'failed') renderFailed();
  if (changed) {
    document.title = TITLES[view];
    text($('announce'), view === 'home' ? '' : TITLES[view].replace(' - Zoom Tracker', ''));
    window.scrollTo(0, 0);
  }
}

function renderHome() {
  renderList();
  const zoom = ui.state.zoom;
  const ready = zoom.state === 'ready';
  text($('zoom'), ready ? zoom.message : 'Not ready yet. ' + zoom.message);
  $('zoom').className = 'check ' + (ready ? 'good' : 'bad');
  renderStart();
  renderNames();
  renderNotices();
  renderPast();
}

function renderNames() {
  const names = ui.state.seminars;
  const options = $('seminar-names');
  const shown = Array.from(options.children, (o) => o.value);
  if (JSON.stringify(shown) === JSON.stringify(names)) return;
  options.replaceChildren(...names.map((name) => {
    const option = make('option');
    option.value = name;
    return option;
  }));
}

function renderRecording() {
  const a = ui.state.active;
  if (!a) return;
  text($('rec-seminar'), a.seminar || 'Unnamed recording');
  text($('rec-elapsed'), duration(a.elapsed_s));
  note($('rec-alert'), a.alert && 'Problem: ' + a.alert);
  note($('rec-tip'), a.tip && 'Tip: ' + a.tip);
  text($('rec-here'), count(a.here_now));
  text($('rec-joined'), count(a.joined));
  text($('rec-missing'), count(a.not_joined));
  text($('rec-last'), clockTime(a.last_good));
  $('rec-nolist').hidden = !(a.joined !== null && a.not_joined === null);
  const found = (ui.sessions || []).find((s) => s.id === a.id);
  const live = !!(found && found.files.live);
  if (live) $('rec-live').href = reportUrl(a.id, 'live');
  $('rec-live').hidden = !live;
  $('rec-live-wait').hidden = live;
  const stopping = ui.stopping === a.id;
  text($('stop'), stopping ? 'Stopping…' : 'Stop');
  $('stop').disabled = stopping;
  $('stop').hidden = ui.confirmStop;
  $('stop-confirm').hidden = !ui.confirmStop;
  note($('stop-error'), ui.stopError);
}

function renderBuilding() {
  const found = ui.state.active || watched();
  text($('building-seminar'), found ? title(found) : '');
  $('building-home').hidden = !!ui.state.active;
}

function renderFinished() {
  const s = watched();
  if (!s) return;
  text($('done-seminar'), title(s));
  text($('done-when'), `${niceDate(s.date)}, ${s.time}`);
  $('done-report').href = reportUrl(s.id, 'html');
  $('done-excel').href = reportUrl(s.id, 'xlsx');
  $('done-excel').hidden = !s.files.xlsx;
}

function renderFailed() {
  const s = watched();
  if (!s) return;
  text($('failed-seminar'), title(s));
  $('failed-finish').hidden = !s.seminar;
  $('failed-finish').disabled = !!ui.busy[s.id];
  note($('failed-error'), ui.errors[s.id]);
}

// ---- past sessions ---------------------------------------------------------------------------------

// Keeps one element per key, rebuilt only when its data changes, so that polling leaves the focus alone.
function keyed(parent, items, key, signature, build) {
  const keys = new Set(items.map(key));
  // gone ones first: moving a node past them would take the focus from it
  for (const node of Array.from(parent.children)) if (!keys.has(node.dataset.key)) node.remove();
  const old = new Map(Array.from(parent.children, (node) => [node.dataset.key, node]));
  items.forEach((item, i) => {
    const k = key(item);
    let node = old.get(k);
    const wanted = signature(item);
    if (!node || node.dataset.signature !== wanted) {
      const held = node && node.contains(document.activeElement) ? document.activeElement.dataset.act : null;
      const fresh = build(item);
      fresh.dataset.key = k;
      fresh.dataset.signature = wanted;
      if (node) node.replaceWith(fresh);
      node = fresh;
      if (parent.children[i] !== node) parent.insertBefore(node, parent.children[i] || null);
      if (held) (node.querySelector(`[data-act="${held}"]`) || node.querySelector('button, a') || node).focus();
    } else if (parent.children[i] !== node) {
      parent.insertBefore(node, parent.children[i] || null);
    }
  });
}

function button(label, className, act, run) {
  const node = make('button', className, label);
  node.type = 'button';
  node.dataset.act = act;
  node.addEventListener('click', run);
  return node;
}

function link(label, className, act, href) {
  const node = make('a', 'button ' + className, label);
  node.href = href;
  node.dataset.act = act;
  return node;
}

const rowData = (s) => JSON.stringify([s, ui.confirmDelete === s.id, !!ui.busy[s.id], ui.errors[s.id] || '']);

function finishButton(s, className) {
  const node = button(ui.busy[s.id] ? 'Starting…' : 'Finish the report', className, 'finish', () => finish(s.id));
  node.disabled = !!ui.busy[s.id];
  return node;
}

function renderNotices() {
  keyed($('notices'), ui.state.interrupted, (s) => s.id, rowData, (s) => {
    const box = make('div', 'notice');
    const what = s.seminar ? `The recording of ${s.seminar} on ${niceDate(s.date)} was cut off.`
      : `An unnamed recording on ${niceDate(s.date)} was cut off.`;
    box.append(make('p', 'strong', what));
    if (s.seminar) box.append(finishButton(s, 'second'));
    if (ui.errors[s.id]) box.append(make('p', 'error', ui.errors[s.id]));
    return box;
  });
}

const STATUS = {finishing: 'Building the report…', failed: "The report couldn't be built.",
  interrupted: 'The recording was cut off.'};

function pastRow(s) {
  const row = make('li');
  const about = make('div');
  about.append(make('p', 'title', title(s)), make('p', 'hint', `${niceDate(s.date)}, ${s.time}`));
  if (STATUS[s.state]) about.append(make('p', 'hint strong', STATUS[s.state]));
  else if (!s.files.html) about.append(make('p', 'hint', 'No report.'));
  row.append(about);
  if (s.state === 'finishing') return row;
  if (ui.confirmDelete === s.id) {
    const question = make('p', 'strong', "Delete this recording and its report? This can't be undone.");
    const answers = make('div', 'row');
    const yes = button(ui.busy[s.id] ? 'Deleting…' : 'Yes, delete', 'danger', 'yes', () => remove(s.id));
    yes.disabled = !!ui.busy[s.id];
    answers.append(yes, button('Keep it', 'second', 'keep', () => askDelete(null, s.id)));
    row.append(question, answers);
  } else {
    const actions = make('div', 'row');
    if (s.state === 'done') {
      if (s.files.html) {
        const report = link('Report', 'second', 'report', reportUrl(s.id, 'html'));
        report.target = '_blank';
        report.rel = 'noopener';
        actions.append(report);
      }
      if (s.files.xlsx) {
        const excel = link('Excel', 'second', 'excel', reportUrl(s.id, 'xlsx'));
        excel.download = '';
        actions.append(excel);
      }
    } else if (s.seminar) {
      actions.append(finishButton(s, 'second'));
    }
    actions.append(button('Delete', 'quiet', 'delete', () => askDelete(s.id, s.id)));
    row.append(actions);
  }
  if (ui.errors[s.id]) {
    const error = make('p', 'error', ui.errors[s.id]);
    error.setAttribute('role', 'alert');
    row.append(error);
  }
  return row;
}

function renderPast() {
  if (!ui.sessions) return;
  const current = ui.state.active && ui.state.active.id;
  const past = ui.sessions.filter((s) => s.id !== current && s.state !== 'recording');
  keyed($('past'), past, (s) => s.id, rowData, pastRow);
  $('no-past').hidden = past.length > 0;
}

function askDelete(id, row) {
  ui.confirmDelete = id;
  delete ui.errors[row];
  render();
  const next = $('past').querySelector(`[data-key="${row}"] [data-act="${id ? 'keep' : 'delete'}"]`);
  if (next) next.focus();
}

async function onSession(id, send) {
  if (ui.busy[id]) return false;
  ui.busy[id] = true;
  delete ui.errors[id];
  render();
  try {
    await send();
    return true;
  } catch (e) {
    ui.errors[id] = e.message;
    return false;
  } finally {
    delete ui.busy[id];
  }
}

async function finish(id) {
  if (await onSession(id, () => post('/api/session/rebuild', {id}))) {
    watch(id);
    const found = watched();
    if (found) found.state = 'finishing';  // until the server says so
    ui.state.interrupted = ui.state.interrupted.filter((s) => s.id !== id);
  }
  refresh();
}

async function remove(id) {
  if (await onSession(id, () => post('/api/session/delete', {id}))) {
    ui.confirmDelete = null;
    ui.sessions = ui.sessions.filter((s) => s.id !== id);
    ui.state.interrupted = ui.state.interrupted.filter((s) => s.id !== id);
  }
  refresh();
}

// ---- seminar name and class list -------------------------------------------------------------------

const seminarName = () => $('seminar').value.trim().replace(/\s+/g, ' ');

// The last seminar's name, once, unless something was typed.
function fillName() {
  if (!ui.typedName && !$('seminar').value && ui.state.last_seminar) {
    $('seminar').value = ui.state.last_seminar;
    ui.typedName = true;
  }
}

async function lookUpList() {
  const name = seminarName();
  if (list.asking === name) return;
  if (!name) {
    list.savedFor = name;
    list.saved = 0;
    render();
    return;
  }
  list.asking = name;
  try {
    const found = await get('/api/class-list?seminar=' + encodeURIComponent(name));
    if (seminarName() === name) {
      list.savedFor = name;
      list.saved = new Set(found.rows.map((r) => r.name)).size;
    }
  } catch (e) {
    if (e.status && seminarName() === name) {  // if nothing answered, the next poll asks again
      list.savedFor = name;
      list.saved = 0;
      list.error = e.message;
    }
  }
  if (list.asking === name) list.asking = null;
  render();
}

const people = (n) => (n === 1 ? '1 name' : `${n} names`);
const hasDraft = () => !!($('paste').value.trim() || list.preview || list.pending);

function renderList() {
  const saved = list.savedFor === seminarName() && list.saved > 0;
  const summary = saved && !list.changing && !hasDraft();
  $('list-saved').hidden = !summary;
  $('list-edit').hidden = summary;
  if (saved) text($('list-count'), `${people(list.saved)} saved`);
  note($('list-replace'), saved &&
    `This replaces the ${people(list.saved)} saved now. Paste the full list, not only the changes.`);
  const preview = list.preview;
  $('preview').hidden = !preview;
  const names = preview ? [...new Set(preview.rows.map((r) => r.name))] : [];
  if (preview) {
    const left = [];
    if (preview.duplicates) left.push(preview.duplicates === 1 ? '1 duplicate' : `${preview.duplicates} duplicates`);
    if (preview.skipped) left.push(preview.skipped === 1 ? '1 line without a name' : `${preview.skipped} lines without a name`);
    let found = names.length ? `${people(names.length)} found, not saved yet.` : 'No names found yet.';
    if (list.file) found = `From ${list.file}: ${found}`;
    text($('preview-summary'), left.length ? `${found} Left out: ${left.join(' and ')}.` : found);
    text($('preview-fix'), list.file ? 'Something wrong? Correct the file and upload it again, or paste the names instead.'
      : 'Something wrong? Edit the text above.');
    const items = $('preview-names');
    if (items.dataset.names !== JSON.stringify(names)) {
      items.dataset.names = JSON.stringify(names);
      items.replaceChildren(...names.map((name) => make('li', '', name)));
    }
    items.hidden = !names.length;
  }
  note($('list-error'), list.error);
  $('list-save').hidden = !names.length;
  $('list-save').disabled = list.pending || list.saving;
  text($('list-save'), list.saving ? 'Saving…' : 'Save list');
  $('list-clear').hidden = !(hasDraft() || (saved && list.changing));
  text($('list-clear'), saved ? 'Cancel and keep the saved list' : 'Clear');
}

function dropDraft() {
  list.seq++;
  list.preview = null;
  list.pending = false;
  list.error = '';
  list.file = '';
  $('paste').value = '';
  $('file').value = '';
}

// Only the answer to the newest text or file counts.
async function showPreview(seq, body) {
  try {
    const found = await post('/api/class-list/preview', body);
    if (seq !== list.seq) return;
    list.preview = found;
  } catch (e) {
    if (seq !== list.seq) return;
    list.preview = null;
    list.error = e.message;
  }
  list.pending = false;
  render();
}

let pasteTimer = null;

function pasted() {
  clearTimeout(pasteTimer);
  const seq = ++list.seq;
  const value = $('paste').value;
  list.error = '';
  list.file = '';
  ui.startError = '';
  list.pending = !!value.trim();
  if (!list.pending) list.preview = null;
  else pasteTimer = setTimeout(() => { if (seq === list.seq) showPreview(seq, {text: value}); }, 500);
  render();
}

function chosen() {
  const file = $('file').files[0];
  if (!file) return;
  dropDraft();
  ui.startError = '';
  if (file.size > MAX_FILE) {
    list.error = 'The file is bigger than 5 MB.';
    render();
    return;
  }
  const seq = list.seq;
  list.file = file.name;
  list.pending = true;
  const reader = new FileReader();
  reader.onload = () => {
    if (seq === list.seq) showPreview(seq, {filename: file.name, data_b64: reader.result.split(',')[1] || ''});
  };
  reader.onerror = () => {
    list.pending = false;
    list.error = "Couldn't open that file. Choose it again.";
    render();
  };
  reader.readAsDataURL(file);
  render();
}

async function saveList() {
  if (list.saving || list.pending || !list.preview) return;
  const seminar = seminarName();
  if (!seminar) {
    list.error = 'Type the seminar name first (step 1).';
    render();
    $('seminar').focus();
    return;
  }
  list.saving = true;
  list.error = '';
  ui.startError = '';
  $('paste').readOnly = true;
  render();
  try {
    const done = await post('/api/class-list', {seminar, rows: list.preview.rows, columns: list.preview.columns});
    if (seminarName() === seminar) $('seminar').value = done.seminar;
    list.savedFor = done.seminar;
    list.saved = done.saved;
    list.changing = false;
    dropDraft();
    text($('announce'), `Class list saved: ${people(done.saved)}.`);
  } catch (e) {
    list.error = e.message;
  }
  list.saving = false;
  $('paste').readOnly = false;
  refresh();
  if (!$('list-saved').hidden) $('list-change').focus();
}

// ---- start and stop --------------------------------------------------------------------------------

// The hint under the stop time, and whether it can be sent.
function stopTime() {
  const value = $('until').value.trim();
  if (!value) return {value: null, hint: 'Leave it empty and press Stop when you finish. It stops by itself after 12 hours.'};
  const m = /^([01]?\d|2[0-3]):([0-5]\d)$/.exec(value);
  if (!m) return {bad: true, hint: 'Type the time as HH:MM on the 24-hour clock, like 21:30.'};
  const now = new Date();
  const tomorrow = Number(m[1]) * 60 + Number(m[2]) <= now.getHours() * 60 + now.getMinutes();
  return {value, hint: `Stops at ${two(Number(m[1]))}:${m[2]}${tomorrow ? ' tomorrow' : ''}.`};
}

function renderStart() {
  const name = seminarName();
  const until = stopTime();
  text($('until-hint'), until.hint);
  const ready = ui.state.zoom.state === 'ready';
  text($('start'), ui.starting ? 'Starting…' : ready ? 'Start recording' : 'Start anyway');
  $('start').disabled = ui.starting || !name;
  let hint = '';
  if (ui.starting) hint = 'This can take up to 20 seconds.';
  else if (!name) hint = 'Type the seminar name (step 1) to start.';
  else if (list.savedFor === name && !list.saved && !hasDraft()) hint = "No class list: the report won't show who didn't join.";
  text($('start-note'), hint);
  note($('start-error'), ui.startError);
}

async function start() {
  const seminar = seminarName();
  const until = stopTime();
  if (ui.starting || !seminar) return;
  if (hasDraft()) {
    ui.startError = "Your new class list isn't saved yet. In step 2, press Save list, or clear it.";
  } else if (until.bad) {
    ui.startError = until.hint;
  } else {
    ui.startError = '';
    ui.starting = true;
    generation++;
    render();
    try {
      const done = await post('/api/start', {seminar, until: until.value});
      ui.startedId = done.id;
      watch(done.id);
    } catch (e) {
      ui.starting = false;
      ui.startError = e.message;
    }
    refresh();
    return;
  }
  render();
}

function askStop(on) {
  ui.confirmStop = on;
  ui.stopError = '';
  render();
  $(on ? 'stop-no' : 'stop').focus();
}

async function stop() {
  const active = ui.state.active;
  if (!active || ui.stopping) return;
  ui.confirmStop = false;
  ui.stopping = active.id;
  generation++;
  render();
  try {
    await post('/api/stop', {id: active.id});
  } catch (e) {
    ui.stopping = null;
    ui.stopError = e.message;
  }
  refresh();
}

function home() {
  watch(null);
  ui.view = null;
  render();
}

// ---- wiring ----------------------------------------------------------------------------------------

let nameTimer = null;
$('seminar').addEventListener('input', () => {
  ui.typedName = true;
  ui.startError = '';
  list.changing = false;
  list.error = '';
  clearTimeout(nameTimer);
  nameTimer = setTimeout(lookUpList, 400);
  render();
});
$('seminar').addEventListener('focus', () => $('seminar').select());
$('paste').addEventListener('input', pasted);
$('file').addEventListener('change', chosen);
$('until').addEventListener('input', () => { ui.startError = ''; render(); });
$('list-save').addEventListener('click', saveList);
$('list-change').addEventListener('click', () => { list.changing = true; render(); $('paste').focus(); });
$('list-clear').addEventListener('click', () => { dropDraft(); list.changing = false; ui.startError = ''; render(); });
$('start').addEventListener('click', start);
$('stop').addEventListener('click', () => askStop(true));
$('stop-no').addEventListener('click', () => askStop(false));
$('stop-yes').addEventListener('click', stop);
$('building-home').addEventListener('click', home);
$('done-home').addEventListener('click', home);
$('failed-home').addEventListener('click', home);
$('failed-finish').addEventListener('click', () => finish(ui.watch));
document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });
poll();
