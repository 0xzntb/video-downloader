/**
 * Viddl — the page served from 127.0.0.1.
 *
 * Every address here is relative, so it resolves inside the token's folder and
 * the token never has to be written into this file. The page only ever talks to
 * its own origin: no fonts, no images, no analytics, nothing fetched from
 * anywhere else.
 */
'use strict';

const byId = (id) => document.getElementById(id);

const form = byId('lookup');
const link = byId('link');
const lookUpButton = byId('look-up');
const statusLine = byId('status');
const video = byId('video');
const title = byId('title');
const meta = byId('meta');
const note = byId('note');
const options = byId('options');
const downloadButton = byId('download');
const changeLinkButton = byId('change-link');
const progressBox = byId('progress');
const progressBar = byId('bar');
const downloadTitle = byId('download-title');
const numbers = byId('numbers');
const stopButton = byId('stop');
const doneBox = byId('done');
const saved = byId('saved');
const savedNote = byId('saved-note');
const again = byId('again');
const startOverButton = byId('start-over');
const steps = Array.from(document.querySelectorAll('[data-step]'));
const historyBox = byId('history');
const historyList = byId('history-list');
const whereBox = byId('where');
const folderForm = byId('folder');
const folderPath = byId('folder-path');
const folderInput = byId('folder-input');
const folderSave = byId('folder-save');
const folderBrowse = byId('folder-browse');
const folderStatus = byId('folder-status');
const themeButton = byId('theme');
const themeName = byId('theme-name');

let current = null;
let jobId = null;
let timer = null;

/* ------------------------------------------------------------------ */
/* talking to the server                                              */
/* ------------------------------------------------------------------ */

async function read(response) {
  let answer = {};
  try {
    answer = await response.json();
  } catch (error) {
    answer = {};
  }
  if (!response.ok) {
    const problem = answer.error || {};
    const message = [problem.message, problem.hint].filter(Boolean).join(' ');
    throw new Error(message || 'Viddl could not answer that.');
  }
  return answer;
}

function post(path, body) {
  return fetch(path, {
    method: 'POST',
    credentials: 'omit',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }).then(read);
}

function load(path) {
  return fetch(path, { credentials: 'omit' }).then(read);
}

/* ------------------------------------------------------------------ */
/* small pieces of text                                               */
/* ------------------------------------------------------------------ */

function sizes(bytes) {
  if (typeof bytes !== 'number' || !isFinite(bytes) || bytes < 0) {
    return '';
  }
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let value = bytes;
  let unit = 0;
  while (value >= 1000 && unit < units.length - 1) {
    value /= 1000;
    unit += 1;
  }
  const digits = value >= 100 || unit === 0 ? 0 : 1;
  return value.toFixed(digits) + ' ' + units[unit];
}

function clock(seconds) {
  if (typeof seconds !== 'number' || !isFinite(seconds) || seconds <= 0) {
    return '';
  }
  const total = Math.round(seconds);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const rest = total % 60;
  const pad = (value) => String(value).padStart(2, '0');
  return hours ? hours + ':' + pad(minutes) + ':' + pad(rest) : minutes + ':' + pad(rest);
}

function showStatus(text, isError) {
  statusLine.textContent = text || '';
  statusLine.classList.toggle('error', Boolean(isError));
}

function clearStatus() {
  showStatus('', false);
}

/** Smooth movement, unless the person asked for less of it. */
function calm() {
  const reduced =
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  return reduced ? 'auto' : 'smooth';
}

/* ------------------------------------------------------------------ */
/* where you are, and how to get back                                 */
/* ------------------------------------------------------------------ */

const ORDER = ['link', 'quality', 'saved'];

/**
 * Keep the top bar honest about the flow.
 *
 * The page is one path — a link, a quality, a saved file — and this is the
 * only thing that says which part of it is on screen. A step can be walked
 * back to, except while a download is running: leaving that screen would not
 * stop the download, it would only hide it.
 */
function paintTrail() {
  const running = Boolean(jobId);
  const at = !doneBox.hidden ? 'saved' : !video.hidden ? 'quality' : 'link';
  const here = ORDER.indexOf(at);

  steps.forEach((button) => {
    const index = ORDER.indexOf(button.dataset.step);
    if (index === here) {
      button.setAttribute('aria-current', 'step');
    } else {
      button.removeAttribute('aria-current');
    }
    button.dataset.done = index < here ? 'true' : 'false';
    button.disabled =
      index === here ||
      running ||
      (index === 1 && video.hidden) ||
      (index === 2 && doneBox.hidden);
  });

  startOverButton.hidden = at === 'link';
  startOverButton.disabled = running;
  // Leaving the qualities would only hide the download, not stop it.
  changeLinkButton.disabled = running;
  if (running) {
    startOverButton.title = 'Stop the download first';
  } else {
    startOverButton.removeAttribute('title');
  }
}

/** Empty the page of the last attempt and put the cursor back in the box. */
function startOver() {
  if (jobId) {
    showStatus('Stop the download first, then start over.', true);
    return;
  }
  reset();
  link.value = '';
  link.focus();
  window.scrollTo({ top: 0, behavior: calm() });
}

/* ------------------------------------------------------------------ */
/* where the next file goes                                           */
/* ------------------------------------------------------------------ */

function paintFolder(path) {
  folderPath.textContent = path;
  folderPath.title = path;
  if (document.activeElement !== folderInput) {
    folderInput.value = path;
  }
}

async function loadFolder() {
  try {
    const answer = await load('api/folder');
    if (typeof answer.path === 'string') {
      paintFolder(answer.path);
    }
  } catch (error) {
    // The page still downloads to whatever the app was started with; the
    // summary just keeps saying it does not know.
  }
}

/* ------------------------------------------------------------------ */
/* what was saved before                                              */
/* ------------------------------------------------------------------ */

/**
 * Put text on the clipboard.
 *
 * The page is served from 127.0.0.1, which browsers treat as a secure
 * context, so the clipboard API is there in every browser this page
 * supports. Selecting a temporary textarea is the fallback for one that is
 * not: a path somebody can paste is the whole point of the button.
 */
async function copyText(text) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const helper = document.createElement('textarea');
  helper.value = text;
  helper.setAttribute('readonly', '');
  helper.className = 'offscreen';
  document.body.append(helper);
  helper.select();
  const copied = document.execCommand('copy');
  helper.remove();
  if (!copied) {
    throw new Error('could not copy');
  }
}

/** Copy one row's path, and say where the click happened that it worked. */
async function copyPath(button, text) {
  const label = button.textContent;
  try {
    await copyText(text);
    button.textContent = 'Copied';
    showStatus('Copied the path.', false);
  } catch (error) {
    button.textContent = 'Not copied';
    showStatus('The path could not be copied. Select it in the row instead.', true);
  }
  button.disabled = true;
  window.setTimeout(() => {
    button.textContent = label;
    button.disabled = false;
  }, 1500);
}

/**
 * One row of the recent list: open its link, or copy where the file is.
 *
 * Picking a row does what the terminal's Recent screen does with Enter: the
 * link goes back in the box and its qualities are asked for. Nothing here
 * downloads by itself — a link arriving from anywhere gets looked at first.
 * Copying is a button of its own, beside the row rather than inside it: a
 * nested button is not something HTML has, and copying a path should not
 * start a look-up.
 */
function historyRow(item) {
  const row = document.createElement('li');
  row.className = 'history-item';

  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'history-open';

  const name = document.createElement('span');
  name.className = 'history-name';
  name.textContent = item.title || item.name || 'Untitled';

  const bits = [];
  if (item.sizeText && item.sizeText !== '?') {
    bits.push(item.sizeText);
  }
  if (item.whenText) {
    bits.push(item.whenText);
  }
  if (item.missing) {
    bits.push('file is gone');
  }

  button.append(name);

  if (bits.length) {
    const metaLine = document.createElement('span');
    metaLine.className = 'history-meta';
    metaLine.textContent = bits.join(' · ');
    button.append(metaLine);
  }

  if (item.path) {
    const where = document.createElement('span');
    where.className = 'history-path';
    where.textContent = item.path;
    button.append(where);
  }

  if (item.missing) {
    row.classList.add('missing');
  }

  if (item.url) {
    button.addEventListener('click', () => {
      link.value = item.url;
      form.requestSubmit();
    });
  } else {
    button.disabled = true;
    button.title = 'This row has no link to look up.';
  }

  row.append(button);

  if (item.path) {
    const copy = document.createElement('button');
    copy.type = 'button';
    copy.className = 'history-copy';
    copy.textContent = 'Copy path';
    copy.title = item.path;
    copy.setAttribute(
      'aria-label',
      'Copy the path to ' + (item.name || item.title || 'this download')
    );
    copy.addEventListener('click', () => copyPath(copy, item.path));
    row.append(copy);
  }

  return row;
}

function showHistory(items) {
  const rows = items.slice(0, 8).map(historyRow);
  historyList.replaceChildren(...rows);
  historyBox.hidden = rows.length === 0;
}

async function loadHistory() {
  try {
    const answer = await load('api/history');
    showHistory(Array.isArray(answer.entries) ? answer.entries : []);
  } catch (error) {
    // A list that cannot be read is not a reason to stop downloading.
    showHistory([]);
  }
}

/* ------------------------------------------------------------------ */
/* light or dark                                                      */
/* ------------------------------------------------------------------ */

const THEMES = ['system', 'light', 'dark'];
const THEME_KEY = 'viddl-theme';
let theme = 'system';

function savedTheme() {
  try {
    const value = window.localStorage.getItem(THEME_KEY);
    return THEMES.includes(value) ? value : 'system';
  } catch (error) {
    return 'system';
  }
}

function paintTheme() {
  if (theme === 'system') {
    document.documentElement.removeAttribute('data-theme');
  } else {
    document.documentElement.setAttribute('data-theme', theme);
  }
  const label = theme === 'system' ? 'System' : theme === 'light' ? 'Light' : 'Dark';
  themeName.textContent = label;
  themeButton.title = 'Colour scheme: ' + (theme === 'system' ? 'following the system' : label.toLowerCase());
  themeButton.setAttribute('aria-label', themeButton.title + '. Change it.');
}

/* ------------------------------------------------------------------ */
/* the three screens                                                  */
/* ------------------------------------------------------------------ */

function reset() {
  stopPolling();
  jobId = null;
  current = null;
  options.replaceChildren();
  title.textContent = '';
  meta.textContent = '';
  note.textContent = '';
  note.hidden = true;
  video.hidden = true;
  progressBox.hidden = true;
  doneBox.hidden = true;
  progressBar.value = 0;
  numbers.textContent = '';
  downloadButton.disabled = false;
  stopButton.disabled = false;
  clearStatus();
  paintTrail();
}

function showVideo(found) {
  current = found;
  title.textContent = found.title || 'Untitled video';

  const bits = [];
  if (found.uploader) {
    bits.push(found.uploader);
  }
  const length = clock(found.duration);
  if (length) {
    bits.push(length);
  }
  if (found.live) {
    bits.push('live now');
  }
  if (found.playlist) {
    bits.push('one video of a playlist of ' + found.playlist);
  }
  meta.textContent = bits.join(' · ');

  note.textContent = found.note || '';
  note.hidden = !found.note;

  const legend = document.createElement('legend');
  legend.textContent = 'Which quality?';
  options.replaceChildren(legend);

  found.options.forEach((option, index) => {
    const row = document.createElement('label');
    row.className = 'option';

    const radio = document.createElement('input');
    radio.type = 'radio';
    radio.name = 'option';
    radio.value = option.key;
    radio.checked = index === 0;

    const name = document.createElement('span');
    name.className = 'label';
    name.textContent = option.label;

    row.append(radio, name);

    const detail = [option.sizeText, option.detail].filter(Boolean).join(' · ');
    if (detail) {
      const extra = document.createElement('span');
      extra.className = 'detail';
      extra.textContent = detail;
      row.append(extra);
    }

    options.append(row);
  });

  const none = found.options.length === 0;
  if (none) {
    const empty = document.createElement('p');
    empty.className = 'meta';
    empty.textContent =
      'This link offers nothing Viddl can download. It may be a live stream, a page rather than a video, or a site that needs a sign-in.';
    options.append(empty);
  }

  video.hidden = false;
  downloadButton.disabled = none;
  paintTrail();
  // "Looking up…" has been answered: the result is right here.
  clearStatus();
  // The heading, rather than the Download button: the first thing worth
  // hearing after a look-up is what was found, not what to press next.
  title.focus();
}

function paint(state) {
  if (typeof state.percent === 'number') {
    progressBar.value = Math.max(0, Math.min(100, state.percent));
  } else {
    progressBar.removeAttribute('value');
  }

  const bits = [];
  if (state.status && state.phase !== 'download') {
    bits.push(state.status);
  }
  if (typeof state.percent === 'number') {
    bits.push(Math.round(state.percent) + '%');
  }
  if (state.downloaded) {
    bits.push(
      state.total
        ? sizes(state.downloaded) + ' of ' + sizes(state.total)
        : sizes(state.downloaded)
    );
  }
  if (state.speed) {
    bits.push(state.speed);
  }
  if (state.eta) {
    bits.push(state.eta + ' left');
  }
  numbers.textContent = bits.length ? bits.join(' · ') : state.status || 'Working…';
}

function finish(state) {
  stopPolling();
  jobId = null;
  // A finished download is a new row in the list, whether it worked or not:
  // the page reads it again rather than trying to guess what changed.
  loadHistory();

  const kept = state.path;
  if (state.state === 'done' || (state.state === 'stopped' && kept)) {
    progressBox.hidden = true;
    doneBox.hidden = false;
    saved.textContent = (state.alreadyHad ? 'Already had it: ' : 'Saved to ') + kept;
    const bits = [];
    if (state.size) {
      bits.push(sizes(state.size));
    }
    if (state.state === 'stopped') {
      bits.push('stopped early; what had been recorded was kept');
    }
    if (state.attachments.length) {
      bits.push('also saved: ' + state.attachments.join(', '));
    }
    savedNote.textContent = bits.join(' · ');
    savedNote.hidden = bits.length === 0;
    // The qualities stay live: going back to the Quality step to take the
    // same video in another size is a reasonable next move, not a dead end.
    downloadButton.disabled = false;
    paintTrail();
    again.focus();
    return;
  }

  progressBox.hidden = true;
  downloadButton.disabled = false;
  paintTrail();

  if (state.state === 'stopped') {
    showStatus(
      'Stopped. Nothing was saved yet; starting it again carries on from the part that arrived.',
      false
    );
    return;
  }

  const problem = state.error || {};
  showStatus(
    [problem.message, problem.hint].filter(Boolean).join(' ') || 'The download failed.',
    true
  );
}

/* ------------------------------------------------------------------ */
/* following a download                                               */
/* ------------------------------------------------------------------ */

function stopPolling() {
  if (timer !== null) {
    window.clearTimeout(timer);
    timer = null;
  }
}

function poll() {
  stopPolling();
  const id = jobId;
  if (!id) {
    return;
  }
  timer = window.setTimeout(async () => {
    timer = null;
    try {
      const state = await load('api/jobs/' + encodeURIComponent(id));
      if (jobId !== id) {
        return;
      }
      paint(state);
      if (state.state === 'running' || state.state === 'stopping') {
        poll();
        return;
      }
      finish(state);
    } catch (error) {
      showStatus(error.message, true);
      stopPolling();
    }
  }, 400);
}

/* ------------------------------------------------------------------ */
/* the buttons                                                        */
/* ------------------------------------------------------------------ */

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  const text = link.value.trim();
  if (!text) {
    showStatus('Paste a link, or type a name to search for.', true);
    return;
  }
  reset();
  showStatus('Looking up…', false);
  lookUpButton.disabled = true;
  try {
    const found = await post('api/lookup', { url: text });
    showVideo(found);
    if (found.options.length === 0) {
      showStatus('That link has nothing to download.', true);
    }
  } catch (error) {
    showStatus(error.message, true);
  } finally {
    lookUpButton.disabled = false;
  }
});

downloadButton.addEventListener('click', async () => {
  const picked = options.querySelector('input[name="option"]:checked');
  if (!picked || !current) {
    return;
  }
  downloadButton.disabled = true;
  doneBox.hidden = true;
  showStatus('Starting…', false);
  try {
    const started = await post('api/download', { url: current.url, option: picked.value });
    jobId = started.id;
    downloadTitle.textContent =
      started.title + ' — ' + started.option + (started.live ? ' (live)' : '');
    progressBox.hidden = false;
    progressBar.value = 0;
    numbers.textContent = 'Starting…';
    // The panel opens below the quality list, which on a phone is past the
    // fold. Bring the whole stage into view — Stop included — and leave a
    // window that already shows it exactly where it is.
    const panel = progressBox.getBoundingClientRect();
    if (panel.top < 0 || panel.bottom > window.innerHeight) {
      progressBox.scrollIntoView({ block: 'start', behavior: calm() });
    }
    stopButton.disabled = false;
    clearStatus();
    paintTrail();
    poll();
  } catch (error) {
    downloadButton.disabled = false;
    showStatus(error.message, true);
  }
});

stopButton.addEventListener('click', async () => {
  if (!jobId) {
    return;
  }
  stopButton.disabled = true;
  showStatus('Stopping…', false);
  try {
    await post('api/jobs/' + encodeURIComponent(jobId) + '/stop', {});
  } catch (error) {
    showStatus(error.message, true);
  }
});

again.addEventListener('click', startOver);
changeLinkButton.addEventListener('click', startOver);
startOverButton.addEventListener('click', startOver);

folderForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  const text = folderInput.value.trim();
  if (!text) {
    folderStatus.textContent = 'Type the full path of a folder.';
    folderStatus.classList.add('error');
    folderInput.focus();
    return;
  }
  folderSave.disabled = true;
  folderStatus.textContent = 'Checking…';
  folderStatus.classList.remove('error');
  try {
    const answer = await post('api/folder', { path: text });
    paintFolder(answer.path);
    whereBox.open = false;
    showStatus(
      answer.remembered === false
        ? 'Downloads will be saved to ' + answer.path + ' for now; Viddl could not remember it.'
        : 'Downloads will be saved to ' + answer.path + ', and remembered for next time.',
      false
    );
  } catch (error) {
    folderStatus.textContent = error.message;
    folderStatus.classList.add('error');
  } finally {
    folderSave.disabled = false;
  }
});

/**
 * Ask the computer serving this page for its own folder chooser.
 *
 * The browser cannot browse this machine, so the dialog is opened by the
 * server — the same window the terminal app's *Change folder* button opens.
 * The request stays open until the dialog closes, which is why the button says
 * it is waiting rather than looking stuck.
 */
async function browseForFolder() {
  folderBrowse.disabled = true;
  folderStatus.textContent = 'Waiting for the folder chooser…';
  folderStatus.classList.remove('error');
  try {
    const answer = await post('api/folder/browse', {});
    if (answer.cancelled) {
      folderStatus.textContent = 'No folder was chosen.';
      return;
    }
    paintFolder(answer.path);
    whereBox.open = false;
    showStatus(
      answer.remembered === false
        ? 'Downloads will be saved to ' + answer.path + ' for now; Viddl could not remember it.'
        : 'Downloads will be saved to ' + answer.path + ', and remembered for next time.',
      false
    );
  } catch (error) {
    folderStatus.textContent = error.message;
    folderStatus.classList.add('error');
  } finally {
    folderBrowse.disabled = false;
  }
}

folderBrowse.addEventListener('click', browseForFolder);

whereBox.addEventListener('toggle', () => {
  if (whereBox.open) {
    folderStatus.textContent = '';
    folderStatus.classList.remove('error');
  }
});

themeButton.addEventListener('click', () => {
  // System comes first: it is the page's own default, and the only setting
  // that keeps following the computer rather than pinning an answer.
  theme = THEMES[(THEMES.indexOf(theme) + 1) % THEMES.length];
  paintTheme();
  try {
    window.localStorage.setItem(THEME_KEY, theme);
  } catch (error) {
    // No storage: the choice lasts this visit, which is still an improvement.
  }
});

/* The step trail: back to the box, or back to what is already on the page. */
steps.forEach((button) => {
  button.addEventListener('click', () => {
    const name = button.dataset.step;
    if (name === 'link') {
      startOver();
      return;
    }
    if (name === 'quality' && !video.hidden) {
      video.scrollIntoView({ block: 'start', behavior: calm() });
      downloadButton.focus({ preventScroll: true });
      return;
    }
    if (name === 'saved' && !doneBox.hidden) {
      doneBox.scrollIntoView({ block: 'start', behavior: calm() });
      again.focus({ preventScroll: true });
    }
  });
});

/* Keyboard: "/" goes to the box from anywhere, Esc backs out one step. */
document.addEventListener('keydown', (event) => {
  if (event.defaultPrevented || event.altKey) {
    return;
  }
  // Ctrl+S (Cmd+S on a Mac) is the app's own key for the folder the next
  // download goes to (F13), so the page answers it the same way rather than
  // leaving it to the browser's Save page. It works while a box has the focus:
  // it is a command, not a character.
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
    event.preventDefault();
    whereBox.open = true;
    browseForFolder();
    return;
  }
  if (event.ctrlKey || event.metaKey) {
    return;
  }
  const target = event.target;
  const typing =
    Boolean(target) &&
    (target.tagName === 'INPUT' ||
      target.tagName === 'TEXTAREA' ||
      target.isContentEditable === true);

  if (event.key === '/' && !typing) {
    event.preventDefault();
    link.focus();
    link.select();
    return;
  }

  if (event.key !== 'Escape') {
    return;
  }
  if (typing && link.value) {
    link.value = '';
    return;
  }
  if (!jobId) {
    event.preventDefault();
    startOver();
  }
});

theme = savedTheme();
paintTheme();
loadFolder();
loadHistory();
