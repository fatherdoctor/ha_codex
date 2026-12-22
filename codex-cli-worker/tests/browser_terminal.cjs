// The Terminal row and its section, at a phone and a PC width. This file starts a web_fixture.py of its own on port
// 9138 with the terminal's stand-in, so the shared fixture of the other browser tests has no Terminal row. Set PYTHON
// when the program is not called python.
const { chromium } = require('playwright');
const { spawn } = require('node:child_process');
const assert = require('node:assert/strict');
const path = require('node:path');

const PORT = 9138;
const PREVIEW = `http://127.0.0.1:${PORT}/preview/`;
const KEYBOARD = 300;

/** Start the fixture and wait until it serves the page. */
async function startFixture() {
  const fixture = spawn(process.env.PYTHON || 'python', [path.join(__dirname, 'web_fixture.py')], {
    stdio: 'ignore', env: {...process.env, CODEX_FIXTURE_TERMINAL: 'on', CODEX_FIXTURE_PORT: String(PORT)},
  });
  let failure = null;
  fixture.on('error', error => { failure = error; });
  fixture.on('exit', code => { failure ||= new Error(`web_fixture.py ended with ${code}`); });
  for (let tries = 0; tries < 120; tries++) {
    if (failure) throw failure;
    if (await fetch(PREVIEW).then(answer => answer.ok, () => false)) return fixture;
    await new Promise(done => setTimeout(done, 250));
  }
  fixture.kill();
  throw new Error('web_fixture.py did not answer in 30 seconds');
}

/** Choose how the stand-in answers from now on. */
async function terminalIs(mode) {
  const answer = await fetch(`${PREVIEW}fixture/terminal`, {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({mode}),
  });
  assert.equal(answer.status, 200, `mode ${mode}`);
}

/** A viewport whose height the test sets, as an on-screen keyboard does (see browser_keyboard.cjs). */
function fakeViewport() {
  if (window !== window.top) return;
  const viewport = new EventTarget();
  Object.assign(viewport, {offsetTop: 0, offsetLeft: 0, scale: 1, width: innerWidth, height: innerHeight});
  Object.defineProperty(window, 'visualViewport', {configurable: true, get: () => viewport});
  window.openKeyboard = covered => {
    viewport.height = innerHeight - covered;
    viewport.dispatchEvent(new Event('resize'));
  };
}

const frameOf = page => page.locator('#terminal-frame iframe');

/** Open the side bar on a phone, and press the Terminal row. */
async function pressRow(page) {
  await page.locator('#terminal-row:not([hidden])').waitFor({state: 'attached'});
  const drawer = await page.evaluate(() => matchMedia('(max-width:700px)').matches &&
    !document.body.classList.contains('sidebar-open'));
  if (drawer) await page.locator('#phone-history').click();
  await page.locator('#terminal-row').click();
  await page.locator('#terminal-section').waitFor();
}

/** Wait until the frame has loaded and has the keyboard. */
async function frameReady(page) {
  await page.frameLocator('#terminal-frame iframe').getByLabel('Terminal input').waitFor();
  await page.waitForFunction(() => document.activeElement?.tagName === 'IFRAME');
}

/** The section fills the page down to its visible end, and nothing scrolls sideways. */
async function assertFits(page, covered = 0) {
  const sizes = await page.evaluate(() => ({
    bottom: document.getElementById('terminal-section').getBoundingClientRect().bottom,
    top: document.getElementById('terminal-section').getBoundingClientRect().top,
    height: innerHeight, sideways: document.documentElement.scrollWidth - innerWidth,
  }));
  assert.equal(Math.round(sizes.top), 0, 'top of the section');
  assert.equal(Math.round(sizes.bottom), sizes.height - covered, 'end of the section');
  assert(sizes.sideways <= 0, 'no sideways scroll');
}

// Each case: its name, the terminal's mode when the page opens, whether this browser opened the terminal before, and
// what happens. `pageRequests` gives the number of requests for terminal/ so far.
const CASES = [
  ['status 404: no row', 'off', false, async page => {
    await page.waitForTimeout(300);
    assert.equal(await page.locator('#terminal-row').isVisible(), false);
    assert.equal(await page.locator('#error').isVisible(), false);
  }],
  ['status 403: no row', 'refused', false, async page => {
    await page.waitForTimeout(300);
    assert.equal(await page.locator('#terminal-row').isVisible(), false);
    assert.equal(await page.locator('#error').isVisible(), false);
  }],
  ['first visit: the text, then the terminal', 'on', false, async (page, pageRequests) => {
    await pressRow(page);
    assert.equal(await page.locator('#terminal-about').isVisible(), true);
    await assertFits(page);
    assert.equal(pageRequests(), 0, 'no request for the terminal before the button');
    await page.getByRole('button', {name: 'Open the terminal', exact: true}).click();
    await frameReady(page);
    assert.equal(await page.locator('#terminal-about').isVisible(), false);
    assert.equal(await page.locator('#terminal-windows').isVisible(), false);
    await page.getByRole('button', {name: 'What can the terminal do?'}).click();
    assert.equal(await page.locator('#terminal-about').isVisible(), true, 'the text is one tap away');
    assert.equal(await frameOf(page).isVisible(), true);
    await assertFits(page);
  }],
  ['second visit: the frame at once, also above a keyboard', 'on', true, async page => {
    await pressRow(page);
    await frameReady(page);
    await assertFits(page);
    await page.evaluate(covered => window.openKeyboard(covered), KEYBOARD);
    await assertFits(page, KEYBOARD);
  }],
  ['another window: the note', 'busy', true, async page => {
    await pressRow(page);
    await frameReady(page);
    assert.equal(await page.locator('#terminal-windows').isVisible(), true);
    await assertFits(page);
  }],
  ['the page answers 503, then works', 'page-fails', true, async page => {
    await pressRow(page);
    await page.locator('#terminal-problem').waitFor();
    assert.match(await page.locator('#terminal-reason').innerText(), /log/);
    assert.equal(await frameOf(page).count(), 0);
    await assertFits(page);
    await terminalIs('on');
    await page.getByRole('button', {name: 'Try again', exact: true}).click();
    await frameReady(page);
    assert.equal(await page.locator('#terminal-problem').isVisible(), false);
  }],
  ['the status answers 403 after the row came, then works', 'on', true, async (page, pageRequests) => {
    await page.locator('#terminal-row:not([hidden])').waitFor({state: 'attached'});
    await terminalIs('refused');
    await pressRow(page);
    await page.locator('#terminal-problem').waitFor();
    assert.match(await page.locator('#terminal-reason').innerText(), /administrator/);
    assert.equal(pageRequests(), 0);
    await terminalIs('on');
    await page.getByRole('button', {name: 'Try again', exact: true}).click();
    await frameReady(page);
  }],
  ['back to a chat and to the terminal again', 'on', true, async (page, pageRequests) => {
    const openList = async () => {
      // On a phone the list is behind the section, so Back comes first there; the row then opens the terminal again.
      if (await page.locator('#sidebar').evaluate(list => list.inert)) await page.evaluate(() => sidebar(true));
    };
    const ways = [
      () => page.getByRole('button', {name: 'Back to the chat', exact: true}).click(),
      async () => { await openList(); await page.locator('#chat-list .row-main').first().click(); },
      async () => { await openList(); await page.locator('#new-chat').click(); },
    ];
    for (const goBack of ways) {
      await pressRow(page);
      await frameReady(page);
      // A key in the frame, so that its page may ask before it is left.
      await page.keyboard.type('x');
      const before = pageRequests();
      await goBack();
      await page.locator('#terminal-section').waitFor({state: 'hidden'});
      assert.equal(await page.locator('#messages').isVisible(), true, 'the chat is back');
      assert.equal(await frameOf(page).count(), 0, 'the frame is gone');
      await pressRow(page);
      await frameReady(page);
      assert(pageRequests() > before, 'the frame loads again');
      await page.locator('#terminal-back').click();
    }
  }],
  ['keys in the frame stay in the frame', 'on', true, async page => {
    await pressRow(page);
    await frameReady(page);
    await page.keyboard.type('hello');
    await page.keyboard.press('Escape');
    await page.keyboard.press('Control+Shift+M');
    assert.equal(await page.frameLocator('#terminal-frame iframe').getByLabel('Terminal input').inputValue(), 'hello');
    assert.equal(await page.locator('#terminal-section').isVisible(), true, 'the section stays');
    assert.equal(await page.locator('#model-popover').evaluate(panel => panel.hidden), true, 'no shortcut of the page');
  }],
];

(async () => {
  const fixture = await startFixture();
  let browser;
  try {
    browser = await chromium.launch({headless: true});
    for (const [width, colorScheme] of [[390, 'dark'], [1280, 'light']]) {
      for (const [name, mode, openedBefore, check] of CASES) {
        await terminalIs(mode);
        const context = await browser.newContext({viewport: {width, height: 844}, colorScheme});
        await context.addInitScript(fakeViewport);
        if (openedBefore) await context.addInitScript(() => localStorage.setItem('codex-terminal-opened', '1'));
        const page = await context.newPage();
        const problems = [];
        page.on('pageerror', error => problems.push(error.message));
        page.on('dialog', dialog => { problems.push(`a window asks: ${dialog.type()}`); dialog.accept().catch(() => {}); });
        let requests = 0;
        page.on('request', request => {
          if (new URL(request.url()).pathname === '/preview/terminal/') requests += 1;
        });
        try {
          const status = page.waitForResponse(answer => answer.url().endsWith('/preview/terminal/status'));
          await page.goto(PREVIEW);
          await status;
          await page.locator('#chat-list .row-main').first().waitFor({state: 'attached'});
          await check(page, () => requests);
          assert.deepEqual(problems, []);
        } catch (error) {
          error.message = `${width} px, ${name}: ${error.message}`;
          throw error;
        }
        await context.close();
      }
    }
    console.log(`PASS: the Terminal row and its section, ${CASES.length} cases, phone and desktop.`);
  } finally {
    await browser?.close();
    fixture.kill();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
