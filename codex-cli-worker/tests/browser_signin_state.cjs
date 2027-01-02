// The signing-in state of the ChatGPT and GitHub panels in Settings: only the sign-in link, the code with its timer
// and (ChatGPT) the folded QR code show, then one quiet Cancel. No Sign out, no Codex requirement paragraph and no
// account-access line while signing in; the signed-out and signed-in states keep them. Runs at phone width and
// on a desktop. Then the sign-in page and the line above the message box, one row for each state of the worker
// (PAGE_CASES), and the first account check when Settings closes over it (FIRST_CHECK_CASES).
// browser_settings_phone.cjs runs this file; it also runs alone. Run with tests/web_fixture.py serving the page.
// Every code, name and address is synthetic. The first account check is also checked in node without a browser or
// a fixture: "node browser_signin_state.cjs core" loads the real page scripts and checks the retry alone; without
// the argument the browser check runs as well.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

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

/*
 * A slow first open: the page opens with the first read of the sign-in state held, Settings opens over it (a second
 * read starts), and the reads then fail. Closing Settings stops the check (chat-connections_parts.js) and poll()
 * drops the run a stopped read would schedule, so the check must ask for another one itself while the first
 * account result is still missing. Two guards in chat-settings.js carry that: the line in loadLogin's catch that
 * calls polls.login.after(3000) when signinPage.auth is null, and the close listener that re-arms it after the
 * stop. The rows below close Settings before the reply (the card's order) and after the failed reads (the owner
 * closes a moment later); the second needs the close listener. The node check below (FIRST_CHECK_ROWS) checks each
 * guard alone without a browser or a fixture, so a card mutation turns the load of this file red even where the
 * browser check cannot start.
 */
const FIRST_CHECK_CASES = [
  {name: 'the held read fails on the wire', closeBefore: true, fail: route => route.abort('failed')},
  {name: 'the held read answers with an error', closeBefore: true,
    fail: route => route.fulfill({status: 500, json: {ok: false, error: 'Synthetic worker failure.'}})},
  {name: 'Settings closes after the held reads have failed', closeBefore: false,
    fail: route => route.abort('failed')},
];

/** Open the page with every read of the sign-in state held until releaseHeld() lets the held ones through. */
async function openHeldChat(browser, fail) {
  const context = await browser.newContext({viewport: VIEWPORTS[1]});
  const page = await context.newPage();
  const world = {reads: 0, phase: 'held', errors: [], release: null, releaseHeld: null};
  page.on('pageerror', error => world.errors.push(error.message));
  world.release = new Promise(resolve => { world.releaseHeld = resolve; });
  await page.route('**/auth/status', async route => {
    world.reads += 1;
    if (world.phase === 'held') await world.release;
    if (world.phase === 'fail') return fail(route);
    return route.fulfill({json: {ok: true, auth: signedOut}});
  });
  await page.route(/\/tasks\?/, route => route.fulfill({json: {ok: true, tasks: [], total: 0,
    next_offset: null, active_task_id: null, queue: []}}));
  await page.goto(PAGE);
  return {page, world, context};
}

/** Wait until the route has seen count reads of the sign-in state. */
async function waitReads(page, world, count, label) {
  for (let tries = 50; tries && world.reads < count; tries -= 1) await page.waitForTimeout(100);
  assert.ok(world.reads >= count, `${label}: ${count} reads of the sign-in state were sent`);
}

/** Close Settings and wait until the close event has run every close listener. */
async function closeSettings(page) {
  await page.evaluate(() => Promise.all([
    new Promise(resolve => document.getElementById('settings')
      .addEventListener('close', resolve, {once: true})),
    document.getElementById('settings').close(),
  ]));
}

/** One row of FIRST_CHECK_CASES: the check goes on after Settings closes and the first result fills the page. */
async function checkFirstCheckKeepsGoing(opened, label, row) {
  const {page, world} = opened;
  // Opening Settings starts a second read over the held first one.
  await page.getByRole('button', {name: 'Open settings', exact: true}).click();
  await page.locator('#settings[open]').waitFor();
  await waitReads(page, world, 2, label);
  if (row.closeBefore) {
    // Close Settings before any reply; its close handler stops the check while both reads are still held.
    await closeSettings(page);
    world.phase = 'fail';
    world.releaseHeld();
  } else {
    // Let the held reads fail while Settings is still open; the guard arms a run, then the owner closes Settings.
    world.phase = 'fail';
    world.releaseHeld();
    await page.waitForFunction(() => document.getElementById('codex-status-summary').textContent === 'Unavailable',
      undefined, {timeout: 10000});
    await closeSettings(page);
  }
  await page.waitForFunction(() => document.getElementById('codex-status-summary').textContent === 'Unavailable',
    undefined, {timeout: 10000});
  assert.equal(await page.locator('#codex-status-row').evaluate(r => r.dataset.state), 'error',
    `${label}: the foot row marks the fault`);
  // The guards, seen once the close has run: the closed Settings stopped the check, and the line in loadLogin's
  // catch (or, when the close landed inside its window, the close listener that re-arms it) left a run scheduled.
  // Without them no run is scheduled here and no read below comes.
  await page.waitForFunction(() => polls.login.waiting === true, undefined, {timeout: 2000});
  // The check reads again although Settings closed over it: three seconds after the failed reads.
  const before = world.reads;
  await page.waitForTimeout(4500);
  assert.ok(world.reads > before, `${label}: the check reads the sign-in state again after Settings closed`);
  // The worker's first answer ends the retries of the fault and fills the page: the foot row and the steps.
  world.phase = 'answered';
  await page.waitForFunction(() => document.getElementById('codex-status-summary').textContent === 'Not signed in',
    undefined, {timeout: 15000});
  assert.equal(await page.locator('#login-status').textContent(), 'Not signed in to ChatGPT.',
    `${label}: the status line`);
  await page.locator('#signin-page[data-step="1"]').waitFor({state: 'visible', timeout: 10000});
  assert.equal(await page.locator('#signin-step').textContent(), 'Step 1 of 3', `${label}: the sign-in steps`);
  assert.deepEqual(world.errors, [], `${label}: no script error`);
}

/** Each row of FIRST_CHECK_CASES, one page at a time. */
async function checkFirstCheck(browser) {
  for (const row of FIRST_CHECK_CASES) {
    const opened = await openHeldChat(browser, row.fail);
    try {
      await checkFirstCheckKeepsGoing(opened, `${row.name}, ${VIEWPORTS[1].width} px`, row);
    } finally {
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
  await checkFirstCheck(browser);
  console.log(`PASS: the sign-in page and the line above the message box: ${PAGE_CASES.map(row => row.name).join('; ')}`);
  console.log('PASS: the first account check keeps reading after Settings closes over it: '
    + FIRST_CHECK_CASES.map(row => row.name).join('; '));
  console.log('PASS: signing-in panels (ChatGPT and GitHub) at 360 and 1280 px show the link, the code with its timer, '
    + 'the folded QR code (ChatGPT) and one Cancel; signed-out and signed-in panels keep their text and buttons; Sign in '
    + 'only while signed out, and the ChatGPT details only while signed in');
}

// --- The first account check in node, without a browser or a fixture ---
//
// The stubbed page below is the harness the Python page checks use (test_web_ui_repairs.py); the assets are the
// ones test_signin_poll.py loads for the same poll. Plain objects stand in for the page's elements, and the clock
// is recorded and never fired, so the checks are exact and quick.

/** One stubbed element, as the page's scripts meet it. */
function makeElement(tag = "div", id = "") {
  const attrs = new Map();
  const classes = new Set();
  const listeners = new Map();
  const children = [];
  const el = {
    tagName: tag.toUpperCase(),
    id,
    hidden: false,
    disabled: false,
    open: false,
    value: "",
    textContent: "",
    innerHTML: "",
    title: "",
    checked: false,
    readOnly: false,
    scrollTop: 0,
    scrollHeight: 100,
    clientHeight: 100,
    offsetWidth: 100,
    offsetHeight: 100,
    offsetParent: {},
    parentElement: null,
    children,
    options: [],
    selectedOptions: [],
    elements: {},
    dataset: {},
    style: {
      _props: new Map(),
      setProperty(k, v) { this._props.set(k, v); },
      removeProperty(k) { this._props.delete(k); },
    },
    get className() { return [...classes].join(" "); },
    set className(v) {
      classes.clear();
      for (const n of String(v || "").split(/\s+/)) if (n) classes.add(n);
    },
    classList: {
      add(...names) { for (const n of names) classes.add(n); },
      remove(...names) { for (const n of names) classes.delete(n); },
      toggle(name, force) {
        if (force === undefined) {
          if (classes.has(name)) { classes.delete(name); return false; }
          classes.add(name); return true;
        }
        if (force) classes.add(name); else classes.delete(name);
        return Boolean(force);
      },
      contains(name) { return classes.has(name); },
    },
    setAttribute(k, v) { attrs.set(k, String(v)); },
    getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
    removeAttribute(k) { attrs.delete(k); },
    toggleAttribute(k, force) {
      const next = force === undefined ? !attrs.has(k) : Boolean(force);
      if (next) attrs.set(k, ""); else attrs.delete(k);
      if (k === "disabled") el.disabled = next;
      return next;
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    removeEventListener(type, fn) {
      const list = listeners.get(type);
      if (!list) return;
      const idx = list.indexOf(fn);
      if (idx >= 0) list.splice(idx, 1);
    },
    dispatchEvent(event) {
      event.target ??= el;
      for (const fn of [...(listeners.get(event.type) || [])]) fn(event);
      return !event.defaultPrevented;
    },
    append(...nodes) {
      for (const n of nodes) {
        if (n && typeof n === "object") { n.parentElement = el; children.push(n); }
        else children.push({ textContent: String(n), children: [] });
      }
    },
    prepend(...nodes) {
      for (const n of [...nodes].reverse()) {
        if (n && typeof n === "object") { n.parentElement = el; children.unshift(n); }
      }
    },
    before() {},
    after() {},
    insertBefore(n) { el.append(n); },
    replaceChildren(...nodes) { children.length = 0; el.append(...nodes); },
    remove() { el.parentElement = null; },
    contains(other) {
      if (other === el) return true;
      return children.some((c) => c === other || c.contains?.(other));
    },
    closest() { return null; },
    matches() { return false; },
    focus() { el._focused = true; },
    select() {},
    click() { el.onclick?.({ target: el, preventDefault() {}, stopPropagation() {} }); },
    show() { el.open = true; },
    showModal() { el.open = true; for (const fn of el._attrObservers || []) fn(); },
    close() { el.open = false; for (const fn of el._attrObservers || []) fn(); el.dispatchEvent({ type: "close", target: el }); },
    reset() {},
    requestSubmit() {},
    getBoundingClientRect() { return { left: 0, top: 0, right: 100, bottom: 100, width: 100, height: 100 }; },
    getContext() { return { fillStyle: "#000000", drawImage() {} }; },
    querySelector(sel) { return el.querySelectorAll(sel)[0] || null; },
    querySelectorAll(sel) {
      const action = /^\[data-action="([^"]+)"\]$/.exec(sel);
      const cls = /^\.([A-Za-z0-9_-]+)$/.exec(sel);
      if (!action && !cls) return [];
      const out = [];
      const walk = (node) => {
        for (const c of node.children || []) {
          if (action && c.dataset?.action === action[1]) out.push(c);
          else if (cls && c.classList?.contains(cls[1])) out.push(c);
          walk(c);
        }
      };
      walk(el);
      return out;
    },
    get isConnected() { return true; },
    get firstElementChild() { return children[0] || null; },
    get childElementCount() { return children.length; },
  };
  return el;
}

/** A stubbed page: the document, the window and the globals the page scripts read at load. */
function createDom() {
  const byId = new Map();
  const docListeners = new Map();
  const storage = new Map();
  const revokedUrls = [];
  let urlCounter = 0;
  const getEl = (id) => {
    if (!byId.has(id)) {
      const el = makeElement("div", id);
      el.parentElement = makeElement("div");
      byId.set(id, el);
    }
    return byId.get(id);
  };
  const body = makeElement("body");
  const documentElement = makeElement("html");
  documentElement.hasAttribute = () => false;
  const doc = {
    hidden: false,
    body,
    documentElement,
    activeElement: body,
    cookie: "",
    getElementById: getEl,
    createElement: (tag) => makeElement(tag),
    createElementNS: (_ns, tag) => makeElement(tag),
    createTextNode: (text) => ({ textContent: String(text), children: [] }),
    createRange: () => ({ selectNodeContents() {} }),
    querySelector: (sel) => {
      if (sel.startsWith("#")) return getEl(sel.slice(1));
      if (sel === "main" || sel === ".app") return makeElement("div");
      return null;
    },
    querySelectorAll: () => [],
    getElementsByName: () => [],
    addEventListener(type, fn, capture = false) {
      const key = `${type}:${Boolean(capture)}`;
      if (!docListeners.has(key)) docListeners.set(key, []);
      docListeners.get(key).push(fn);
    },
    removeEventListener(type, fn, capture = false) {
      const key = `${type}:${Boolean(capture)}`;
      const list = docListeners.get(key);
      if (!list) return;
      const idx = list.indexOf(fn);
      if (idx >= 0) list.splice(idx, 1);
    },
    dispatchEvent(event) {
      event.target ??= doc;
      for (const capture of [true, false]) {
        const key = `${event.type}:${capture}`;
        for (const fn of [...(docListeners.get(key) || [])]) fn(event);
      }
      return !event.defaultPrevented;
    },
  };
  const ctx = vm.createContext({
    console,
    URL: class extends URL {
      static createObjectURL() { return `blob:test-${++urlCounter}`; }
      static revokeObjectURL(u) { if (u) revokedUrls.push(u); }
    },
    CSS: { escape: (s) => String(s) },
    Option: function(label, value) { return { label, value }; },
    Event: class { constructor(type, init = {}) { this.type = type; this.cancelable = Boolean(init.cancelable); this.defaultPrevented = false; } preventDefault() { this.defaultPrevented = true; } },
    CustomEvent: class { constructor(type, init = {}) { this.type = type; this.detail = init.detail; } },
    ResizeObserver: class { observe() {} disconnect() {} },
    MutationObserver: class {
      constructor(fn) { this._fn = fn; }
      observe(target) {
        if (!target) return;
        target._attrObservers ||= [];
        target._attrObservers.push(this._fn);
      }
      disconnect() {}
    },
    AbortController,
    Intl,
    document: doc,
    location: { href: "http://localhost/", protocol: "http:", reload() {} },
    navigator: { userAgent: "node-test" },
    localStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
      removeItem: (k) => storage.delete(k),
    },
    sessionStorage: {
      _m: new Map(),
      getItem(k) { return this._m.has(k) ? this._m.get(k) : null; },
      setItem(k, v) { this._m.set(k, String(v)); },
      removeItem(k) { this._m.delete(k); },
    },
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    getComputedStyle: () => ({ visibility: "visible", getPropertyValue: () => "" }),
    getSelection: () => ({ rangeCount: 0, isCollapsed: true, removeAllRanges() {}, addRange() {} }),
    fetch: async () => ({ status: 200, ok: true, json: async () => ({ ok: true, defaults: { reasoning_effort: "medium" }, models: [] }), clone() { return { arrayBuffer: async () => new ArrayBuffer(0) }; } }),
    setTimeout: () => 1,
    clearTimeout: () => {},
    setInterval: () => 1,
    clearInterval: () => {},
    performance: { now: () => 1000 },
    innerWidth: 1280,
    innerHeight: 800,
    _docListeners: docListeners,
    _revokedUrls: revokedUrls,
    _storage: storage,
    _makeElement: makeElement,
    _flush: () => new Promise((r) => setTimeout(r, 10)),
  });
  const winListeners = new Map();
  ctx.addEventListener = (type, fn) => {
    if (!winListeners.has(type)) winListeners.set(type, []);
    winListeners.get(type).push(fn);
  };
  ctx.removeEventListener = (type, fn) => {
    const list = winListeners.get(type);
    if (!list) return;
    const idx = list.indexOf(fn);
    if (idx >= 0) list.splice(idx, 1);
  };
  ctx.dispatchEvent = (event) => {
    for (const fn of [...(winListeners.get(event.type) || [])]) fn(event);
    return true;
  };
  ctx.window = ctx;
  ctx.parent = ctx;
  ctx.globalThis = ctx;
  return ctx;
}

function loadAssets(ctx, names) {
  const dir = path.join(__dirname, "..", "web", "assets");
  for (const name of names) {
    vm.runInContext(fs.readFileSync(path.join(dir, name), "utf8"), ctx, { filename: name });
  }
}

// One row per case, in one table: the case name, the statements the case sets up before the read runs, the delay
// the poll must ask for (null: no repeat), and whether the owner closes Settings after the failed read (close).
// The read always fails; __stop stops the check while the read is in flight, as closing Settings does. Row 2 pins
// the retry that must stay (a failed read while the check runs keeps its short step); it holds with or without the
// guards, so rows 1, 3 and 4 are the ones that turn red when a guard is taken out or turned around.
const FIRST_CHECK_ROWS = [
  { name: "a-result-is-missing-and-settings-closed-over-the-read",
    setup: "globalThis.__stop = true;", delay: 3000 },
  { name: "a-result-is-missing-and-the-check-runs",
    setup: "", delay: 3000 },
  { name: "a-result-has-arrived-and-settings-closed-over-the-read",
    setup: "globalThis.__stop = true; signinPage.auth = signedOut;", delay: null },
  // The owner closes Settings after the failed read, inside the window the guard armed: the close handler clears
  // that run, and the re-arm in chat-settings.js arms it again while the first result is still missing.
  { name: "settings-closed-after-a-failed-read-while-it-was-open",
    setup: "", delay: 3000, close: true },
  { name: "settings-closed-after-a-first-result-has-arrived",
    setup: "signinPage.auth = signedOut;", delay: null, close: true },
];

/**
 * The first account check, checked without a browser, in the stubbed page above. The guards it checks are in
 * chat-settings.js: the line in loadLogin's catch that calls polls.login.after while signinPage.auth is missing,
 * and the close listener, added at DOMContentLoaded, that re-arms after the stop while the result is missing.
 * Rows: a failed first read with Settings closed over the read asks for 3000 (the guard line); a failed read while
 * the check runs keeps its short step of 3000; a failed read after a first result arrived, with Settings closed
 * over the read, ends the repeats (without that close the delay rule still asks 3000 for a failed read, which
 * test_signin_poll.py pins); a close after a failed read re-arms 3000 while the result is still missing (the close
 * listener); a close after a first result re-arms nothing. Taking the guard line out turns the first row red,
 * turning its condition around turns the third red, and taking the close listener out turns the fourth red.
 */
async function checkFirstCheckInNode() {
  const ctx = createDom();
  loadAssets(ctx, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js",
    "chat-activity.js", "chat-helpers.js", "chat-settings.js", "chat-settings_parts.js", "chat-connections.js",
    "chat-connections_parts.js", "chat-compose.js"]);
  ctx.document.dispatchEvent({ type: "DOMContentLoaded" }); // As a browser does after the deferred scripts.
  const body = FIRST_CHECK_ROWS.map((row) => {
    const closeStep = row.close ? `
      // The owner closes Settings after this failed read. The close handler in chat-connections_parts.js stops the
      // check and clears the run the guard armed; the listener in chat-settings.js, which runs next, arms it again.
      asked = undefined;
      $("settings").close();` : "";
    return `
      asked = undefined;
      signinPage.auth = null; // Every case starts without a first result; a case may then hold one.
      ${row.setup}
      try { await polls.login.run(); } catch (_) { /* A failure reaches the caller, as poll() says. */ }${closeStep}
      rows.push({ name: ${JSON.stringify(row.name)}, delay: asked === undefined ? null : asked });`;
  }).join("");
  const done = vm.runInContext(`
  controls = () => {}; // The chat controls live in later files; the check never needs them.
  let asked; // The delay the poll last asked for through setTimeout; none was asked while it stays undefined.
  setTimeout = (fn, delay) => { asked = delay; return 1; };
  globalThis.__stop = false; // Set by a case: the read stops the check while it is in flight.
  api = async (path) => {
    if (path === "auth/status") {
      if (globalThis.__stop) { globalThis.__stop = false; polls.login.stop(); }
      throw new Error("the read failed");
    }
    if (path.startsWith("tasks")) return { total: 0, tasks: [] };
    throw new Error("unexpected read: " + path);
  };
  const signedOut = { status: "none", pending: false, codex_login: { status_ok: false } };
  const rows = [];
  globalThis.__rows = rows;
  (async () => {${body}
  })();`, ctx);
  await done;
  for (const row of FIRST_CHECK_ROWS) {
    const got = ctx.__rows.find((entry) => entry.name === row.name);
    assert.ok(got, `${row.name}: the case ran`);
    assert.equal(got.delay, row.delay, `${row.name}: the delay the poll asks for after the failed read`);
  }
  // The failed read left the foot line saying so, in every case.
  assert.equal(ctx.document.getElementById("codex-status-summary").textContent, "Unavailable",
    "the foot line says the sign-in state could not be read");
  assert.equal(ctx.document.getElementById("codex-status-row").dataset.state, "error",
    "the foot row marks the fault");
}

// Run the node check as soon as this file loads, whether it is run alone, run as "core", or required by
// browser_settings_phone.cjs. It needs no browser, no fixture and no Playwright, so a card mutation turns the
// load itself red even in an environment where the browser check in this file cannot start.
const firstCheck = checkFirstCheckInNode().catch((error) => {
  console.error("browser_signin_state.cjs: the node check of the first account check failed:");
  console.error(error);
  // Run alone, stop here with the failure. Required by another suite (browser_settings_phone.cjs), leave the exit
  // code for it instead, so the browser run already in flight finishes and still reports the failure.
  if (require.main === module) process.exit(1);
  process.exitCode = 1;
});

module.exports = run;

if (require.main === module) {
  // checkFirstCheckInNode already ran when this file loaded (see the call above), so it has run by the time
  // we get here. "node browser_signin_state.cjs core" stops there, with no browser, fixture or Playwright;
  // without the argument the browser check runs too, which needs all three.
  const main = async () => {
    if (process.argv[2] === "core") {
      await firstCheck;
      console.log("core: the first account check keeps reading after Settings closes over it");
      return;
    }
    const { chromium } = require("playwright");
    const browser = await chromium.launch({ headless: true });
    try {
      await run(browser);
    } finally {
      await browser.close();
    }
  };
  main().catch((error) => { console.error(error); process.exitCode = 1; });
}
