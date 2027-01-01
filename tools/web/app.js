// The Zoom Tracker page. Everything shown is put in with textContent: names come from uploads and from Zoom.
'use strict';

const POLL_MS = 3000;
const MAX_FILE = 5 * 1024 * 1024;
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const GONE = "Zoom Tracker isn't running. Open it from its icon. If you were recording, it is still going.";
const $ = (id) => document.getElementById(id);

const ui = {
  state: null,       // the last good /api/state
  sessions: null,    // the last good /api/sessions
  watch: sessionStorage.getItem('watch'),  // the last recording, or one being finished: its row is highlighted
  mode: 'idle',      // of the action box: idle, starting, recording, building
  alarm: false,      // the box says something went wrong
  news: '',          // the highlighted row already brought into view
  problem: '',
  starting: false, startedId: null, startError: '',
  confirmStop: false, stopping: null, stopError: '',
  confirmDelete: null, busy: {}, errors: {},       // by session id
  open: {},          // by session id: an attendance panel opened or closed by hand
  typedName: false,
};
// The class list: what is saved for `savedFor`, and the draft not yet saved.
const list = {savedFor: null, saved: 0, asking: null, changing: false, preview: null, pending: false, saving: false,
  error: '', seq: 0, file: '',   // file: the uploaded file the preview came from
  ticket: 0, lookupError: ''};   // only the newest look for a saved list counts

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

const get = (url, timeout = 30000) => call('GET', url, undefined, timeout);

// Start and Stop can take up to a minute, so no time limit. "Busy saving" answers are asked again a few times.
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

// What to say at the top about a failed read; "busy saving" keeps quiet and shows what was there.
function said(e) {
  if (e.retry) return '';
  return e.status === 403 ? e.message + ' If you were recording, it is still going.' : e.message;
}

async function poll() {
  if (polling) { again = true; return; }
  polling = true;
  clearTimeout(timer);
  const asked = generation;
  try {
    let state = null, sessions = null, problem = '', answered = true;
    try {
      state = await get('api/state?seminar=' + encodeURIComponent(seminarName()));
    } catch (e) {
      problem = said(e);
      answered = e.status !== 0 && e.status !== 403;
    }
    if (answered) {
      try {
        sessions = (await get('api/sessions')).sessions;
      } catch (e) {
        problem = problem || said(e);
      }
    }
    if (asked === generation) {
      ui.problem = problem;
      if (state) forgetGone();
      apply(state, sessions);
      render();
      pollAttendance();
    }
  } catch (e) {
    console.error(e);
    note($('problem'), 'Something went wrong on this page. Reload this page.');  // not through render(): it may be what failed
  } finally {
    polling = false;
    if (again || asked !== generation) { again = false; poll(); } else timer = setTimeout(poll, POLL_MS);
  }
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
    const before = ui.state && ui.state.active;
    const active = state.active;
    if (before && !active) {
      ui.errors = {};  // a row's "still recording" is over when that ends
      forgetAttendance(before.id);  // its panel starts afresh under Past sessions
    }
    ui.state = state;
    if (active && active.state !== 'starting') {
      watch(active.id);
      ui.startError = '';  // something records: an old reason why it didn't is over
    }
    if (before && before.state === 'starting' && !active && !ui.starting && !ui.startError) {  // started elsewhere
      ui.startError = "The recording didn't start. Press Start recording to try again.";
    }
    // Stop also works while it is still starting
    const stoppable = !!active && (active.state === 'recording' || active.state === 'starting');
    if (!stoppable || active.id !== ui.stopping) ui.stopping = null;
    if (!active || active.state !== 'recording') ui.confirmStop = false;
    if (!stoppable) ui.stopError = '';
    if (ui.startedId) { ui.starting = false; ui.startedId = null; }
    if (active) {
      $('seminar').value = active.seminar;
      ui.typedName = true;
    } else {
      fillName();
    }
  }
  if (sessions) ui.sessions = sessions;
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
const reportUrl = (id, kind) => 'report/' + encodeURIComponent(id) + '/' + kind;
const isNews = (s) => s.id === ui.watch && (s.state === 'done' || s.state === 'failed');

function boxMode() {
  const active = ui.state.active;
  if (ui.starting || (active && active.state === 'starting')) return 'starting';
  if (!active) return 'idle';
  return active.state === 'finishing' ? 'building' : 'recording';
}

// Everything is on one page. Only the action box changes, and steps 1-3 fold up while it is busy.
function render() {
  note($('problem'), ui.problem);
  $('loading').hidden = !!ui.state || !!ui.problem;
  $('page').hidden = !ui.state;
  if (!ui.state) return;
  const held = document.activeElement;
  const mode = boxMode();
  const locked = mode !== 'idle';
  $('steps').hidden = locked;
  $('locked').hidden = !locked;
  $('box-start').hidden = mode !== 'idle' && mode !== 'starting';
  $('box-recording').hidden = mode !== 'recording';
  $('box-building').hidden = mode !== 'building';
  const active = ui.state.active;
  if (locked) renderLocked(active);
  else renderSteps();
  if (mode === 'idle' || mode === 'starting') renderStart(mode);
  if (mode === 'recording') renderRecording(active);
  if (mode === 'building') {
    text($('building-seminar'), title(active));
    $('building-keep').hidden = !active.keep_open;
    forgetAttendance(active.id);  // the report being built has what was chosen so far
  }
  renderNames();
  renderPast();
  // what had the focus is gone: the action box takes it
  const box = $('action');
  const stayed = document.activeElement === held || document.activeElement === document.body;  // not moved on above
  if (stayed && ((box.contains(held) && (held.disabled || held.closest('[hidden]'))) || (locked && $('steps').contains(held)))) {
    box.focus({preventScroll: true});
  }
  // bring the box into view when it starts to matter, and then leave the page alone
  const alarm = !locked && (ui.state.stopped || !!ui.startError);
  if ((ui.mode === 'idle' && locked) || (alarm && !ui.alarm)) box.scrollIntoView({block: 'nearest'});
  if (mode !== ui.mode && locked) text($('announce'), mode === 'building' ? 'Building your report' : '');
  ui.mode = mode;
  ui.alarm = alarm;
  const off = (mode === 'recording' && !!active.alert) || (!locked && ui.state.stopped);
  const check = mode === 'recording' && !!active.tip;  // the page may sit behind Zoom: the tab says so
  const heading = off ? 'NOT RECORDING' : check ? 'CHECK ZOOM'
    : {recording: 'Recording', building: 'Building your report'}[mode];
  const wanted = heading ? heading + ' - Zoom Tracker' : 'Zoom Tracker';
  if (document.title !== wanted) document.title = wanted;
}

function renderSteps() {
  renderList();
  const zoom = ui.state.zoom;
  const ready = zoom.state === 'ready';
  text($('zoom'), ready ? zoom.message : 'Not ready yet. ' + zoom.message);
  $('zoom').className = 'check ' + (ready ? 'good' : 'bad');
}

function renderLocked(active) {
  const name = (active && active.seminar) || seminarName();
  text($('locked-name'), name || 'Unnamed recording');
  let saved = 'Checking the class list…';
  if (list.savedFor === name) saved = list.saved ? `${people(list.saved)} saved` : 'No class list';
  text($('locked-list'), saved);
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

function renderRecording(a) {
  $('rec-banner').className = a.alert ? 'banner off' : 'banner';
  text($('rec-word'), a.alert ? 'Not recording' : 'Recording');
  text($('rec-seminar'), title(a));
  text($('rec-elapsed'), duration(a.elapsed_s));
  // the banner already says "Not recording"
  note($('rec-alert'), a.alert && a.alert.replace(/^Not recording: (.)/, (_, first) => first.toUpperCase()));
  note($('rec-tip'), a.tip);
  note($('rec-stops'), a.stops);
  text($('rec-here'), count(a.here_now));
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
  const panel = panelFor(a.id);
  if ($('rec-attendance').firstChild !== panel.node) $('rec-attendance').replaceChildren(panel.node);
  renderAttendance(panel, a.seminar, true);
  // once the attendance is read, the numbers above are the ones in it
  const data = panel.data && panel.data.available ? panel.data : null;
  const listed = data && data.roster.length;
  text($('rec-joined'), count(data ? data.attended.length : a.joined));
  text($('rec-missing'), count(data ? (listed ? data.not_joined.length : null) : a.not_joined));
  note($('rec-check'), data && data.check);
}

// ---- past sessions ---------------------------------------------------------------------------------

// Keeps one element per key, rebuilt only when its data changes, so that polling leaves the focus alone.
function keyed(parent, items, key, signature, build) {
  const focused = parent.contains(document.activeElement) ? document.activeElement : null;
  const held = focused && Array.from(parent.children).find((node) => node.contains(focused));
  const holder = held && held.dataset.key;  // the item of this list, not of a list inside it
  const keys = new Set(items.map(key));
  for (const node of Array.from(parent.children)) if (!keys.has(node.dataset.key)) node.remove();
  const old = new Map(Array.from(parent.children, (node) => [node.dataset.key, node]));
  items.forEach((item, i) => {
    const k = key(item);
    let node = old.get(k);
    const wanted = signature(item);
    if (!node || node.dataset.signature !== wanted) {
      const fresh = build(item);
      fresh.dataset.key = k;
      fresh.dataset.signature = wanted;
      if (node) node.replaceWith(fresh);
      node = fresh;
    }
    if (parent.children[i] !== node) parent.insertBefore(node, parent.children[i] || null);
  });
  if (focused && document.activeElement !== focused) {  // rebuilt or moved
    const row = Array.from(parent.children).find((node) => node.dataset.key === holder);
    const next = focused.isConnected ? focused
      : row && (row.querySelector(`[data-act="${focused.dataset.act}"]`) || row);
    if (next) next.focus({preventScroll: true});
  }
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

const isOpen = (s) => !!s.seminar && s.state !== 'finishing' && (ui.open[s.id] ?? (isNews(s) && s.state === 'done'));
const rowData = (s) => JSON.stringify([s, ui.confirmDelete === s.id, !!ui.busy[s.id], ui.errors[s.id] || '', isNews(s), isOpen(s)]);

function finishButton(s, className) {
  const node = button(ui.busy[s.id] ? 'Starting…' : 'Finish the report', className, 'finish', () => finish(s.id));
  node.disabled = !!ui.busy[s.id];
  return node;
}

function errorLine(message) {
  const line = make('p', 'error', message);
  line.setAttribute('role', 'alert');
  return line;
}

const STATUS = {finishing: 'Building the report…', failed: "The report couldn't be built.",
  interrupted: 'The recording was cut off.'};

function pastRow(s) {
  const news = isNews(s);
  const failed = s.state === 'failed' || (news && !s.files.html);
  const row = make('li', news ? (failed ? 'news bad' : 'news') : '');
  row.tabIndex = -1;  // takes the focus when its Finish button goes
  const about = make('div');
  if (news) about.append(make('p', 'headline', failed ? STATUS.failed : 'Your report is ready'));
  about.append(make('p', 'title', title(s)), make('p', 'hint', `${niceDate(s.date)}, ${s.time}`));
  if (!news && STATUS[s.state]) about.append(make('p', 'hint strong', STATUS[s.state]));
  else if (!news && !s.files.html) about.append(make('p', 'hint', 'No report.'));
  for (const line of s.notes || []) about.append(make('p', 'hint strong', line));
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
    if (s.state === 'done' && !failed) {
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
      if (s.files.email) {
        const email = link('Copy to email', 'second', 'email', reportUrl(s.id, 'email'));
        email.download = '';
        actions.append(email);
      }
    } else if (s.seminar) {
      actions.append(finishButton(s, 'second'));
    }
    if (s.seminar) {
      const toggle = button('Attendance', 'second', 'attendance', () => { ui.open[s.id] = !isOpen(s); render(); });
      toggle.setAttribute('aria-expanded', String(isOpen(s)));
      actions.append(toggle);
    }
    actions.append(button('Delete', 'quiet', 'delete', () => askDelete(s.id, s.id)));
    row.append(actions);
  }
  if (ui.errors[s.id]) row.append(errorLine(ui.errors[s.id]));
  if (isOpen(s)) row.append(panelFor(s.id).node);
  return row;
}

function renderPast() {
  if (!ui.sessions) return;
  const current = ui.state.active && ui.state.active.id;
  const past = ui.sessions.filter((s) => s.id !== current && s.state !== 'recording');
  past.sort((a, b) => isNews(b) - isNews(a));  // the report just built comes first
  keyed($('past'), past, (s) => s.id, rowData, pastRow);
  for (const s of past) {
    if (s.state === 'finishing') forgetAttendance(s.id);
    if (!isOpen(s)) continue;
    const panel = panelFor(s.id);
    renderAttendance(panel, s.seminar, false);
    if (panel.fetchedFor !== s.state) {  // just opened, rebuilt, or a choice elsewhere
      panel.fetchedFor = s.state;
      loadAttendance(panel);
    }
  }
  $('no-past').hidden = past.length > 0;
  const news = past.find(isNews);
  const shown = news ? news.id + news.state : '';
  if (shown && shown !== ui.news) {
    $('past').firstElementChild.scrollIntoView({block: 'nearest'});
    text($('announce'), $('past').firstElementChild.querySelector('.headline').textContent);
  }
  ui.news = shown;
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
  const done = await onSession(id, () => post('api/session/rebuild', {id}));
  if (done) {
    watch(id);
    delete ui.open[id];  // the new report opens its panel
    forgetAttendance(id);
    const found = (ui.sessions || []).find((s) => s.id === id);
    if (found) found.state = 'finishing';  // until the server says so
    ui.state.stopped = false;
  }
  refresh();
  const row = $('past').querySelector(`[data-key="${id}"]`);
  if (done && row) row.focus();
}

async function remove(id) {
  if (await onSession(id, () => post('api/session/delete', {id}))) {
    ui.confirmDelete = null;
    ui.sessions = ui.sessions.filter((s) => s.id !== id);
    delete panels[id];
  }
  refresh();
}

// ---- attendance ------------------------------------------------------------------------------------

// One panel per session, the same in the action box and in a past row. It is built once and then only its
// texts and list items change, so that polling leaves the focus, the scrolling and an open list alone.
const panels = {};

function panelFor(id) {
  if (panels[id]) return panels[id];
  const p = {id, seminar: '', data: null, asked: 0, fetchedFor: null, loadError: '', error: '',
    queue: Promise.resolve(), pending: new Set(), loading: false, copied: '', manual: false};
  p.node = make('div', 'attendance');
  p.node.tabIndex = -1;
  p.node.setAttribute('role', 'group');
  p.node.setAttribute('aria-label', 'Attendance');
  const add = (node, parent = p.node) => { parent.append(node); return node; };
  p.message = add(make('p', 'hint'));
  p.summary = add(make('p', 'name'));
  p.unsorted = add(make('p', 'strong'));
  p.warning = add(make('p', 'tip'));
  const actions = add(make('div', 'row'));
  p.copy = add(button('Copy for WhatsApp', 'second', 'copy', () => copyText(p)), actions);
  p.rebuild = add(button('Rebuild', 'second', 'rebuild', () => finish(id)), actions);
  p.rebuildHint = add(make('p', 'hint'));
  p.status = add(make('p', 'strong'));
  p.status.setAttribute('role', 'status');
  p.area = add(make('pre', 'copytext'));
  p.area.tabIndex = 0;
  p.area.setAttribute('aria-label', 'Text for WhatsApp');
  p.problem = add(make('p', 'error'));
  p.problem.setAttribute('role', 'status');
  p.sort = add(make('div', 'box'));
  p.sortHead = add(make('h3'), p.sort);
  p.allGuests = add(button('All are guests', 'second', 'all-guests', () => choose(p,
    p.data.unknown.filter((u) => u.maybe_guest).map((u) => ({name: u.name, action: 'guest'})))), p.sort);
  p.unknown = add(make('ul', 'people'), p.sort);
  p.folds = {};
  for (const [key, label] of [['attended', 'Attended'], ['guests', 'Guests'], ['not_joined', 'Not joined'],
    ['team', 'Hosts and helpers'], ['choices', 'Your choices']]) {
    const fold = add(make('details'));
    p.folds[key] = {fold, label, head: add(make('summary', '', label), fold), list: add(make('ul', 'people'), fold)};
  }
  panels[id] = p;
  return p;
}

// Read again when next shown; what was chosen before this is in the report.
function forgetAttendance(id) {
  const p = panels[id];
  if (p) Object.assign(p, {fetchedFor: null, copied: '', manual: false, error: ''});
}

async function loadAttendance(p) {
  const asked = ++p.asked;
  p.loading = true;
  try {
    // the first look at a big class list can take a while
    const data = await get('api/session/attendance?id=' + encodeURIComponent(p.id), 180000);
    if (asked !== p.asked) return;
    p.data = data;
    p.loadError = '';
  } catch (e) {
    if (asked !== p.asked) return;
    p.loadError = e.retry ? p.loadError : e.message;
    p.failed = true;  // the next poll asks again
  }
  p.loading = false;
  render();
}

// While recording the list changes all the time; a past session only when something was done to it.
function pollAttendance() {
  const active = ui.state && ui.state.active;
  if (active && active.state === 'recording' && !panelFor(active.id).loading) loadAttendance(panelFor(active.id));
  for (const p of Object.values(panels)) {
    if (p.failed) { p.failed = false; p.fetchedFor = null; }
  }
}

// One after another, so that a click made while another is being saved isn't lost. Buttons stay enabled: a
// disabled one loses the focus.
function choose(p, choices) {
  const asked = JSON.stringify(choices);
  if (p.pending.has(asked)) return;  // a double click would undo twice
  if (!p.pending.size) p.error = '';
  p.pending.add(asked);
  render();
  p.queue = p.queue.then(() => sendChoices(p, choices)).finally(() => { p.pending.delete(asked); render(); });
}

async function sendChoices(p, choices) {
  try {
    for (const choice of choices) await post('api/choice', {seminar: p.seminar, ...choice});
  } catch (e) {
    p.error = e.message;
  }
  for (const other of Object.values(panels)) other.fetchedFor = null;  // choices hold for every session of a seminar
  p.fetchedFor = p.node.closest('#past') ? (ui.sessions.find((s) => s.id === p.id) || {}).state : null;
  await loadAttendance(p);
}

async function copyText(p) {
  const value = p.data.text;
  try {
    await navigator.clipboard.writeText(value);
    p.manual = false;
    p.copied = 'Copied. Paste it into WhatsApp.';
  } catch {
    p.manual = true;
    p.copied = "Couldn't copy by itself. The text is selected: press Ctrl+C.";
  }
  render();
  if (p.manual) {
    p.area.focus();
    window.getSelection().selectAllChildren(p.area);
  }
}

function picker(prompt, label, groups) {
  const select = make('select');
  select.dataset.act = 'pick';
  select.setAttribute('aria-label', label);
  const first = make('option', '', prompt);
  first.value = '';
  select.append(first);
  for (const [heading, names] of groups) {
    if (!names.length) continue;
    const group = make('optgroup');
    group.label = heading;
    group.append(...names.map((name) => {
      const option = make('option', '', name);
      option.value = name;
      return option;
    }));
    select.append(group);
  }
  return select;
}

function small(label, spoken, act, run) {
  const node = button(label, 'second small', act, run);
  node.setAttribute('aria-label', `${label}: ${spoken}`);
  return node;
}

// The button that uses what is picked; with nothing picked it goes to the list instead.
const pickButton = (label, spoken, select, run) =>
  small(label, spoken, 'use', () => (select.value ? run(select.value) : select.focus()));

function unknownItem(p, u) {
  const item = make('li');
  // a name like someone on the class list is told in the server's words
  item.append(u.note ? make('span', 'note', u.note) : make('span', 'who', u.shown || u.name));
  const actions = make('div', 'row');
  if (p.data.roster.length) {
    const likely = new Set(u.suggest);
    const select = picker('Pick from the class list…', `Who is ${u.name}?`,
      [['Likely', u.suggest], ['Class list', p.data.roster.filter((n) => !likely.has(n))]]);
    actions.append(select, pickButton('Same person', u.name, select,
      (person) => choose(p, [{name: u.name, action: 'person', person}])));
  }
  actions.append(small('Guest', u.name, 'guest', () => choose(p, [{name: u.name, action: 'guest'}])),
    small("Don't count", u.name, 'skip', () => choose(p, [{name: u.name, action: 'skip'}])));
  if (u.shown && p.seminar) {  // a helper known only by a symbol
    actions.append(small('Count as participant', u.name, 'count',
      () => choose(p, [{name: u.name, action: 'count'}])));
  }
  item.append(actions);
  return item;
}

function attendedItem(p, name) {
  const item = make('li');
  item.append(make('span', 'who', name));
  if (p.seminar) item.append(small("Don't count", name, 'skip', () => choose(p, [{name, action: 'skip'}])));
  return item;
}

function guestItem(p, name) {
  const item = make('li');
  item.append(make('span', 'who', name));
  const others = p.data.guests.filter((g) => g !== name);
  if (others.length) {
    const actions = make('div', 'row');
    const select = picker('Same guest as…', `${name} is the same guest as`, [['Guests', others]]);
    actions.append(select, pickButton('Merge', name, select,
      (person) => choose(p, [{name, action: 'guest', person}])));
    item.append(actions);
  }
  return item;
}

const plainItem = (p, name) => make('li', '', name);
// a host Zoom marks, or a line of text, stays as it is; a helper known by a symbol can be moved
const teamItem = (p, t) => (t.helper ? unknownItem(p, t.helper) : plainItem(p, t.name));

function choiceItem(p, choice) {
  const item = make('li');
  item.append(make('span', 'who', choice.label),
    small('Undo', choice.label, 'undo', () => choose(p, [{name: choice.name, action: 'undo'}])));
  return item;
}

// Items keyed by name; one with its list open is left as it is until the focus moves on.
function listItems(p, list, items, key, data, build) {
  const old = new Map(Array.from(list.children, (node) => [node.dataset.key, node]));
  const signature = (item) => {
    const node = old.get(key(item));
    if (node && node.contains(document.activeElement) && document.activeElement.tagName === 'SELECT') {
      return node.dataset.signature;
    }
    return JSON.stringify(data(item));
  };
  keyed(list, items, key, signature, (item) => {
    const node = build(p, item);
    const before = old.get(key(item));
    const picked = before && before.querySelector('select');
    const select = node.querySelector('select');
    if (picked && select) {
      select.value = picked.value;
      if (select.selectedIndex < 0) select.value = '';
    }
    return node;
  });
}

function renderAttendance(p, seminar, recording) {
  p.seminar = seminar;
  const data = p.data;
  const found = !!(data && data.available);
  const held = p.node.contains(document.activeElement) ? document.activeElement : null;
  const at = held ? Array.from(p.unknown.children).findIndex((node) => node.contains(held)) : -1;
  let message = '';
  if (!data) message = p.loadError || 'Reading the attendance…';
  else if (!data.available) {
    message = recording ? 'Attendance appears here in a moment.'
      : "Attendance isn't available for this recording. Rebuild the report to get it.";
  }
  note(p.message, message);
  note(p.summary, found && `Attended: ${data.attended.length} · Guests: ${data.guests.length}`);
  // names with a note first, then the rest; a helper with a note is here and not under Hosts and helpers
  const helpers = found ? data.helpers : [];
  const noted = found ? [...data.unknown, ...helpers].filter((u) => u.note) : [];
  const open = found ? [...noted, ...data.unknown.filter((u) => !u.note)] : [];
  const unsorted = open.length;
  note(p.unsorted, unsorted && (unsorted === 1 ? "1 name is still open. It isn't in the text."
    : `${unsorted} names are still open. They aren't in the text.`));
  text(p.sortHead, !noted.length ? 'Unsorted names' : noted.length === unsorted ? 'Notes' : 'Notes and unsorted names');
  note(p.warning, found && data.warning);
  p.copy.hidden = !found;
  const offer = !recording && !!data && (!data.available || data.outdated);
  p.rebuild.hidden = !offer;
  text(p.rebuild, ui.busy[p.id] ? 'Starting…' : 'Rebuild');
  note(p.rebuildHint, offer && found && "The report's numbers differ from these. Rebuild it to make them the same.");
  if (found && p.copiedText !== data.text) {  // what was copied is out of date
    if (p.copiedText !== undefined && document.activeElement !== p.area) { p.copied = ''; p.manual = false; }
    p.copiedText = data.text;
  }
  note(p.status, p.pending.size ? 'Saving…' : p.copied);
  if (p.manual) text(p.area, data.text);  // unchanged text keeps its selection
  p.area.hidden = !p.manual;
  note(p.problem, p.error || (data ? p.loadError : ''));
  p.sort.hidden = !unsorted;
  p.allGuests.hidden = !(found && data.unknown.some((u) => u.maybe_guest));
  for (const {fold} of Object.values(p.folds)) fold.hidden = !found;
  if (found) {
    listItems(p, p.unknown, open, (u) => u.name, (u) => [u, data.roster], unknownItem);
    const byShown = new Map(helpers.map((h) => [h.shown, h]));
    const team = data.team.filter((n) => !(byShown.get(n) || {}).note)
      .map((n) => ({name: n, helper: byShown.get(n)}));
    const inNotes = data.team.length - team.length;
    if (inNotes) team.push({name: inNotes === 1 ? '1 more is in Notes.' : `${inNotes} more are in Notes.`});
    const lists = {
      attended: [attendedItem, (n) => n, (n) => n],
      guests: [guestItem, (n) => n, (n) => [n, data.guests]],
      not_joined: [plainItem, (n) => n, (n) => n],
      team: [teamItem, (t) => t.name, (t) => [t, data.roster]],
      choices: [choiceItem, (c) => c.name + '\n' + c.label, (c) => c],
    };
    for (const [name, [build, key, signed]] of Object.entries(lists)) {
      const part = p.folds[name];
      // two guests or two helpers can be shown the same way
      const items = name === 'choices' ? data[name] : name === 'team' ? team : Array.from(new Set(data[name]));
      const check = name === 'not_joined' && data.check ? ` – ${data.check}` : '';
      text(part.head, `${part.label} (${data[name].length})${check}`);
      part.fold.hidden = !data[name].length;
      listItems(p, part.list, items, key, signed, build);
    }
  }
  // what had the focus is gone: the next unsorted name, else the panel
  if (held && (!held.isConnected || held.closest('[hidden]'))) {
    const next = p.unknown.children[Math.min(at, p.unknown.children.length - 1)];
    const control = at >= 0 && next && !p.sort.hidden && next.querySelector('select, button');
    (control || p.node).focus({preventScroll: true});
  }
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
  const ticket = ++list.ticket;
  try {
    const found = await get('api/class-list?seminar=' + encodeURIComponent(name));
    if (ticket !== list.ticket) return;
    list.savedFor = name;
    list.saved = new Set(found.rows.map((r) => r.name)).size;
    list.lookupError = '';
  } catch (e) {
    if (ticket !== list.ticket) return;
    list.lookupError = e.status ? e.message : '';  // savedFor stays: the next poll asks again
  }
  list.asking = null;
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
  note($('list-error'), list.error || list.lookupError);
  $('list-save').hidden = !names.length;
  // not before it is known whether this replaces a saved list
  $('list-save').disabled = list.pending || list.saving || list.savedFor !== seminarName();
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
    const found = await post('api/class-list/preview', body);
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
    const done = await post('api/class-list', {seminar, rows: list.preview.rows, columns: list.preview.columns});
    if (seminarName() === seminar) $('seminar').value = done.seminar;
    list.ticket++;  // an older look for the list must not undo this
    list.asking = null;
    list.lookupError = '';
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

function renderStart(mode) {
  const starting = mode === 'starting';
  // only when idle: the server knows whether it stopped by itself
  note($('stopped'), mode === 'idle' && ui.state.stopped
    && 'Recording has stopped. Press Start recording to carry on.');
  $('until').disabled = starting;
  const name = seminarName();
  const until = stopTime();
  text($('until-hint'), until.hint);
  const ready = ui.state.zoom.state === 'ready';
  // the messages say "Press Start recording", so the button does too while one is showing
  const plain = ready || ui.state.stopped || ui.startError;
  text($('start'), starting ? 'Starting…' : plain ? 'Start recording' : 'Start anyway');
  $('start').disabled = starting || !name;
  let hint = '';
  if (starting) hint = 'This can take up to a minute.';
  else if (!name) hint = 'Type the seminar name (step 1) to start.';
  else {
    const said = [];
    // "stopped" says the same in its own words
    if (ui.state.carries === name && !ui.state.stopped) said.push("Carries on this evening's recording.");
    if (list.savedFor === name && !list.saved && !hasDraft()) said.push("No class list: the report won't show who didn't join.");
    hint = said.join(' ');
  }
  text($('start-note'), hint);
  // nothing is recorded yet, so this Stop doesn't ask first
  const active = ui.state.active;
  const stopping = !!active && ui.stopping === active.id;
  $('start-stop').hidden = !(starting && active && active.state !== 'finishing');
  text($('start-stop'), stopping ? 'Stopping…' : 'Stop');
  $('start-stop').disabled = stopping;
  note($('start-error'), ui.startError || (starting && ui.stopError));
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
      const done = await post('api/start', {seminar, until: until.value});
      ui.startedId = done.id;
      watch(done.id);
    } catch (e) {
      ui.starting = false;
      ui.startError = e.message;
      if (ui.state.active && ui.state.active.state === 'starting') ui.state.active = null;
    }
    refresh();
    if (ui.startError) $('start').focus({preventScroll: true});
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
    await post('api/stop', {id: active.id});
  } catch (e) {
    ui.stopping = null;
    ui.stopError = e.message;
  }
  refresh();
  if (ui.stopError) $(boxMode() === 'starting' ? 'start-stop' : 'stop').focus();
}

// ---- wiring ----------------------------------------------------------------------------------------

let nameTimer = null;
$('seminar').addEventListener('input', () => {
  ui.typedName = true;
  ui.startError = '';
  list.changing = false;
  list.error = '';
  list.lookupError = '';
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
$('start-stop').addEventListener('click', stop);
$('stop').addEventListener('click', () => askStop(true));
$('stop-no').addEventListener('click', () => askStop(false));
$('stop-yes').addEventListener('click', stop);
document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });
poll();
