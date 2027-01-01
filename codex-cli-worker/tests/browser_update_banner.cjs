// Update banners against web_fixture.py, phone and desktop: each shows its version, Dismiss hides it for that
// version only, the update banner links to the app's Info page in the top window, and the restart banner waits
// for the sign-in: none on the sign-in pages, then it shows once the sign-in is done. At the foot, the words the
// page shows, in one table: a first install and an update read alike, and the GitHub card's two sentences name
// Full access, where a command runs with no sandbox.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const base = 'http://127.0.0.1:9137/preview/';

async function open(context, status) {
 const page = await context.newPage();
 const errors = []; page.on('pageerror', e => errors.push(e.message));
 await page.route('**/update-status', route => route.fulfill({json: {ok: true, ...status}}));
 await page.goto(base);
 await page.locator('.chat-row').first().waitFor();
 // The banner script asks once at load. Both banners start hidden and #restart-banner-text carries the page's own
 // words from the start, so this wait cannot tell whether the script answered; a row that expects a banner waits
 // for that banner instead (waitFor below), which is the wait that makes its words real.
 await page.waitForFunction(() => document.getElementById('update-banner-open').hasAttribute('href')
   || document.getElementById('update-banner').hidden === document.getElementById('restart-banner').hidden);
 return {page, errors};
}

// A worker that is not signed in, with no saved chat: the sign-in page takes the place of the chat.
const signedOut = {status: 'idle', pending: false, codex_login: {status_ok: false, has_auth_file: false, message: ''}};
const signedIn = {status: 'idle', pending: false, codex_login: {status_ok: true, has_auth_file: true, message: 'Signed in'}};

/** Open the page as a device that was signed in last time, with the sign-in state the test can change. */
async function openSignedOut(context, status) {
 const page = await context.newPage();
 const errors = []; page.on('pageerror', e => errors.push(e.message));
 // The device mark keeps the first wait short, so the banner rule is judged on the sign-in page alone.
 await page.addInitScript(() => { try { localStorage.setItem('codex-signed-in', '1'); } catch (_) {} });
 const world = {auth: signedOut};
 await page.route('**/auth/status', route => route.fulfill({json: {ok: true, auth: world.auth}}));
 // No saved chat: the sign-in page shows instead of the chat.
 await page.route(/\/tasks\?/, route => route.fulfill({json: {ok: true, tasks: [], total: 0, next_offset: null, active_task_id: null, queue: []}}));
 await page.route('**/update-status', route => route.fulfill({json: {ok: true, ...status}}));
 await page.goto(base);
 await page.locator('#signin-page').waitFor({state: 'visible'});
 return {page, errors, world};
}

/** What the restart banner says about the rest of the work, whichever version it names. */
const RESTARTS = 'The chat works now; restart Home Assistant when it suits you to load the integration. '
 + 'New sensors and actions come only after that.';
const NONE = {restart_version: null, update_version: null, info_url: null};

/**
 * One row per case: the worker's answer, the banners the script must put on the screen, then each part of the page
 * and the words that part must hold. A row is red when the words lose a part, when the script stops writing them
 * (its own function is gone with a broken file), and when a banner stays folded while it has words to say.
 */
const WORD_ROWS = [
 {name: 'a first install', status: {restart_version: '0.5.0', update_version: null, info_url: null},
  onScreen: ['#restart-banner'],
  parts: [['#restart-banner-text', ['Version 0.5.0 is installed.', 'The chat works now;', RESTARTS]]]},
 {name: 'an update', status: {restart_version: '0.6.0', update_version: '0.6.1',
   info_url: '/config/app/local_codex_cli_worker/info'},
  onScreen: ['#restart-banner', '#update-banner'],
  parts: [['#restart-banner-text', ['Version 0.6.0 is installed.', 'The chat works now;', RESTARTS]],
          ['#update-banner-text', ['Update available: version 0.6.1']]]},
 {name: 'the GitHub card, both sentences', status: NONE, onScreen: [],
  parts: [['#github-section', ['The add-on keeps the sign-in', 'never sees it',
    'every push goes through the push guard first', 'uses the add-on\'s sign-in only through the add-on',
    'No credential is written into a repository']]],
  // Both sentences carry the condition, and no other line of the card does.
  counted: 'except in Full access'},
];

(async () => {
 const browser = await chromium.launch({headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
 try {
  for (const width of [1280, 390]) {
   const context = await browser.newContext({viewport: {width, height: 900}});
   const both = {restart_version: '0.5.0', update_version: '0.5.1', info_url: '/config/app/local_codex_cli_worker/info'};
   let {page, errors} = await open(context, both);
   await page.locator('#restart-banner').waitFor();
   assert.equal(await page.locator('#restart-banner-text').textContent(),
     `Version 0.5.0 is installed. ${RESTARTS}`);
   assert.equal(await page.locator('#update-banner-text').textContent(), 'Update available: version 0.5.1');
   const link = page.locator('#update-banner-open');
   assert.equal(await link.isVisible(), true, `${width}: the Info page link shows`);
   assert.equal(await link.getAttribute('href'), '/config/app/local_codex_cli_worker/info');
   assert.equal(await link.getAttribute('target'), '_top');
   for (const id of ['#restart-banner', '#update-banner']) {
    const box = await page.locator(id).boundingBox();
    assert.ok(box.x >= 0 && box.x + box.width <= width, `${width}: ${id} stays inside the window`);
   }
   await page.locator('#restart-banner-dismiss').click();
   assert.equal(await page.locator('#restart-banner').isHidden(), true, 'Dismiss hides the restart banner');
   assert.equal(await page.locator('#update-banner').isVisible(), true, 'the other banner stays');
   await page.locator('#update-banner-dismiss').click();
   assert.deepEqual(errors, []);
   await page.close();

   // The same versions stay dismissed on the next visit.
   ({page, errors} = await open(context, both));
   assert.equal(await page.locator('#restart-banner').isHidden(), true, 'the dismissed restart banner stays hidden');
   assert.equal(await page.locator('#update-banner').isHidden(), true, 'the dismissed update banner stays hidden');
   await page.close();

   // A newer version shows each banner again.
   ({page, errors} = await open(context, {restart_version: '0.5.1', update_version: '0.5.2', info_url: null}));
   await page.locator('#restart-banner').waitFor();
   assert.match(await page.locator('#restart-banner-text').textContent(), /^Version 0\.5\.1 is installed/);
   await page.locator('#update-banner').waitFor();
   assert.equal(await page.locator('#update-banner-open').isHidden(), true, 'no Info page link without a path');
   assert.deepEqual(errors, []);
   await page.close();

   // A first install: no restart banner on the sign-in pages; it shows once the sign-in is done.
   let world;
   ({page, errors, world} = await openSignedOut(context, {restart_version: '0.6.0', update_version: null, info_url: null}));
   assert.equal(await page.locator('#signin-page').isVisible(), true, 'the sign-in page shows');
   assert.equal(await page.locator('#restart-banner').isHidden(), true,
     `${width}: no restart banner while the sign-in page shows`);
   // The sign-in is done: the chat comes back and the restart banner shows.
   world.auth = signedIn;
   await page.evaluate(() => loadLogin());
   await page.locator('#signin-page').waitFor({state: 'hidden', timeout: 10000});
   await page.locator('#restart-banner').waitFor();
   assert.equal(await page.locator('#restart-banner-text').textContent(),
     `Version 0.6.0 is installed. ${RESTARTS}`);
   assert.deepEqual(errors, []);
   await page.close();

   // Nothing to say: no banner.
   ({page, errors} = await open(context, NONE));
   assert.equal(await page.locator('#restart-banner').isHidden(), true);
   assert.equal(await page.locator('#update-banner').isHidden(), true);
   assert.deepEqual(errors, []);
   await context.close();
  }

  // The words once, one row of WORD_ROWS at a time.
  const words = await browser.newContext({viewport: {width: 1280, height: 900}});
  for (const row of WORD_ROWS) {
   const {page, errors} = await open(words, row.status);
   // The banner script parsed and ran: its own function is on the page.
   assert.equal(await page.evaluate(() => typeof loadUpdateBanners), 'function',
     `${row.name}: the banner script ran`);
   for (const id of row.onScreen) {
    // The wait for the banner is the sync with the script: it un-hides the banner and writes its words in one
    // turn, so a banner that waits into view already carries them. One that never comes times out, which is the
    // red this row is for.
    await page.locator(id).waitFor({timeout: 10000});
    assert.equal(await page.locator(id).isVisible(), true, `${row.name}: ${id} is on the screen`);
   }
   for (const [where, holds] of row.parts) {
    const text = await page.locator(where).textContent();
    for (const part of holds)
     assert.ok(text.includes(part), `${row.name}: ${where} holds "${part}", and shows: ${text}`);
   }
   if (row.counted) {
    const text = await page.locator(row.parts[0][0]).textContent();
    assert.equal(text.split(row.counted).length - 1, 2, `${row.name}: "${row.counted}" in both sentences`);
   }
   assert.deepEqual(errors, []);
   await page.close();
  }
  await words.close();
  console.log('browser_update_banner PASS');
 } finally {
  await browser.close();
 }
})().catch(error => { console.error(error); process.exit(1); });
