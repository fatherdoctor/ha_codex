// The signing-in state of the ChatGPT and GitHub panels in Settings: only the sign-in link, the code with its timer
// and (ChatGPT) the folded QR code show, then one quiet Cancel. No Sign out, no Codex requirement paragraph and no
// account-access line while signing in; the signed-out and signed-in states keep them. Runs at phone width and
// on a desktop. Then the sign-in page and the line above the message box, one row for each state of the worker
// (PAGE_CASES). browser_settings_phone.cjs runs this file; it also runs alone. Run with tests/web_fixture.py
// serving the page. Every code, name and address is synthetic.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');

const PAGE = 'http://127.0.0.1:9137/preview/';
const VIEWPORTS = [{width: 360, height: 640}, {width: 1280, height: 800}];
const QR = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10" fill="#fff"/></svg>';
// The worker names an account-access line only when a sign-in is needed (account_access.py).
const ACCESS = 'Sign in with a ChatGPT account that has Codex access.';
const waiting = {
  status: 'waiting_for_user', pending: true, process_running: true, login_id: 'L1', user_code: 'WXYZ-ABCD',
  verification_url: 'https://auth.openai.com/codex/device', qr_path: 'auth/qr.svg?login=L1', expires_in: 900,
  expires_at: '2026-11-16T13:15:00Z', codex_login: {status_ok: false, has_auth_file: false, message: ''},
};
const signedOut = {status: 'idle', pending: false, codex_login: {status_ok: false, has_auth_file: false, message: ''}};
const signedIn = {status: 'idle', pending: false, codex_login: {status_ok: true, has_auth_file: true,
  message: 'Signed in using ChatGPT.', server_check: 'ok', server_checked_at: '2026-11-16T13:15:00Z'}};
// The worker status read behind the plan and weekly quota rows; the email must never reach the page.
const STATUS_EXTRA = {codex_usage: {status: 'ok', weekly_percent: 64, five_hour_percent: 90},
  account_access: {state: 'unconfirmed', plan_type: 'plus', message: ACCESS, email: 'SYNTHETIC_PRIVATE_ACCOUNT'}};
const githubBase = {
  state: 'disconnected', kind: null, account: null, client_id_source: 'built_in', repositories: [],
  expected_repositories: [], missing: [], extra: [], permissions: null, permission_problem: null, expires_at: null,
  connected_at: null, last_check: null, last_test: null, revoke_url: 'https://github.com/settings/apps/authorizations',
  flow: {status: 'idle'},
};
const githubWaiting = {...githubBase, state: 'connecting', flow: {status: 'waiting_for_user', user_code: 'TEST-CODE',
  verification_uri: 'https://github.com/login/device', expires_at: '2026-11-16T13:15:00Z', expires_in: 900, error: ''}};
const githubConnected = {...githubBase, state: 'connected', kind: 'app', account: {login: 'example-owner'},
  connected_at: '2026-11-15T13:15:00Z', expires_at: '2026-12-15T13:15:00Z', permissions: {contents: 'write'}};

/** Open Settings with the given ChatGPT and GitHub states and the accounts part unfolded. */
async function openSettings(browser, viewport, auth, github) {
  const page = await browser.newPage({viewport});
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/auth/status', route => route.fulfill({json: {ok: true, auth}}));
  await page.route('**/auth/qr.svg*', route => route.fulfill({contentType: 'image/svg+xml', body: QR}));
  await page.route('**/github', route => route.fulfill({json: {ok: true, github}}));
  await page.route('**/status', async route => {
    // Only the worker's own status: sign-in and the terminal have a status address too.
    if (/\/(auth|terminal)\/status$/.test(new URL(route.request().url()).pathname)) return route.fallback();
    const response = await route.fetch();
    return route.fulfill({response, json: {...await response.json(), ...STATUS_EXTRA}});
  });
  await page.goto(PAGE);
  await page.locator('#login-status').waitFor({state: 'attached'});
  const conversations = page.getByRole('button', {name: 'Open conversations', exact: true});
  if (await conversations.isVisible()) await conversations.click();
  await page.getByRole('button', {name: 'Open settings', exact: true}).click();
  for (const id of ['accounts-section', 'chatgpt-section', 'github-section'])
    await page.locator(`#${id} .settings-toggle`).first().click();
  return {page, errors};
}

/** The link's text color must differ from its background, or the label is invisible (the older #login-card rule did this). */
async function assertLinkLabelShows(page, selector, label) {
  const colors = await page.locator(selector).evaluate(a => {
    const style = getComputedStyle(a);
    return {text: style.color, background: style.backgroundColor};
  });
  assert.notEqual(colors.text, colors.background, `${label}: the sign-in link label has the color of its button`);
}

/** The ChatGPT panel while signing in: link, code with timer, folded QR, one quiet Cancel. */
async function checkChatgptSigningIn(page, phone, label) {
  await page.locator('#login-card .signin-code').waitFor();
  const visible = await page.locator('#chatgpt-section').evaluate(root => [...root.querySelectorAll(
    '#login-status, #codex-access, #login-requirement, #login-card a, #login-card .signin-code, ' +
    '#login-card .signin-expiry, #login-card .signin-qr-fold > summary, #login, #login-cancel, #logout')]
    .filter(element => element.getClientRects().length > 0).map(element => element.id || element.className ||
      element.tagName.toLowerCase()));
  assert.deepEqual(visible,
    ['signin-link', 'signin-code', 'muted signin-expiry', 'summary', 'login-cancel'],
    `${label}: ChatGPT panel shows the link, the code, the QR fold and Cancel, in that order`);
  assert.ok(await page.locator('#login-card .signin-expiry').isVisible(), `${label}: the code timer shows`);
  const text = await page.locator('#chatgpt-section').innerText();
  for (const gone of ['Sign out', 'Check OpenAI', 'availability', ACCESS])
    assert.ok(!text.includes(gone), `${label}: "${gone}" shows while signing in`);
  assert.equal(await page.locator('#login-card .signin-qr-fold').evaluate(d => d.open), !phone,
    `${label}: QR code ${phone ? 'folded' : 'open'} on start`);
  const link = page.locator('#login-card a.signin-link');
  const background = await link.evaluate(a => getComputedStyle(a).backgroundColor);
  assert.notEqual(background, 'rgba(0, 0, 0, 0)', `${label}: the sign-in link is a filled button`);
  await assertLinkLabelShows(page, '#login-card a.signin-link', `${label} Settings ChatGPT`);
  if (phone) {
    const height = await link.evaluate(a => a.getBoundingClientRect().height);
    assert.ok(height >= 44, `${label}: the sign-in link is ${height} px tall, under 44`);
  }
  assert.equal(await page.locator('#login-cancel').evaluate(b => b.classList.contains('subtle')), true,
    `${label}: Cancel is the quiet kind of button`);
  const order = await page.evaluate(() => ['#login-card', '#login-cancel']
    .map(selector => document.querySelector(selector).getBoundingClientRect().top));
  assert.ok(order[0] < order[1], `${label}: Cancel sits below the card`);
}

/** The GitHub panel while signing in: code, the button to GitHub, the timer, one quiet Cancel; nothing else. */
async function checkGithubSigningIn(page, label) {
  await page.locator('#github-flow .signin-code').waitFor();
  const names = await page.locator('#github-section').evaluate(root => [...root.querySelectorAll(
    '#github-status, #github-details, #github-repositories, #github-flow a, #github-flow .signin-code, ' +
    '#github-token, #github-local, #github-connect, #github-cancel, ' +
    '#github-accept, #github-disconnect, p.muted')]
    .filter(element => element.getClientRects().length > 0)
    .map(element => element.id || element.className || element.tagName.toLowerCase()));
  assert.deepEqual(names, ['signin-code signin-live', 'signin-link signin-live', 'muted signin-expiry', 'github-cancel'],
    `${label}: GitHub panel shows the code, the button that copies it and opens GitHub, and Cancel, in that order`);
  assert.ok(await page.locator('#github-flow .signin-expiry').isVisible(), `${label}: the code timer shows`);
  const text = await page.locator('#github-section').innerText();
  for (const gone of ['Sign out', 'Use a token instead', 'Lets the assistant'])
    assert.ok(!text.includes(gone), `${label}: "${gone}" shows while signing in`);
  await assertLinkLabelShows(page, '#github-flow a.signin-link', `${label} Settings GitHub`);
  assert.equal(await page.locator('#github-cancel').evaluate(b => b.classList.contains('subtle')), true,
    `${label}: Cancel is the quiet kind of button`);
}

/** Signed in, the ChatGPT part lists its details like GitHub's, and never the account's email. */
async function checkChatgptDetails(page) {
  const details = page.locator('#chatgpt-details');
  await details.locator('dd', {hasText: '64% left'}).waitFor();
  const rows = await details.evaluate(dl => [...dl.querySelectorAll('dt')].map(dt => dt.textContent));
  assert.deepEqual(rows, ['Sign-in', 'Plan', 'Last check', 'Weekly quota'], 'signed in: the ChatGPT detail rows');
  const text = await details.innerText();
  for (const shown of ['ChatGPT account', 'Plus', 'OpenAI accepted the sign-in'])
    assert.ok(text.includes(shown), `signed in: the details show "${shown}"`);
  assert.doesNotMatch(await page.locator('body').innerText(), /SYNTHETIC_PRIVATE_ACCOUNT/, 'the email shows');
}

/** The other states keep what the signing-in state hides. */
async function checkOtherStates(browser) {
  let {page, errors} = await openSettings(browser, VIEWPORTS[1], signedOut, githubBase);
  let text = await page.locator('#chatgpt-section').innerText();
  assert.ok(text.includes('A ChatGPT account with Codex access is required.'), 'signed out: the requirement shows');
  assert.ok(!/Free and Go|availability/.test(text), 'signed out: no account-type availability text');
  assert.ok(await page.locator('#login').isVisible(), 'signed out: Sign in shows');
  assert.ok(!(await page.locator('#logout').isVisible()), 'signed out: Sign out is hidden');
  assert.ok(!(await page.locator('#chatgpt-details').isVisible()), 'signed out: no ChatGPT details');
  assert.ok(await page.locator('#github-token summary').isVisible(), 'GitHub disconnected: the token option shows');
  assert.deepEqual(errors, []);
  await page.close();

  ({page, errors} = await openSettings(browser, VIEWPORTS[1], signedIn, githubConnected));
  assert.ok(await page.locator('#logout').isVisible(), 'signed in: Sign out shows');
  assert.ok(!(await page.locator('#login').isVisible()), 'signed in: Sign in is hidden');
  await checkChatgptDetails(page);
  assert.ok(await page.locator('#github-disconnect').isVisible(), 'GitHub connected: Sign out shows');
  assert.ok(await page.locator('#github-details').isVisible(), 'GitHub connected: the details show');
  assert.equal(await page.locator('#chatgpt-section.signing-in, #github-section.signing-in').count(), 0,
    'no panel is in the signing-in state');
  text = await page.locator('#chatgpt-section').innerText();
  assert.ok(text.includes('Signed in'), 'signed in: the status line shows');
  assert.deepEqual(errors, []);
  await page.close();

  // Sign in while connected: the new sign-in shows alone, without Sign out or the old details.
  ({page, errors} = await openSettings(browser, VIEWPORTS[0],  signedIn,
    {...githubConnected, flow: githubWaiting.flow}));
  await page.locator('#github-flow .signin-code').waitFor();
  assert.ok(!(await page.locator('#github-disconnect').isVisible()), 'sign in again: Sign out is hidden');
  assert.ok(!(await page.locator('#github-details').isVisible()), 'connect again: the details are hidden');
  for (const id of ['github-repositories', 'github-local'])
    assert.ok(!(await page.locator(`#${id}`).isVisible()), `connect again: #${id} is hidden`);
  assert.ok(await page.locator('#github-cancel').isVisible(), 'connect again: Cancel shows');
  assert.deepEqual(errors, []);
  await page.close();
}

const REASON = 'Codex stopped the sign-in: synthetic refusal.';
const failed = {...signedOut, status: 'failed', error: REASON};
const savedChat = {task_id: 'synthetic-chat', title: 'Synthetic chat', status: 'completed', summary: '',
  created_at: '2026-11-16T12:00:00Z', updated_at: '2026-11-16T12:00:00Z'};

/** In the page, from its first frame: window.chatSeenAt is the time when the greeting or the message box first showed. */
function watchChat() {
  const shows = element => Boolean(element?.getClientRects().length) && getComputedStyle(element).visibility === 'visible';
  const look = () => {
    if (['greeting', 'composer'].some(id => shows(document.getElementById(id)))) window.chatSeenAt = performance.now();
    else requestAnimationFrame(look);
  };
  look();
}

/**
 * The chat page with this worker state; world.auth can change later, and auth/start makes a code wait, or fails with
 * startFails. The sign-in status comes after statusMs milliseconds; with Infinity it never comes.
 */
async function openChat(browser, {
  auth, chats = [], clipboard = true, statusMs = 0, startFails = false, fixtureOnly = false,
}, viewport) {
  const context = await browser.newContext({viewport});
  if (clipboard) await context.grantPermissions(['clipboard-read', 'clipboard-write'], {origin: new URL(PAGE).origin});
  const page = await context.newPage();
  const world = {auth, statusMs, statusReads: 0, savedChatReads: 0, posts: [], errors: [], outside: []};
  page.on('pageerror', error => world.errors.push(error.message));
  await page.addInitScript(watchChat);
  if (!clipboard) await page.addInitScript(() => Object.defineProperty(navigator, 'clipboard', {value: undefined}));
  await context.route('https://auth.openai.com/**', route => route.fulfill({contentType: 'text/html', body: 'Synthetic page'}));
  await page.route('**/auth/status', async route => {
    world.statusReads += 1;
    if (world.statusMs === Infinity) return;
    if (world.statusMs) await new Promise(resolve => setTimeout(resolve, world.statusMs));
    await route.fulfill({json: {ok: true, auth: world.auth}});
  });
  await page.route(/\/auth\/(start|cancel)$/, route => {
    world.posts.push(new URL(route.request().url()).pathname.split('/').at(-1));
    if (startFails) return route.fulfill({status: 500, json: {ok: false, error: 'synthetic failure'}});
    world.auth = world.posts.at(-1) === 'start' ? waiting : signedOut;
    return route.fulfill({json: {ok: true, auth: world.auth}});
  });
  await page.route('**/auth/qr.svg*', route => route.fulfill({contentType: 'image/svg+xml', body: QR}));
  await page.route(/\/tasks\?/, route => {
    // The side bar reads its list by 20; the sign-in page asks for one chat only.
    if (new URL(route.request().url()).searchParams.get('limit') === '1') world.savedChatReads += 1;
    return route.fulfill({json: {ok: true, tasks: chats, total: chats.length,
      next_offset: null, active_task_id: null, queue: []}});
  });
  if (fixtureOnly) {
    const origin = new URL(PAGE).origin;
    await page.route(url => /^https?:$/.test(url.protocol) && url.origin !== origin, route => {
      world.outside.push(new URL(route.request().url()).origin);
      return route.abort();
    });
  }
  await page.goto(PAGE);
  if (!statusMs)
    await page.locator('#codex-status-summary').filter({hasNotText: 'Loading'}).waitFor({state: 'attached'});
  return {page, world, context};
}

/** Exactly one of the two shows: the sign-in page, or the chat with its message box. */
async function assertPageShows(page, shown, label) {
  await page.locator('#signin-page').waitFor({state: shown ? 'visible' : 'hidden'});
  for (const id of ['#messages', '#composer'])
    assert.equal(await page.locator(id).isVisible(), !shown, `${label}: ${id}`);
}

/** The page at step 2 shows the code the worker holds. */
async function assertCode(page) {
  await page.locator('#signin-page[data-step="2"] .signin-code').filter({hasText: waiting.user_code}).waitFor();
}

const pressed = (page, name) => page.locator('#signin-page').getByRole('button', {name, exact: true}).click();
const largeLink = page => page.locator('#signin-page a.signin-go');

/** Press the large link and return the address of the tab that it opens. */
async function pressLargeLink(page, context) {
  const [tab] = await Promise.all([context.waitForEvent('page'), largeLink(page).click()]);
  await tab.waitForLoadState();
  const url = tab.url();
  await tab.close();
  return url;
}

/** When the greeting or the message box first showed, in milliseconds after the page was opened. */
async function chatSeenAt(page) {
  await page.waitForFunction(() => window.chatSeenAt !== undefined);
  return page.evaluate(() => window.chatSeenAt);
}

/** A code whose time is over is gone with its words, and the main button gets another one. */
async function checkCodeOver({page, world}, label) {
  const signIn = page.locator('#signin-page');
  await signIn.locator('.signin-expired').waitFor();
  assert.ok(!(await signIn.innerText()).includes('Enter this code'), `${label}: the page asks for a code that ended`);
  assert.equal(await signIn.locator('.signin-code').count(), 0, `${label}: no code`);
  await pressed(page, 'Get a new code');
  await assertCode(page);
  assert.deepEqual(world.posts, ['cancel', 'start'], `${label}: the old code is canceled first`);
}

/** A failed sign-in shows this title and the worker's reason, no code, and the main button gets a new one. */
async function checkFailed({page}, label, title) {
  await page.locator('#signin-page').getByText(REASON, {exact: true}).waitFor();
  assert.equal(await page.locator('#signin-title').innerText(), title, `${label}: the title`);
  assert.equal(await page.locator('#signin-page .signin-code').count(), 0, `${label}: no code`);
  await pressed(page, 'Get a new code');
  await assertCode(page);
}

/** Set the state of the integration that the fixture reports with its next status. */
async function setIntegration(context, state) {
  const answer = await context.request.post(`${PAGE}fixture/integration`, {data: {state}});
  assert.ok(answer.ok(), `the fixture did not take the integration state ${state}`);
}

/**
 * Send one question from the message box and read its reply. The fixture's worker echoes the question, so this proves the
 * round trip of the page and no real answer.
 */
async function checkFirstReply(page, label) {
  const question = `Which synthetic lights are on? Change nothing. Reference ${Date.now()}`;
  await page.locator('#message').fill(question);
  const [sent] = await Promise.all([
    page.waitForResponse(response => response.request().method() === 'POST' && response.url() === `${PAGE}tasks`),
    page.locator('#send').click(),
  ]);
  const {task_id: id, status} = await sent.json();
  assert.ok(id && status !== 'in_queue', `${label}: the question started a chat, and does not wait in the queue`);
  const answer = page.getByRole('group', {name: 'Codex reply', exact: true});
  await answer.getByText(`Preview response: ${question}`, {exact: true}).waitFor();
  assert.equal(await answer.count(), 1, `${label}: one reply`);
  assert.match(await answer.locator('.turn-meta').innerText(), /^Completed/, `${label}: the reply is complete`);
  assert.equal(await page.locator('.message.user').innerText(), question, `${label}: the sent message stands apart`);
  assert.equal(await page.locator('.exchange.queued').count(), 0, `${label}: nothing waits in the queue`);
  const {task} = await (await page.request.get(`${PAGE}tasks/${id}`)).json();
  assert.equal(task.turns.at(-1).summary, `Preview response: ${question}`, `${label}: the reply is of the chat just started`);
}

// A row runs at phone width, or at each of its own `viewports`.
const PAGE_CASES = [
  {name: 'the status comes late, signed out, no chat', world: {auth: signedOut, statusMs: 1000}, check: async ({page}, label) => {
    await assertPageShows(page, true, label);
    assert.equal(await page.evaluate(() => window.chatSeenAt), undefined, `${label}: the chat showed first`);
  }},
  {name: 'the status never comes', world: {auth: signedOut, statusMs: Infinity}, check: async ({page}, label) => {
    const seen = await chatSeenAt(page);
    assert.ok(seen >= 2900 && seen < 6000, `${label}: the chat showed after ${seen} ms`);
    await assertPageShows(page, false, label);
  }},
  {name: 'signed in last time, and the status never comes', world: {auth: signedIn}, check: async ({page, world}, label) => {
    world.statusMs = Infinity;
    await page.reload();
    const seen = await chatSeenAt(page);
    assert.ok(seen < 2900, `${label}: the chat showed after ${seen} ms`);
  }},
  {name: 'the time of the code ends', world: {auth: {...waiting, expires_in: 2}}, check: checkCodeOver},
  {name: 'the worker reports a code with no time left', world: {auth: {...waiting, expires_in: 0}}, check: checkCodeOver},
  {name: '"I did this", and the request fails', world: {auth: signedOut, startFails: true}, check: async ({page, world}, label) => {
    await pressed(page, 'I did this');
    await page.locator('#signin-error').waitFor();
    assert.deepEqual(world.posts, ['start'], `${label}: the request was sent`);
    await page.reload();
    await page.locator('#signin-page[data-step="1"]').waitFor();
  }},
  {name: 'ten seconds with a waiting code', world: {auth: waiting}, check: async ({page, world}, label) => {
    await assertCode(page);
    await page.waitForTimeout(10000);
    assert.ok(world.statusReads >= 3, `${label}: the status was read ${world.statusReads} times`);
    assert.equal(world.savedChatReads, 1, `${label}: requests for the chat list`);
  }},
  {name: 'signed out, no chat, then a first reply', world: {auth: signedOut, fixtureOnly: true}, viewports: VIEWPORTS,
    check: async ({page, world, context}, label) => {
    // The chat must work before the integration is set up; the reload below reads this state.
    await setIntegration(context, 'not_connected');
    await assertPageShows(page, true, label);
    await page.locator('#signin-page[data-step="1"]').waitFor();
    assert.match(await largeLink(page).getAttribute('href'), /^https:\/\/chatgpt\.com\//, `${label}: the settings link`);
    await pressed(page, 'I did this');
    await assertCode(page);
    // The worker holds the code: a reload shows it again and asks for no new one.
    await page.reload();
    await assertCode(page);
    assert.deepEqual(world.posts, ['start'], `${label}: one code was asked for`);
    const stored = await page.evaluate(() => JSON.stringify([{...localStorage}, {...sessionStorage}]));
    assert.ok(!stored.includes(waiting.user_code), `${label}: the code is in browser storage`);
    await pressed(page, 'Back');
    await page.locator('#signin-page[data-step="1"]').waitFor();
    await pressed(page, 'I did this');
    await assertCode(page);
    world.auth = signedIn;
    await page.locator('#signin-page[data-step="3"]').waitFor({timeout: 10000});
    await assertPageShows(page, false, label);
    await page.locator('#integration-notice').waitFor();
    await checkFirstReply(page, label);
    assert.deepEqual(world.outside, [], `${label}: requests outside the fixture`);
  }},
  {name: 'signed out, with chats and a draft', world: {auth: signedIn, chats: [savedChat]}, check: async ({page, world}, label) => {
    await page.locator('.chat-row').first().waitFor({state: 'attached'});
    await page.locator('#message').fill('A synthetic draft');
    world.auth = signedOut;
    await page.evaluate(() => loadLogin());
    await page.locator('#signin-line').waitFor();
    await assertPageShows(page, false, label);
    // Sign in again opens the page; Back returns to the chat. The draft stays through both.
    await page.locator('#signin-again').click();
    await assertPageShows(page, true, label);
    await pressed(page, 'Back');
    await assertPageShows(page, false, label);
    assert.equal(await page.locator('#message').inputValue(), 'A synthetic draft', `${label}: the draft`);
    assert.ok((await page.locator('#message').boundingBox()).height > 10, `${label}: the draft can be read`);
  }},
  {name: 'code waits, then signed in', world: {auth: waiting}, check: async ({page, world, context}, label) => {
    await assertCode(page);
    assert.equal(await pressLargeLink(page, context), waiting.verification_url, `${label}: the link`);
    assert.equal(await page.evaluate(() => navigator.clipboard.readText()), waiting.user_code, `${label}: the copied code`);
    // The press alone signs nobody in; only the worker's status does.
    await assertPageShows(page, true, label);
    // Settings opened and closed over the page does not stop the wait for the worker.
    await page.evaluate(() => document.getElementById('settings-button').onclick());
    await page.evaluate(() => document.getElementById('settings').close());
    world.auth = signedIn;
    await page.locator('#signin-page[data-step="3"]').waitFor({timeout: 10000});
    await assertPageShows(page, false, label);
    assert.equal(await page.locator('#signin-line').isVisible(), false, `${label}: no line`);
  }},
  {name: 'code ended', world: {auth: {...failed, user_code: waiting.user_code}},
    check: (opened, label) => checkFailed(opened, label, 'This code has ended')},
  {name: 'failed before a code', world: {auth: failed},
    check: (opened, label) => checkFailed(opened, label, 'The sign-in did not start')},
  {name: 'no clipboard', world: {auth: waiting, clipboard: false}, check: async ({page, context}, label) => {
    await assertCode(page);
    assert.equal(await pressLargeLink(page, context), waiting.verification_url, `${label}: the link`);
    assert.equal(await page.evaluate(() => getSelection().toString().trim()), waiting.user_code, `${label}: the selection`);
    assert.ok(await page.locator('#signin-page .signin-copied').isVisible(), `${label}: the page asks for a copy by hand`);
  }},
  {name: 'a link that is not https', world: {auth: {...waiting, verification_url: 'http://auth.example/device'}},
    check: async ({page}, label) => {
      await assertCode(page);
      assert.equal(await largeLink(page).count(), 0, `${label}: no link`);
    }},
];

/** The sign-in page and the line, one row of PAGE_CASES at a time. */
async function checkPageStates(browser) {
  for (const {name, world, check, viewports = [VIEWPORTS[0]]} of PAGE_CASES) {
    for (const viewport of viewports) {
      const label = `${name}, ${viewport.width} px`;
      const opened = await openChat(browser, world, viewport);
      try {
        await check(opened, label);
      } finally {
        // The other checks share the fixture and expect a connected integration.
        await setIntegration(opened.context, 'ok');
      }
      assert.deepEqual(opened.world.errors, [], `${label}: no script error`);
      await opened.context.close();
    }
  }
}

// The attention mark on the ChatGPT part: a code that waits is no trouble; a known fault is.
const MARK_CASES = [
  {name: 'a code waits', auth: waiting, marked: false},
  {name: 'a code waits beside a refused sign-in',
    auth: {...waiting, codex_login: {...waiting.codex_login, has_auth_file: true, server_check: 'rejected'}}, marked: true},
  {name: 'a failed code', auth: failed, marked: true},
  {name: 'signed out', auth: signedOut, marked: true},
];

/** Each row of MARK_CASES, on the ChatGPT part and on the header of the section that holds it. */
async function checkMarks(browser) {
  for (const {name, auth, marked} of MARK_CASES) {
    const {page, errors} = await openSettings(browser, VIEWPORTS[1], auth, githubBase);
    await page.locator('#chatgpt-section .settings-status').filter({hasText: /\S/}).waitFor();
    for (const id of ['chatgpt-section', 'accounts-section'])
      assert.equal(await page.locator(`#${id}`).evaluate(section => section.classList.contains('needs-attention')), marked,
        `${name}: the mark on #${id}`);
    assert.deepEqual(errors, [], name);
    await page.close();
  }
}

/** Run every check in an open browser. */
async function run(browser) {
  for (const viewport of VIEWPORTS) {
    const phone = viewport.width < 700;
    const label = `${viewport.width}x${viewport.height}`;
    const {page, errors} = await openSettings(browser, viewport, waiting, githubWaiting);
    await checkChatgptSigningIn(page, phone, label);
    await checkGithubSigningIn(page, label);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true,
      `${label}: the page scrolls sideways`);
    assert.equal(await page.locator('#settings').evaluate(d => d.scrollWidth <= d.clientWidth), true,
      `${label}: the settings panel scrolls sideways`);
    assert.deepEqual(errors, []);
    await page.close();
  }
  await checkOtherStates(browser);
  await checkMarks(browser);
  await checkPageStates(browser);
  console.log(`PASS: the sign-in page and the line above the message box: ${PAGE_CASES.map(row => row.name).join('; ')}`);
  console.log('PASS: signing-in panels (ChatGPT and GitHub) at 360 and 1280 px show the link, the code with its timer, '
    + 'the folded QR code (ChatGPT) and one Cancel; signed-out and signed-in panels keep their text and buttons; Sign in '
    + 'only while signed out, and the ChatGPT details only while signed in');
}

module.exports = run;

if (require.main === module) {
  (async () => {
    const browser = await chromium.launch({headless: true});
    try {
      await run(browser);
    } finally {
      await browser.close();
    }
  })().catch(error => { console.error(error); process.exitCode = 1; });
}
