/**
 * The `--web` page in a real browser (F16).
 *
 * `test_web.py` drives the server over HTTP, which proves what it answers but
 * not what a click does. This file serves the page's own files over loopback
 * with the three calls the row makes answered from fixtures, loads that in
 * Chromium, and clicks what a person would: a recent-download row, and its
 * *Copy path* button.
 *
 * Run with:
 *
 *     npm install
 *     npx playwright install chromium
 *     node --test tests/web.browser.test.js
 *
 * Nothing here touches yt-dlp, the network, or the real settings file: the
 * fixture server answers `api/history`, `api/folder`, `api/lookup` and — for
 * the panel that opens mid-download — `api/download` and `api/jobs/<id>`.
 */

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');

const { chromium } = require('playwright');

const PAGE = path.join(__dirname, '..', 'viddl', 'web_ui');
const SAVED_URL = 'https://www.youtube.com/watch?v=abc123';
const SAVED_PATH = 'C:\\Users\\you\\Downloads\\Killing Time [abc123].mp4';
const CHOSEN_FOLDER = 'D:\\Videos\\Kept Here';
//: The folder the page starts on, as `api/folder` answers it.
const DEFAULT_FOLDER = 'C:\\Users\\you\\Downloads';
//: What the computer's own folder chooser answers when the page asks for it.
//: Accented on purpose: the answer is UTF-8 all the way to this string, and a
//: folder that arrives with replacement characters is a different folder.
const BROWSED_FOLDER = 'E:\\Letöltések\\Videók';
//: The answer to a *second* Browse…, after a folder was already chosen: the
//: button keeps opening the dialog instead of becoming a dead end (F13).
const BROWSED_AGAIN = 'E:\\Letöltések\\Videók\\Mentés';

const FILES = {
  '/': 'index.html',
  '/index.html': 'index.html',
  '/app.js': 'app.js',
  '/theme.js': 'theme.js',
  '/app.css': 'app.css',
};

const TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
};

//: The shape `WebApp.recent_downloads` answers with, with one row to click.
const HISTORY = {
  entries: [
    {
      title: 'Killing Time',
      name: 'Killing Time [abc123].mp4',
      path: SAVED_PATH,
      url: SAVED_URL,
      size: 4096,
      sizeText: '4.1 KB',
      when: 1,
      whenText: 'just now',
      missing: false,
    },
  ],
};

//: What a started download reports while it runs, forever: the test only
//: needs the panel open, not a finish.
const RUNNING = {
  id: 'job1',
  state: 'running',
  title: 'Killing Time',
  option: '1080p',
  percent: 8,
  downloaded: 4096,
  total: 100000,
  speed: '1.0 MB/s',
  eta: '00:30',
  status: 'Downloading video',
  phase: 'download',
  path: null,
  name: null,
  folder: null,
  size: null,
  alreadyHad: false,
  attachments: [],
  error: null,
};

//: What `api/lookup` answers for that row's link.
const FOUND = {
  url: SAVED_URL,
  title: 'Killing Time',
  uploader: 'Some Channel',
  duration: 213,
  live: false,
  playlist: null,
  note: '',
  options: [
    {
      key: '137+140',
      label: '1080p',
      sizeText: '149 MB',
      kind: 'video',
      detail: 'mp4',
    },
    {
      key: 'original',
      label: 'Audio only - M4A',
      sizeText: '4.1 MB',
      kind: 'audio',
      detail: '',
    },
  ],
};

function answer(response, status, body, type = 'application/json; charset=utf-8') {
  response.writeHead(status, {
    'Content-Type': type,
    'Content-Length': Buffer.byteLength(body),
    'Cache-Control': 'no-store',
  });
  response.end(body);
}

function readBody(request, then) {
  let raw = '';
  request.on('data', (chunk) => {
    raw += chunk;
  });
  request.on('end', () => {
    then(JSON.parse(raw || '{}'));
  });
}

/**
 * Serve the real page files and a canned API on loopback.
 *
 * `looked` is what the page asked the server to look up, so the test can say
 * the click sent the row's link rather than merely that something rendered.
 */
function serve(options = {}) {
  const looked = [];
  //: One entry per *Browse…* click — ``chosen`` or ``cancelled`` — so the test
  //: can say the dialog was asked for rather than a path typed into the box.
  const browsed = [];
  //: The folder in force when each click arrived. The real dialog opens on the
  //: folder in force, so the second click is a second answer and not a repeat.
  const browseStarts = [];
  //: What the chooser answers, in order. The last entry repeats, so a test can
  //: click twice without naming a folder for every click.
  const browseAnswers = options.browseAnswers || [BROWSED_FOLDER];
  //: A person who closes the dialog instead of picking a folder answers
  //: nothing, and nothing is the answer the page has to leave alone.
  const browseChooses = !options.browseCancelled;
  let folder = DEFAULT_FOLDER;
  const server = http.createServer((request, response) => {
    const address = request.url.split('?')[0];
    if (request.method === 'GET' && FILES[address]) {
      const file = path.join(PAGE, FILES[address]);
      const body = fs.readFileSync(file);
      return answer(response, 200, body, TYPES[path.extname(file)]);
    }
    if (request.method === 'GET' && address === '/api/history') {
      return answer(response, 200, JSON.stringify(HISTORY));
    }
    if (request.method === 'GET' && address === '/api/folder') {
      return answer(response, 200, JSON.stringify({ path: folder }));
    }
    if (request.method === 'POST' && address === '/api/folder') {
      return readBody(request, (body) => {
        folder = body.path;
        answer(response, 200, JSON.stringify({ path: folder, remembered: true }));
      });
    }
    if (request.method === 'POST' && address === '/api/folder/browse') {
      // The real server opens this computer's folder chooser here; the fixture
      // answers as the dialog would once somebody had picked a folder — or
      // closed it, which changes nothing.
      return readBody(request, () => {
        browsed.push(browseChooses ? 'chosen' : 'cancelled');
        browseStarts.push(folder);
        if (!browseChooses) {
          return answer(response, 200, JSON.stringify({ cancelled: true }));
        }
        folder = browseAnswers[Math.min(browsed.length - 1, browseAnswers.length - 1)];
        answer(
          response,
          200,
          JSON.stringify({ path: folder, remembered: true, cancelled: false })
        );
      });
    }
    if (request.method === 'POST' && address === '/api/lookup') {
      return readBody(request, (body) => {
        looked.push(body.url);
        answer(response, 200, JSON.stringify(FOUND));
      });
    }
    if (request.method === 'POST' && address === '/api/download') {
      return readBody(request, () =>
        answer(
          response,
          202,
          JSON.stringify({ id: 'job1', title: 'Killing Time', option: '1080p', live: false })
        )
      );
    }
    if (request.method === 'GET' && address === '/api/jobs/job1') {
      return answer(response, 200, JSON.stringify(RUNNING));
    }
    return answer(response, 404, JSON.stringify({ error: { message: 'Not found.' } }));
  });
  return new Promise((resolve) => {
    server.listen(0, '127.0.0.1', () => {
      resolve({
        url: `http://127.0.0.1:${server.address().port}/`,
        looked,
        browsed,
        browseStarts,
        close: () => new Promise((done) => server.close(done)),
      });
    });
  });
}

/** Open the page and wait for the history list to have arrived. */
async function open(site, options = {}) {
  const browser = await chromium.launch({
    // The same full Chromium build the extension tests use. `--with-deps
    // chromium` installs it; the default headless shell would do for this page,
    // but one browser for both files is one fewer thing to get wrong.
    channel: 'chromium',
    headless: !process.env.VIDDL_BROWSER_HEADED,
  });
  const context = await browser.newContext({ viewport: options.viewport });
  if (options.clipboard) {
    await context.grantPermissions(['clipboard-read', 'clipboard-write'], {
      origin: new URL(site.url).origin,
    });
  }
  const page = await context.newPage();
  await page.goto(site.url);
  await page
    .locator('#history-list .history-open')
    .first()
    .waitFor({ state: 'visible', timeout: 20000 });
  return { browser, page };
}

test('clicking a recent download opens its qualities', async () => {
  const site = await serve();
  const { browser, page } = await open(site);
  try {
    const row = page.locator('#history-list .history-open').first();
    assert.match(await row.textContent(), /Killing Time/);

    await row.click();

    // The qualities screen, with the row's link looked up — not downloaded.
    await page.locator('#video').waitFor({ state: 'visible', timeout: 20000 });
    assert.strictEqual(await page.locator('#title').textContent(), 'Killing Time');
    assert.strictEqual(await page.locator('#link').inputValue(), SAVED_URL);
    assert.strictEqual(
      await page.locator('#options input[name="option"]').count(),
      2,
      'both rows the look-up offered are on screen'
    );
    assert.deepStrictEqual(site.looked, [SAVED_URL]);
    // And the trail says where the click went.
    assert.strictEqual(
      await page.locator('[data-step="quality"]').getAttribute('aria-current'),
      'step'
    );
  } finally {
    await browser.close();
    await site.close();
  }
});

test('a chosen folder is the folder the page starts on after a reload', async () => {
  const site = await serve();
  const { browser, page } = await open(site);
  try {
    // Choose a folder the way a person does: open "Save to", type, submit.
    await page.locator('#where summary').click();
    await page.fill('#folder-input', CHOSEN_FOLDER);
    await page.click('#folder-save');
    await page.waitForFunction(
      (wanted) => document.querySelector('#folder-path').textContent === wanted,
      CHOSEN_FOLDER,
      { timeout: 5000 }
    );

    // A reload is a new page: nothing of the old one is left to ask.
    await page.reload();
    await page
      .locator('#history-list .history-open')
      .first()
      .waitFor({ state: 'visible', timeout: 20000 });
    await page.waitForFunction(
      (wanted) => document.querySelector('#folder-path').textContent === wanted,
      CHOSEN_FOLDER,
      { timeout: 5000 }
    );
    // Both the summary a reader sees and the box it would be edited in.
    assert.strictEqual(await page.locator('#folder-input').inputValue(), CHOSEN_FOLDER);
  } finally {
    await browser.close();
    await site.close();
  }
});

test('Browse… opens the folder chooser and keeps what it answers', async () => {
  const site = await serve();
  const { browser, page } = await open(site);
  try {
    await page.locator('#where summary').click();
    await page.click('#folder-browse');

    // The summary, the box and the panel agree with the folder the chooser
    // answered — and the panel closes, the way it does after *Use it*.
    await page.waitForFunction(
      (wanted) => document.querySelector('#folder-path').textContent === wanted,
      BROWSED_FOLDER,
      { timeout: 5000 }
    );
    assert.strictEqual(await page.locator('#folder-input').inputValue(), BROWSED_FOLDER);
    assert.strictEqual(await page.locator('#where').evaluate((box) => box.open), false);
    assert.match(await page.locator('#status').textContent(), /remembered for next time/);
    // One request, and it asked the server to open the dialog: a typed path
    // never reaches this endpoint.
    assert.deepStrictEqual(site.browsed, ['chosen']);
    assert.strictEqual(await page.locator('#folder-browse').isEnabled(), true);
  } finally {
    await browser.close();
    await site.close();
  }
});

test('Browse… opens again, on the folder the last answer gave', async () => {
  const site = await serve({ browseAnswers: [BROWSED_FOLDER, BROWSED_AGAIN] });
  const { browser, page } = await open(site);
  try {
    // First pick: the accented folder arrives whole, not as a row of
    // replacement characters, so the page saves into the folder that was picked.
    await page.locator('#where summary').click();
    await page.click('#folder-browse');
    await page.waitForFunction(
      (wanted) => document.querySelector('#folder-path').textContent === wanted,
      BROWSED_FOLDER,
      { timeout: 5000 }
    );

    // A folder is chosen now, and the button still opens the dialog — on that
    // folder — and the second answer is kept too (F13).
    await page.locator('#where summary').click();
    await page.click('#folder-browse');
    await page.waitForFunction(
      (wanted) => document.querySelector('#folder-path').textContent === wanted,
      BROWSED_AGAIN,
      { timeout: 5000 }
    );

    assert.deepStrictEqual(site.browsed, ['chosen', 'chosen']);
    assert.deepStrictEqual(site.browseStarts, [DEFAULT_FOLDER, BROWSED_FOLDER]);
    assert.strictEqual(await page.locator('#folder-input').inputValue(), BROWSED_AGAIN);
    assert.strictEqual(await page.locator('#folder-browse').isEnabled(), true);
  } finally {
    await browser.close();
    await site.close();
  }
});

test('closing the folder chooser leaves the folder unchanged', async () => {
  const site = await serve({ browseCancelled: true });
  const { browser, page } = await open(site);
  try {
    // The page has asked where it saves before anything is clicked.
    await page.waitForFunction(
      (wanted) => document.querySelector('#folder-path').textContent === wanted,
      DEFAULT_FOLDER,
      { timeout: 5000 }
    );
    await page.locator('#where summary').click();
    await page.click('#folder-browse');
    await page.waitForFunction(
      () => document.querySelector('#folder-status').textContent.includes('No folder'),
      undefined,
      { timeout: 5000 }
    );

    // Nothing moved: the summary, the box and the open panel are as they were,
    // and the page said so rather than looking like a click that did nothing.
    assert.strictEqual(await page.locator('#folder-path').textContent(), DEFAULT_FOLDER);
    assert.strictEqual(await page.locator('#folder-input').inputValue(), DEFAULT_FOLDER);
    assert.strictEqual(await page.locator('#where').evaluate((box) => box.open), true);
    assert.deepStrictEqual(site.browsed, ['cancelled']);
    assert.strictEqual(await page.locator('#folder-browse').isEnabled(), true);
  } finally {
    await browser.close();
    await site.close();
  }
});

test('Ctrl+S opens the folder chooser from the keyboard', async () => {
  const site = await serve();
  const { browser, page } = await open(site);
  try {
    // The link box has the focus before anything is clicked, and the command
    // still arrives — it is a command, not a letter typed into the box.
    await page.keyboard.press('Control+s');
    await page.waitForFunction(
      (wanted) => document.querySelector('#folder-path').textContent === wanted,
      BROWSED_FOLDER,
      { timeout: 5000 }
    );
    assert.deepStrictEqual(site.browsed, ['chosen']);
    assert.strictEqual(await page.locator('#link').inputValue(), '');
  } finally {
    await browser.close();
    await site.close();
  }
});

test('starting a download brings the progress panel into view', async () => {
  const site = await serve();
  // A window short enough that the panel opens below the quality list, as it
  // does on a phone; the panel must be the thing on screen afterwards.
  const { browser, page } = await open(site, { viewport: { width: 360, height: 480 } });
  try {
    await page.locator('#history-list .history-open').first().click();
    await page.locator('#video').waitFor({ state: 'visible', timeout: 20000 });

    await page.click('#download');
    await page.locator('#progress').waitFor({ state: 'visible' });

    // Scrolling is smooth, so wait for it to arrive rather than guess a delay;
    // Stop has to be on screen too, not only the top of the panel.
    await page.waitForFunction(
      () => {
        const panel = document.querySelector('#progress').getBoundingClientRect();
        const stop = document.querySelector('#stop').getBoundingClientRect();
        return panel.top >= 0 && panel.bottom <= window.innerHeight && stop.bottom <= window.innerHeight;
      },
      undefined,
      { timeout: 5000 }
    );
  } finally {
    await browser.close();
    await site.close();
  }
});

test('copy path puts the saved file on the clipboard', async () => {
  const site = await serve();
  const { browser, page } = await open(site, { clipboard: true });
  try {
    const copy = page.locator('#history-list .history-copy').first();
    assert.strictEqual(await copy.textContent(), 'Copy path');
    await copy.click();

    await page.waitForFunction(
      () =>
        document.querySelector('#history-list .history-copy').textContent === 'Copied',
      undefined,
      { timeout: 5000 }
    );
    assert.strictEqual(await page.evaluate(() => navigator.clipboard.readText()), SAVED_PATH);
    // The button said so where it was clicked, not only in the clipboard.
    assert.match(await page.locator('#status').textContent(), /Copied the path/);
  } finally {
    await browser.close();
    await site.close();
  }
});
