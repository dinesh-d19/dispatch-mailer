/* Queue screen behaviour. Small on purpose: htmx does the server round trips,
   this only handles what is purely local — how many rows are ticked, and the
   drop zone. */

/* The ticks on the list cards. htmx redraws a card whenever something about it
   changes — its scan is read, a gap on it is closed, it is being sent — and a
   redrawn card arrives unticked. So the set of ticked dispatches is kept here,
   not in the checkboxes, and put back after every redraw. It is kept for the
   browser tab (sessionStorage), so a reload does not lose a half-made choice,
   but a new day in a new tab starts with nothing ticked. */
const QUEUE_KEY = 'dispatch-ticked';
let queueTicked = new Set();
try { queueTicked = new Set(JSON.parse(sessionStorage.getItem(QUEUE_KEY) || '[]')); } catch (e) {}

function queueSave() {
  try { sessionStorage.setItem(QUEUE_KEY, JSON.stringify([...queueTicked])); } catch (e) {}
}

function queueCount() {
  // A card that can no longer be sent — sent, being sent, gone back to held —
  // drops out of the choice rather than being sent by a stale tick.
  document.querySelectorAll('.ditem-tick').forEach(function (box) {
    if (box.disabled) { queueTicked.delete(box.value); box.checked = false; }
    else { box.checked = queueTicked.has(box.value); }
  });
  const onScreen = new Set([...document.querySelectorAll('.ditem-tick')].map(b => b.value));
  [...queueTicked].forEach(id => { if (!onScreen.has(id)) queueTicked.delete(id); });
  queueSave();
  const n = queueTargets().length;
  document.querySelectorAll('.selcount').forEach(el => { el.textContent = n; });
  const button = document.getElementById('send-selected');
  if (button) {
    button.disabled = n === 0;
    button.title = queueTicked.size ? 'The ticked dispatches'
      : (n ? 'The dispatch open on the right' : 'Tick dispatches, or open one that is ready');
  }
}

/* What the footer's Open in Outlook acts on: the ticked dispatches; with none
   ticked, the dispatch open in the pane, if it can go — its tick in the list is
   enabled exactly when it can, and is redrawn with every save on the pane. */
function queueTargets() {
  if (queueTicked.size) return [...queueTicked];
  const pane = document.getElementById('detail-pane');
  const id = pane && pane.dataset.dispatchId;
  const tick = id && document.querySelector(`.ditem-tick[value="${id}"]`);
  return tick && !tick.disabled ? [id] : [];
}

document.addEventListener('change', function (e) {
  if (!e.target.matches || !e.target.matches('.ditem-tick')) return;
  if (e.target.checked) queueTicked.add(e.target.value); else queueTicked.delete(e.target.value);
  queueCount();
});

/* Live: one last look before anything reaches a customer. */
document.addEventListener('submit', function (e) {
  if (e.target.id !== 'send-form') return;
  const footer = document.getElementById('appfooter');
  const n = queueTicked.size;
  if (footer && footer.dataset.live === '1' &&
      !confirm('Send ' + n + ' mail' + (n === 1 ? '' : 's') + ' to customers now?\n\n'
               + 'Each goes from the office mailbox with its invoice PDF attached.')) {
    e.preventDefault();
    return;
  }
  // They are on their way; the cards will say SENDING. Nothing stays ticked.
  queueTicked.clear();
  queueSave();
});

document.addEventListener('htmx:afterSettle', queueCount);
document.addEventListener('htmx:oobAfterSwap', queueCount);
document.addEventListener('DOMContentLoaded', function () {
  queueCount();

  const zone = document.getElementById('dropzone');
  if (!zone) return;
  const input = zone.querySelector('input[type=file]');

  ['dragenter', 'dragover'].forEach(name => zone.addEventListener(name, e => {
    e.preventDefault(); zone.classList.add('over');
  }));
  ['dragleave', 'drop'].forEach(name => zone.addEventListener(name, e => {
    e.preventDefault(); zone.classList.remove('over');
  }));

  /* Sent in the background, with the percentage on the drop zone as it goes:
     a plain form post showed nothing at all while a batch uploaded, and a big
     one over the internet looked like a frozen page. When the server has read
     them, the queue opens with its summary of what was added. If anything
     about the background send fails, the ordinary form post takes over. */
  function upload(files) {
    const form = zone.closest('form');
    const data = new FormData();
    Array.from(files).forEach(f => data.append('invoices', f));
    const label = zone.querySelector('.dz-idle');
    const say = text => { if (label) label.textContent = text; };
    const n = files.length;
    zone.classList.add('is-uploading');
    say(`Uploading ${n} file${n === 1 ? '' : 's'}… 0%`);
    const xhr = new XMLHttpRequest();
    xhr.open('POST', form.action);
    xhr.setRequestHeader('X-Upload-Async', '1');
    xhr.upload.onprogress = e => {
      if (!e.lengthComputable) return;
      const pct = Math.round(e.loaded / e.total * 100);
      say(pct < 100 ? `Uploading ${n} file${n === 1 ? '' : 's'}… ${pct}%`
                    : `Reading ${n} invoice${n === 1 ? '' : 's'}…`);
    };
    xhr.onload = () => {
      let next = null;
      try { next = JSON.parse(xhr.responseText).redirect; } catch (e) {}
      if (xhr.status === 200 && next) { location.href = next; return; }
      input.files = files; form.submit();
    };
    xhr.onerror = () => { input.files = files; form.submit(); };
    xhr.send(data);
  }

  zone.addEventListener('drop', e => {
    if (!e.dataTransfer.files.length) return;
    upload(e.dataTransfer.files);
  });
  /* Choosing files from the dialog uploads too — there is nothing to confirm,
     the next screen is the answer. */
  input.addEventListener('change', () => {
    if (input.files.length) upload(input.files);
  });
});


/* Open in Outlook: through the MailStream helper on this PC.

   The server makes a one-time ticket for the mails and a mailstream: link
   carrying it; following the link wakes the helper (installed once from
   /helper), which fetches the mails and opens each in classic Outlook's
   new-message window, table and files included. Nothing downloads. The page
   watches for the helper to say each mail is open, then shows the queue; if
   nothing has picked the ticket up after a few seconds, it says how to set
   this PC up. */
/* Open in Outlook (26 Oct 2026): one round trip, then the helper is launched.

   A browser lets a page start another app (the mailstream: link) only for a
   few seconds after a click. Two round trips on a busy server — the freight
   check, then the ticket — ran past that, the launch was silently dropped, and
   the office clicked again (and again). So: one request brings the ticket and
   any freight question together; Proceed anyway launches that ticket from its
   own click; a second click while one is on its way does nothing; and if the
   helper has not picked the mail up within a few seconds, a button launches
   the same ticket again from a fresh click, instead of leaving the office to
   guess. */
let outlookBusy = false;
const HANDOFF_FRESH_MS = 100000;          // tickets last 120 s on the server

async function outlookOpen(ids, button, options) {
  ids = (ids || []).map(String).filter(Boolean);
  if (!ids.length || outlookBusy) return;
  outlookBusy = true;
  if (button) button.disabled = true;
  outlookNote('ok', `Getting ${ids.length === 1 ? 'the mail' : ids.length + ' mails'} ready…`);
  const body = new URLSearchParams();
  ids.forEach(id => body.append('id', id));
  let handoff = null;
  try {
    const reply = await fetch('/outlook/handoff', {method: 'POST', body});
    handoff = await reply.json();
  } catch (e) { handoff = {ok: false, errors: [e.message]}; }
  if (!handoff || !handoff.ok) {
    outlookNote('error', (handoff && handoff.errors || ['Could not open the mail.']).join(' · '));
    outlookBusy = false;
    if (button) button.disabled = false;
    return;
  }
  handoff.madeAt = Date.now();
  // SM Express and Delhivery mails with no freight: asked about, never held
  // back (6 Oct 2026). Proceed anyway is a click of its own, so the launch
  // from it is always allowed.
  if (!(options && options.freightOk) && (handoff.warnings || []).length) {
    outlookBusy = false;
    if (button) button.disabled = false;
    outlookNoteClear();
    freightAsk(handoff.warnings, () => {
      if (Date.now() - handoff.madeAt > HANDOFF_FRESH_MS) outlookOpen(ids, button, {freightOk: true});
      else outlookLaunch(handoff, ids, button);
    });
    return;
  }
  outlookLaunch(handoff, ids, button);
}

function outlookLaunch(handoff, ids, button) {
  outlookBusy = true;
  if (button) button.disabled = true;
  const what = handoff.ids.length === 1 ? 'the mail' : handoff.ids.length + ' mails';
  const launch = () => { window.location.href = handoff.link; };   // the page stays; the helper takes it
  outlookNote('ok', `Opening ${what} in Outlook…`);
  launch();
  const started = Date.now();
  let offered = false;
  let stopped = false;
  const done = () => { stopped = true; outlookBusy = false; if (button) button.disabled = false; };
  // One question at a time: each waits for the answer before the next is
  // asked. Fired every second regardless, they piled up on a slow link and
  // held up the office's own clicks behind them (26 Oct 2026).
  const ask = async () => {
    if (stopped) return;
    let state = null;
    try { state = await (await fetch(`/outlook/handoff/${handoff.ticket}/status`)).json(); } catch (e) {}
    if (stopped) return;
    const open = state && state.ok ? state.confirmed.length : 0;
    if (state && state.ok && open >= state.ids.length) {
      done();
      outlookFinished({opened: state.confirmed, errors: handoff.errors}, ids);
      return;
    }
    if (state && state.fetched && !offered) {
      outlookNote('ok', `Outlook is opening ${what}…`);
    }
    // Not picked up yet: the browser may have dropped the launch. Offer it
    // again from a fresh click — the same ticket, good for two minutes.
    if (!offered && !(state && state.fetched) && Date.now() - started > 3500) {
      offered = true;
      outlookBusy = false;
      if (button) button.disabled = false;
      outlookNote('warn', `Outlook has not opened ${what} yet.`, null, null,
                  [{label: 'Open in Outlook now', onClick: () => { offered = false; launch(); }},
                   {label: 'Set up this PC', href: '/helper'}]);
    }
    if (Date.now() - started > 120000) { done(); return; }
    setTimeout(ask, 1000);
  };
  setTimeout(ask, 1000);
}

/* Done: what was handed to Outlook, and the list and pane brought up to date
   in place — not by reloading the page, which on a slow link meant every
   script and the stylesheet again before anything showed (26 Oct 2026). */
async function outlookFinished(result, ids) {
  ids.forEach(id => queueTicked.delete(id));
  queueSave();
  outlookNoteClear();
  showOutlookResult(result);
  paneCache.clear();
  await queueRefresh(['dispatch-list', 'list-head', 'queue-tabs']);
  const pane = document.getElementById('detail-pane');
  const open = pane && pane.dataset.dispatchId;
  if (open && !document.getElementById('item-' + open)) {
    // The mail it showed has gone to Outlook and left this list: the next one.
    const next = document.querySelector('a.ditem');
    if (next) next.click();
  } else if (open && window.htmx) {
    htmx.ajax('GET', `/dispatch/${open}/pane${location.search}`, {target: '#detail-pane', swap: 'outerHTML'});
  }
}

function showOutlookResult(result) {
  const main = document.querySelector('main') || document.body;
  const list = document.createElement('ul');
  list.className = 'flashes';
  if (result.opened.length) {
    const li = document.createElement('li');
    li.className = 'ok';
    const n = result.opened.length;
    li.textContent = `${n} mail${n === 1 ? ' is' : 's are'} open in Outlook, with the table and files — ` +
      `check ${n === 1 ? 'it' : 'each one'} and press Send there.`;
    list.appendChild(li);
  }
  (result.errors || []).forEach(text => {
    const li = document.createElement('li');
    li.className = 'error';
    li.textContent = text;
    list.appendChild(li);
  });
  if (list.children.length) {
    main.insertBefore(list, main.firstChild);
    setTimeout(() => list.remove(), 12000);
  }
}

function outlookNoteClear() {
  const list = document.getElementById('outlook-note');
  if (list) list.remove();
}

function outlookNote(kind, text, href, linkText, actions) {
  const main = document.querySelector('main') || document.body;
  let list = document.getElementById('outlook-note');
  if (!list) {
    list = document.createElement('ul');
    list.className = 'flashes';
    list.id = 'outlook-note';
    main.insertBefore(list, main.firstChild);
  }
  const li = document.createElement('li');
  li.className = kind;
  li.textContent = text + (href ? ' ' : '');
  if (href) {
    const a = document.createElement('a');
    a.href = href; a.textContent = linkText || href;
    li.append(a);
  }
  (actions || []).forEach(action => {
    li.append(' ');
    if (action.href) {
      const a = document.createElement('a');
      a.href = action.href; a.textContent = action.label;
      li.append(a);
      return;
    }
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'btn btn-go btn-small note-act';
    b.textContent = action.label;
    b.addEventListener('click', e => { e.stopPropagation(); action.onClick(); });
    li.append(b);
  });
  list.replaceChildren(li);
}

/* A result stored by a page from before 26 Oct 2026, which reloaded itself. */
document.addEventListener('DOMContentLoaded', () => {
  let result = null;
  try { result = JSON.parse(sessionStorage.getItem('outlookResult') || 'null'); } catch (e) {}
  if (!result) return;
  try { sessionStorage.removeItem('outlookResult'); } catch (e) {}
  showOutlookResult(result);
});


/* The dispatch date, DD/MM/YY (5 Oct 2026). Today / Yest. fill in that day in
   India (IST, UTC+5:30, whatever zone this PC is set to); the calendar button
   opens the browser's own picker on a hidden date box and copies its choice
   across; whatever is typed is tidied into DD/MM/YY on leaving the box —
   "5/10/2026" and "051026" alike. Every fill counts as an edit, so the
   unsaved-changes guard below knows about it until it is saved. */
const pad2 = n => String(n).padStart(2, '0');

function shortDate(year, month, day) {
  return `${pad2(day)}/${pad2(month)}/${pad2(year % 100)}`;
}

/* [year, month, day] from DD/MM/YY(YY), or null. Day first, always. */
function parseShortDate(text) {
  const raw = (text || '').trim();
  let m = raw.match(/^(\d{1,2})\s*[\/.\-\s]\s*(\d{1,2})\s*[\/.\-\s]\s*(\d{2}|\d{4})$/);
  if (!m) m = raw.match(/^(\d{2})(\d{2})(\d{2}|\d{4})$/);       // 051026
  if (!m) return null;
  const day = +m[1], month = +m[2];
  const year = m[3].length === 2 ? 2000 + +m[3] : +m[3];
  const check = new Date(Date.UTC(year, month - 1, day));
  if (check.getUTCMonth() !== month - 1 || check.getUTCDate() !== day) return null;
  const now = new Date().getUTCFullYear();
  if (year < 2020 || year > now + 1) return null;
  return [year, month, day];
}

function dispatchDateBox(el) {
  return el.closest('.date-quick').querySelector('.date-short');
}

function setShortDate(box, value) {
  box.value = value;
  dispatchDateCheck(box);
  box.dispatchEvent(new Event('input', {bubbles: true}));
  box.dispatchEvent(new Event('change', {bubbles: true}));
}

function setDispatchDate(button, daysAgo) {
  // The UTC parts of a moment shifted by +5:30 are the IST date.
  const day = new Date(Date.now() + 330 * 60000 - daysAgo * 86400000);
  setShortDate(dispatchDateBox(button),
               shortDate(day.getUTCFullYear(), day.getUTCMonth() + 1, day.getUTCDate()));
}

function pickDispatchDate(button) {
  const box = dispatchDateBox(button);
  const native = button.closest('.date-quick').querySelector('.date-native');
  const now = parseShortDate(box.value);
  native.value = now ? `${now[0]}-${pad2(now[1])}-${pad2(now[2])}` : '';
  native.onchange = () => {
    const [y, m, d] = (native.value || '').split('-').map(Number);
    if (y) setShortDate(box, shortDate(y, m, d));
    box.focus();
  };
  try { native.showPicker(); } catch (e) { native.focus(); native.click(); }
}

/* Tidy what was typed, and say plainly when it is not a date: the form will
   not save until it is, which is better than a date quietly dropped. */
function dispatchDateCheck(box) {
  const text = box.value.trim();
  const parts = text ? parseShortDate(text) : null;
  if (parts) box.value = shortDate(...parts);
  box.setCustomValidity(!text || parts ? '' : 'Write the dispatch date as DD/MM/YY, e.g. 05/10/26');
  box.classList.toggle('is-bad', !!text && !parts);
}
document.addEventListener('focusout', e => {
  if (e.target.classList && e.target.classList.contains('date-short')) dispatchDateCheck(e.target);
});
document.addEventListener('submit', e => {
  const box = e.target.querySelector && e.target.querySelector('.date-short');
  if (box) {
    dispatchDateCheck(box);
    if (!box.checkValidity()) { e.preventDefault(); e.stopImmediatePropagation(); box.reportValidity(); }
  }
}, true);


/* Unsaved dispatch details.

   The Edit details form saves only on "Save details". Anything that would redraw
   the pane or leave the page — another dispatch in the list, a change elsewhere
   in the pane, Open in Outlook, another page — first asks: save, discard, or
   keep editing. A box is changed when its value differs from what the server
   drew (defaultValue), so typing a value back to what it was is not a change. */
function unsavedForm() {
  const form = document.querySelector('#detail-pane form.editgrid');
  if (!form) return null;
  const changed = Array.from(form.elements).some(el =>
    el.tagName === 'INPUT' && el.type !== 'hidden' && el.type !== 'button' && el.type !== 'submit'
    && !el.classList.contains('date-native') && el.value !== el.defaultValue);
  return changed ? form : null;
}

let unsavedPending = null;          // what to do once saved or discarded
let unsavedBypass = false;          // set while replaying a request the guard already let through

function unsavedAsk(proceed, cancel) {
  unsavedPending = {proceed, cancel};
  document.getElementById('unsaved-backdrop').hidden = false;
  const modal = document.getElementById('unsaved-modal');
  modal.hidden = false;
  modal.querySelector('[data-unsaved="save"]').focus();
}

function unsavedClose() {
  document.getElementById('unsaved-backdrop').hidden = true;
  document.getElementById('unsaved-modal').hidden = true;
}

/* Back to the dispatch that is actually open: the click on another one in the
   list has already lit it up. */
function unsavedRestoreSelection() {
  const pane = document.getElementById('detail-pane');
  const id = pane && pane.dataset.dispatchId;
  document.querySelectorAll('.ditem.on').forEach(e => e.classList.remove('on'));
  const item = id && document.getElementById('item-' + id);
  if (item) item.classList.add('on');
}

function unsavedChoose(choice) {
  const pending = unsavedPending;
  const form = unsavedForm();
  unsavedClose();
  unsavedPending = null;
  if (!pending) return;
  if (choice === 'stay' || !form) {
    if (choice === 'stay') { pending.cancel && pending.cancel(); unsavedOpenForm(); return; }
    pending.proceed();              // nothing left unsaved after all
    return;
  }
  if (choice === 'discard') {
    form.reset();
    pending.proceed();
    return;
  }
  // A box the browser itself refuses (cartons below zero) never reaches the
  // server: show it and stay.
  if (!form.checkValidity()) {
    pending.cancel && pending.cancel();
    form.hidden = false;
    form.reportValidity();
    return;
  }
  // Save: carry on only if it saved. A refused save draws the pane again with
  // the reason beside the button and the form open — the operator stays there.
  document.body.addEventListener('htmx:afterSettle', function done(e) {
    if (!e.detail.target || e.detail.target.id !== 'detail-pane') return;
    document.body.removeEventListener('htmx:afterSettle', done);
    if (!e.detail.successful || document.querySelector('#detail-pane form.editgrid .err-flash')) {
      pending.cancel && pending.cancel();
      return;
    }
    pending.proceed();
  });
  form.requestSubmit();
}

function unsavedOpenForm() {
  const form = document.querySelector('#detail-pane form.editgrid');
  if (!form) return;
  form.hidden = false;
  const toggle = document.querySelector('#detail-pane .edit-toggle');
  if (toggle) toggle.setAttribute('aria-expanded', 'true');
  const first = Array.from(form.elements).find(el => el.tagName === 'INPUT' && el.value !== el.defaultValue);
  if (first) first.focus();
}

document.addEventListener('click', e => {
  const button = e.target.closest('[data-unsaved]');
  if (button) unsavedChoose(button.dataset.unsaved);
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && unsavedPending) { e.preventDefault(); unsavedChoose('stay'); }
});

/* htmx: anything that redraws the pane, from outside the form being edited. */
document.addEventListener('htmx:confirm', e => {
  if (unsavedBypass) return;
  const form = unsavedForm();
  if (!form) return;
  const elt = e.detail.elt;
  if (form.contains(elt)) return;                       // the form's own Save
  const pane = document.getElementById('detail-pane');
  const target = e.detail.target;
  const touchesPane = elt.classList.contains('ditem')
    || (target && pane && (target === pane || pane.contains(target)));
  if (!touchesPane) return;                             // a list entry asking after itself
  e.preventDefault();
  if (elt === pane) return;                             // the pane's own poll waits until saved
  if (unsavedPending) return;
  const issue = e.detail.issueRequest;
  const itemId = elt.classList.contains('ditem') ? elt.id : null;
  unsavedAsk(() => {
    // After a save the pane is new; a list entry is still there to click again.
    const again = itemId && document.getElementById(itemId);
    unsavedBypass = true;
    try { if (again) again.click(); else issue(true); } finally { unsavedBypass = false; }
  }, unsavedRestoreSelection);
});

/* Open in Outlook builds the mail from what is saved. */
(function () {
  const open = window.outlookOpen;
  window.outlookOpen = function (ids, button, options) {
    if (unsavedForm()) { unsavedAsk(() => open(ids, button, options)); return; }
    return open(ids, button, options);
  };
})();

/* Ordinary links and full-page forms (the menu, Settings, removing a dispatch). */
document.addEventListener('click', e => {
  if (unsavedBypass || e.defaultPrevented || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey) return;
  const link = e.target.closest('a[href]');
  if (!link || link.classList.contains('ditem') || link.target === '_blank' || link.hasAttribute('download')) return;
  if (link.getAttribute('href').startsWith('#') || !unsavedForm()) return;
  e.preventDefault();
  unsavedAsk(() => { window.location.href = link.href; });
}, true);

document.addEventListener('submit', e => {
  if (unsavedBypass || !unsavedForm()) return;
  const form = e.target;
  if (form.closest('#detail-pane form.editgrid') || form.hasAttribute('hx-post') || form.hasAttribute('hx-get')) return;
  e.preventDefault();
  e.stopImmediatePropagation();
  const submitter = e.submitter;
  unsavedAsk(() => {
    unsavedBypass = true;
    try { form.requestSubmit(submitter || undefined); } finally { unsavedBypass = false; }
  });
}, true);

/* Closing the tab or typing another address: the browser asks in its own words. */
window.addEventListener('beforeunload', e => {
  if (unsavedForm()) { e.preventDefault(); e.returnValue = ''; }
});


/* The list, redrawn in place (5 Oct 2026). Sent by the server as
   "queue-changed" when a scan finishes being read — it moves up into its
   first-in-first-out place among the rows that are read — or when a row has
   gone, joined to the other invoice of its consignment. The tab counts and
   the list's heading come with it; the ticks are put back by queueCount. */
let queueRefreshTimer = null;
let queueRefreshParts = new Set();
function queueRefreshSoon(parts) {
  parts.forEach(p => queueRefreshParts.add(p));
  clearTimeout(queueRefreshTimer);
  queueRefreshTimer = setTimeout(() => {               // several at once: one redraw
    const wanted = [...queueRefreshParts];
    queueRefreshParts = new Set();
    queueRefresh(wanted);
  }, 250);
}
document.addEventListener('queue-changed', () => queueRefreshSoon(['dispatch-list', 'list-head', 'queue-tabs']));
/* After a save on the pane: its own list entry is redrawn with it already, so
   only the counts — Open, Ready, Held — and the heading. */
document.addEventListener('queue-counts', () => queueRefreshSoon(['list-head', 'queue-tabs']));

async function queueRefresh(parts) {
  if (!document.getElementById('dispatch-list')) return;
  let html;
  try {
    const response = await fetch(location.href, {credentials: 'same-origin'});
    if (!response.ok) return;
    html = await response.text();
  } catch (e) { return; }
  const fresh = new DOMParser().parseFromString(html, 'text/html');
  (parts || ['dispatch-list', 'list-head', 'queue-tabs']).forEach(id => {
    const now = document.getElementById(id), next = fresh.getElementById(id);
    if (now && next) {
      const node = document.importNode(next, true);
      now.replaceWith(node);
      if (window.htmx) htmx.process(node);
    }
  });
  queueCount();
}


/* "Freight charges are empty for SM Express Logistics. Do you want to proceed
   without adding freight?" (6 Oct 2026). Proceed anyway opens Outlook as it
   is; Go back takes the operator to the freight cell — the dispatch is opened
   on the right first if it is not the one there, and an SM Express cell, set
   only from the calculator, opens the calculator instead. */
let freightAskPending = null;

function freightAsk(warnings, proceed) {
  freightAskPending = {warnings, proceed};
  const first = warnings[0];
  const text = document.getElementById('freight-ask-text');
  const list = document.getElementById('freight-ask-list');
  if (warnings.length === 1) {
    text.textContent = `Freight charges are empty for ${first.courier}` +
      `${first.invoice_no ? ` (${first.invoice_no})` : ''}. Do you want to proceed without adding freight?`;
    list.hidden = true;
  } else {
    text.textContent = `Freight charges are empty for ${warnings.length} of these mails. ` +
      'Do you want to proceed without adding freight?';
    list.replaceChildren(...warnings.map(w => {
      const li = document.createElement('li');
      li.textContent = `${w.invoice_no || 'Dispatch ' + w.id} — ${w.courier}`;
      return li;
    }));
    list.hidden = false;
  }
  document.getElementById('freight-ask-backdrop').hidden = false;
  const modal = document.getElementById('freight-ask');
  modal.hidden = false;
  modal.querySelector('[data-freight-ask="back"]').focus();
}

function freightAskClose() {
  document.getElementById('freight-ask-backdrop').hidden = true;
  document.getElementById('freight-ask').hidden = true;
  const pending = freightAskPending;
  freightAskPending = null;
  return pending;
}

function freightGoTo(warning) {
  if (typeof mailPreviewIsOpen === 'function' && mailPreviewIsOpen()) mailPreviewClose();
  const focusCell = () => {
    if (warning.calculator && typeof freightOpen === 'function') { freightOpen(); return; }
    const row = document.querySelector('#detail-pane tr[data-key="freight"]');
    const cell = row && (row.querySelector('textarea[name="value"]') || row.querySelector('textarea'));
    if (cell) {
      cell.scrollIntoView({block: 'center', behavior: 'smooth'});
      cell.focus();
    } else if (typeof freightOpen === 'function') {
      freightOpen();                       // no freight row on the mail yet: the calculator adds one
    }
  };
  const pane = document.getElementById('detail-pane');
  if (pane && pane.dataset.dispatchId === String(warning.id)) { focusCell(); return; }
  const item = document.getElementById('item-' + warning.id);
  if (!item) return;
  document.body.addEventListener('htmx:afterSettle', function opened(e) {
    if (!e.detail.target || e.detail.target.id !== 'detail-pane') return;
    document.body.removeEventListener('htmx:afterSettle', opened);
    focusCell();
  });
  item.click();
}

document.addEventListener('click', e => {
  const button = e.target.closest('[data-freight-ask]');
  if (!button) return;
  const pending = freightAskClose();
  if (!pending) return;
  if (button.dataset.freightAsk === 'go') pending.proceed();
  else freightGoTo(pending.warnings[0]);
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && freightAskPending) { e.preventDefault(); freightAskClose(); }
});


/* The next mail, fetched before it is clicked (26 Oct 2026).

   On the public link every request is a round trip of a second or more, and
   opening the next dispatch was one of them, every time. Now a dispatch is
   fetched when the pointer comes to rest on it, and when a pane opens the next
   two in the list are fetched behind it — so "next" opens at once. A fetched
   pane is used only while fresh (30 s) and only until anything is saved;
   a scan still being read is never fetched ahead. */
const paneCache = new Map();               // pane URL -> {at, promise, html}
const PANE_FRESH_MS = 30000;

function paneEntry(url) {
  const hit = paneCache.get(url);
  if (hit && Date.now() - hit.at < PANE_FRESH_MS) return hit;
  if (hit) paneCache.delete(url);
  return null;
}

function prefetchPane(item) {
  if (!item || !item.matches || !item.matches('a.ditem') || item.classList.contains('is-reading')) return;
  // Gone from the page (redrawn since the pointer arrived), or already open.
  if (!document.contains(item) || item.classList.contains('on')) return;
  const url = item.getAttribute('hx-get');
  if (!url || paneEntry(url)) return;
  const entry = {at: Date.now(), html: null};
  entry.promise = fetch(url, {headers: {'HX-Request': 'true'}, credentials: 'same-origin'})
    .then(r => (r.ok && !r.redirected ? r.text() : null))
    .then(html => { entry.html = html; if (!html) paneCache.delete(url); return html; })
    .catch(() => { paneCache.delete(url); return null; });
  paneCache.set(url, entry);
}

function prefetchAfter(dispatchId, count) {
  const wrap = document.getElementById('itemwrap-' + dispatchId);
  let next = wrap && wrap.nextElementSibling;
  for (let n = 0; next && n < count; next = next.nextElementSibling) {
    const item = next.querySelector && next.querySelector('a.ditem');
    if (item) { prefetchPane(item); n++; }
  }
}

document.addEventListener('mouseover', e => {
  const item = e.target.closest && e.target.closest('a.ditem');
  if (item && !item.classList.contains('on')) {
    clearTimeout(item._prefetchTimer);
    item._prefetchTimer = setTimeout(() => prefetchPane(item), 120);
  }
});

document.addEventListener('htmx:afterSettle', e => {
  const target = e.detail && e.detail.target;
  if (!target || target.id !== 'detail-pane') return;
  // The pane as it is now: an outerHTML swap leaves the event on the element
  // it replaced (on the first load, the empty placeholder).
  const pane = document.getElementById('detail-pane');
  if (pane && pane.dataset.dispatchId) {
    setTimeout(() => prefetchAfter(pane.dataset.dispatchId, 2), 250);
  }
});

/* Anything saved may change any pane: nothing fetched before it is used. */
document.addEventListener('htmx:afterRequest', e => {
  const verb = (e.detail && e.detail.requestConfig && e.detail.requestConfig.verb) || '';
  if (verb.toLowerCase() !== 'get') paneCache.clear();
});
document.addEventListener('queue-changed', () => paneCache.clear());

/* A click on a dispatch already fetched: shown from memory, no round trip. */
document.addEventListener('htmx:confirm', e => {
  if (e.defaultPrevented) return;                          // the unsaved-changes guard asked first
  const elt = e.detail.elt;
  if (!elt || !elt.matches || !elt.matches('a.ditem') || !window.htmx || typeof htmx.swap !== 'function') return;
  const entry = paneEntry(elt.getAttribute('hx-get'));
  if (!entry) return;
  e.preventDefault();
  const issue = e.detail.issueRequest;
  entry.promise.then(html => {
    if (!html) { issue(true); return; }
    paneCache.delete(elt.getAttribute('hx-get'));       // used once; the next click asks afresh
    htmx.swap('#detail-pane', html, {swapStyle: 'outerHTML'});
    const pushed = elt.getAttribute('hx-push-url');
    if (pushed) history.pushState({htmx: true}, '', pushed);
    queueCount();
    // htmx.swap fires no settle event for this: the next ones are asked for here.
    const pane = document.getElementById('detail-pane');
    if (pane && pane.dataset.dispatchId) setTimeout(() => prefetchAfter(pane.dataset.dispatchId, 2), 250);
  });
});


/* Entries still being read, watched in one request (9 Dec 2026).

   Each entry used to ask after itself every three seconds: eighteen invoices
   dropped at once made six full renders a second, for six minutes, on the two
   cores the reading itself needs. Now one small question covers every watched
   entry, and an entry is fetched only once it has changed. The fetched entry
   carries no data-poll, and its HX-Trigger tells the pane and the list. */
const READING_POLL_MS = 3000;
let readingBusy = false;

async function readingPoll() {
  if (readingBusy || document.hidden || !window.htmx) return;
  const watched = Array.from(document.querySelectorAll('.ditem-wrap[data-poll]'));
  if (!watched.length) return;
  readingBusy = true;
  try {
    const ids = watched.map(w => w.id.replace('itemwrap-', ''));
    const response = await fetch('/queue/reading?ids=' + ids.join(','), {credentials: 'same-origin'});
    if (!response.ok) return;
    const busy = new Set(((await response.json()).busy || []).map(String));
    for (const wrap of watched) {
      const id = wrap.id.replace('itemwrap-', '');
      if (busy.has(id) || !document.contains(wrap)) continue;
      await htmx.ajax('GET', wrap.dataset.poll, {target: '#' + wrap.id, swap: 'outerHTML'});
    }
  } catch (e) {
    // A missed look is caught by the next one.
  } finally {
    readingBusy = false;
  }
}
setInterval(readingPoll, READING_POLL_MS);
document.addEventListener('visibilitychange', () => { if (!document.hidden) readingPoll(); });


/* The pane redrawn for the same dispatch stays where it was (9 Dec 2026).

   Every save on the pane draws it again, and the new one opened scrolled to
   the top — Save note, half-way down, threw the operator back up. Worse, a
   note typed but not yet saved was lost to any other save on the pane: a
   change in the mail's text saves when the box is left, which is exactly
   when somebody clicks into the note to type it. So across a redraw of the
   same dispatch the scroll, an unsaved note, and the caret are carried over. */
let paneKept = null;

document.addEventListener('htmx:beforeSwap', e => {
  const target = e.detail && e.detail.target;
  if (!target || target.id !== 'detail-pane') return;
  const scroller = target.querySelector(':scope > .dpane');
  const note = target.querySelector('.notebox textarea');
  const active = document.activeElement;
  paneKept = {
    id: target.dataset.dispatchId,
    top: scroller ? scroller.scrollTop : 0,
    note: note && note.value !== note.defaultValue ? {value: note.value, was: note.defaultValue} : null,
    focus: active && active.id && target.contains(active)
      ? {id: active.id, start: active.selectionStart, end: active.selectionEnd} : null,
  };
});

document.addEventListener('htmx:afterSwap', e => {
  const target = e.detail && e.detail.target;
  if (!target || target.id !== 'detail-pane' || !paneKept) return;
  const kept = paneKept;
  paneKept = null;
  const pane = document.getElementById('detail-pane');
  if (!pane || pane.dataset.dispatchId !== kept.id) return;       // another dispatch: from the top
  const note = pane.querySelector('.notebox textarea');
  // Only where the saved note is still the one it was typed over: after Save
  // note or Remove note the server's version is the answer.
  if (kept.note && note && note.defaultValue === kept.note.was) note.value = kept.note.value;
  const scroller = pane.querySelector(':scope > .dpane');
  if (scroller) scroller.scrollTop = kept.top;
  const again = kept.focus && document.getElementById(kept.focus.id);
  if (again && pane.contains(again)) {
    again.focus({preventScroll: true});
    if (typeof again.setSelectionRange === 'function' && kept.focus.start != null) {
      try { again.setSelectionRange(kept.focus.start, kept.focus.end); } catch (err) { /* not a text box */ }
    }
  }
});
