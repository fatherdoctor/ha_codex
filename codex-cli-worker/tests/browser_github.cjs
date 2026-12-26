// The GitHub card against a mocked worker (the b1 routes); run with tests/web_fixture.py serving the page.
// Every code, token, account and repository here is synthetic.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');

const CODE = 'TEST-CODE';
const TOKEN = 'github_pat_' + 'S'.repeat(70);
const REVOKE_APP = 'https://github.com/settings/apps/authorizations';
const REVOKE_TOKEN = 'https://github.com/settings/tokens';
const CONFIGURE = 'https://github.com/settings/installations/7';
const idle = {status: 'idle', user_code: '', verification_uri: '', expires_at: null, error: ''};

function status(state, extra = {}) {
  const connected = !['disconnected', 'connecting'].includes(state);
  return {
    state, kind: connected ? 'app' : null, account: connected ? {login: 'synthetic-owner'} : null,
    client_id_source: 'built_in',
    repositories: connected ? [{full_name: 'synthetic-owner/house', private: true, push: true}] : [],
    expected_repositories: connected ? ['synthetic-owner/house'] : [], missing: [], extra: [],
    working: connected ? ['synthetic-owner/house'] : [],
    permissions: connected ? {contents: 'write', metadata: 'read'} : null, permission_problem: null,
    expires_at: null, connected_at: connected ? '2026-11-16T12:00:00Z' : null,
    last_check: connected ? {at: '2026-11-16T13:00:00Z', state, reason: ''} : null, last_test: null,
    revoke_url: REVOKE_APP, add_repositories_url: connected ? CONFIGURE : '', flow: idle, ...extra,
  };
}

/** The page recovers by itself: after a failed read, a read that hangs, and when the owner comes back to it. */
async function checkRecovery(browser) {
  const page = await browser.newPage({viewport: {width: 390, height: 844}});
  const errors = []; page.on('pageerror', e => errors.push(e.message));
  let github = status('connecting', {flow: {status: 'waiting_for_user', user_code: 'WXYZ-ABCD', error: '',
    verification_uri: 'https://github.com/login/device', expires_at: '2026-11-16T13:15:00Z', expires_in: 900}});
  let answer = 'ok';
  const reads = [];
  await page.route('**/github', route => {
    reads.push(Date.now());
    if (answer === 'fail') return route.abort();
    if (answer === 'hang') return undefined;
    return route.fulfill({json: {ok: true, github}});
  });
  /** Wait for the read with this number and return when it came. */
  const readAt = async (index, limit, label) => {
    for (const end = Date.now() + limit; reads.length <= index && Date.now() < end;) await page.waitForTimeout(25);
    assert.ok(reads.length > index, label);
    return reads[index];
  };
  const flowShows = pattern => page.waitForFunction(
    source => new RegExp(source).test(document.querySelector('#github-flow').textContent), pattern, {timeout: 8000});
  await page.goto('http://127.0.0.1:9137/preview/');
  await flowShows('WXYZ-ABCD');

  answer = 'fail';
  let next = reads.length;
  const failed = await readAt(next, 7000, 'a waiting code is read again');
  const repeated = await readAt(next + 1, 7000, 'a failed read is repeated');
  assert.ok(repeated - failed > 4000, 'the repeat waits about 5 seconds');

  answer = 'hang';
  next = reads.length;
  const hung = await readAt(next, 7000, 'the read that hangs');
  answer = 'ok';
  github = status('disconnected', {flow: {...idle, status: 'needs_install', error: 'SYNTHETIC'}});
  const after = await readAt(next + 1, 18000, 'a read that hangs is ended and repeated');
  assert.ok(after - hung > 9000, 'a slow read gets its 10 seconds');
  await page.waitForFunction(() => document.querySelector('#github-steps .stopped'), null, {timeout: 8000});

  // The App is installed: the page is still reading every 5 seconds, so it shows the connection.
  github = status('ok', {flow: {...idle, status: 'completed'}});
  await page.waitForFunction(() => document.querySelector('#github-status').textContent.includes('synthetic-owner'),
    null, {timeout: 8000});
  for (const [target, event] of [['document', 'visibilitychange'], ['window', 'pageshow']]) {
    next = reads.length;
    await page.evaluate(([name, type]) => (name === 'window' ? window : document).dispatchEvent(new Event(type)), [target, event]);
    await readAt(next, 2000, `${event} reads at once`);
    // The page takes the next return only when this read has ended, which can be late on a slow machine.
    await page.waitForFunction(() => !githubReturning, null, {timeout: 8000});
  }
  // One return can fire both events; it asks once.
  next = reads.length;
  await page.evaluate(() => {
    document.dispatchEvent(new Event('visibilitychange'));
    window.dispatchEvent(new Event('pageshow'));
  });
  await page.waitForTimeout(500);
  assert.equal(reads.length, next + 1, 'one return is one read');

  // The network goes while the sign-in works: the card claims nothing about now, and keeps its buttons.
  github = status('ok', {repositories: [repo('house', 'Read and write')]});
  await page.evaluate(() => openAccountItem('github-section'));
  await page.evaluate(() => loadGithub());
  const before = await look(page);
  assert.equal(before.headline, WORKS);
  assert.equal(before.rows.length, 1);
  answer = 'fail';
  next = reads.length;
  await page.evaluate(() => polls.github.run().catch(() => {}));
  const lostAt = await readAt(next, 2000, 'the read that fails');
  const lost = await look(page);
  assert.equal(lost.headline, 'Not reached');
  assert.doesNotMatch(lost.text, /\bConnected\b|worked|Tested/, 'the read fails: no claim');
  assert.match(await page.locator('#github-status').textContent(), /\d:\d\d/, 'the read fails: when the shown state was read');
  assert.equal(lost.rows.length, before.rows.length, 'the read fails: the repositories stay');
  assert.deepEqual(lost.actions, before.actions, 'the read fails: the buttons stay');
  assert.equal(lost.attention, false, 'the read fails: no attention mark');
  assert.equal(await page.locator('#github-banner').isHidden(), true, 'the read fails: no banner');
  answer = 'ok';
  const again = await readAt(next + 1, 35000, 'a failed read with no code waiting is repeated');
  assert.ok(again - lostAt > 25000, 'that repeat waits about 30 seconds');
  await page.locator('#github-headline').filter({hasText: WORKS}).waitFor();
  const back = await look(page);
  assert.match(back.text, /Tested .*\d:\d\d/, "the read works again: the time of the worker's check");

  // The network goes while a code waits: the code stays, and its time goes on from where it was.
  github = status('connecting', {flow: waitingFlow});
  await page.evaluate(() => loadGithub());
  await flowShows('WXYZ-ABCD');
  await flowShows('14:5[0-8]');
  answer = 'fail';
  await page.evaluate(() => loadGithub().catch(() => {}));
  assert.equal(await page.locator('#github-headline').textContent(), 'Not reached');
  assert.equal(await page.locator('#github-status').isVisible(), true, 'a code waits, the read fails: the reason shows');
  assert.match(await page.locator('#github-flow').innerText(), /WXYZ-ABCD[^]*14:[0-5]\d/, 'a code waits, the read fails: code and time');
  assert.deepEqual(errors, []);
  await page.close();
}

const repo = (name, access) => ({full_name: `synthetic-owner/${name}`, private: false, push: access !== 'Read only', access});
const waitingFlow = {status: 'waiting_for_user', user_code: 'WXYZ-ABCD', error: '',
  verification_uri: 'https://github.com/login/device', expires_at: '2026-11-16T13:15:00Z', expires_in: 900};
const approvedFlow = {...idle, status: 'needs_install', error: 'SYNTHETIC'};
const FAILED = 'GitHub refused to show the account (HTTP 403).';
// The worker's codes, each with words of the sentence that the page shows in its place; an unknown one shows as it is.
const REASONS = [
  ['read only', /read at least one repository, but not change it/],
  ['no Contents access', /may not open the files/],
  ['no Metadata read', /needs the Metadata permission/],
  ['no repo scope', /made without the repo scope/],
  ['the App is not installed on any repository', /not installed on a repository yet/],
  ['no repository is reached', /shares no repository/],
  ['repositories removed', /no longer shares a repository/],
  ['a code of a later version', /a code of a later version/],
];
const WORKS = 'Connected and working';
const APP_PAGE = 'https://github.com/apps/codex-for-home-assistant';

/** What the GitHub section shows now. `red` holds each shown text in the page's error color. */
const look = page => page.locator('#github-section').evaluate(section => {
  const shown = element => element.checkVisibility();
  const probe = document.createElement('i');
  probe.style.color = 'var(--error)';
  section.append(probe);
  const error = getComputedStyle(probe).color;
  probe.remove();
  return {
    text: section.innerText,
    attention: section.classList.contains('needs-attention'),
    headline: document.querySelector('#github-headline').textContent,
    steps: [...document.querySelectorAll('#github-steps li')].filter(shown).map(line => ({
      mark: line.querySelector('.github-step-mark').textContent, text: line.innerText,
      bold: Number(getComputedStyle(line).fontWeight) >= 600})),
    rows: [...document.querySelectorAll('#github-repositories > li')].filter(shown).map(row => row.textContent)
      .filter(text => text.startsWith('synthetic-owner/')),
    actions: [...section.querySelectorAll('.settings-actions > *')].filter(shown).map(action => action.textContent),
    choose: document.querySelector('#github-choose').getAttribute('href'),
    red: [...section.querySelectorAll('*')].filter(element => shown(element) && element.innerText?.trim()
      && getComputedStyle(element).color === error).map(element => element.innerText),
  };
});

// One row for each status of the worker: what the page shows, and what it must not claim.
const STATUS_CASES = [
  {name: 'a code waits; the page is loaded again', github: status('connecting', {flow: waitingFlow}),
    check: async ({seen, page, context}, label) => {
      assert.deepEqual(seen.steps.map(step => step.bold), [true, false, false], `${label}: line 1 is bold`);
      assert.equal(seen.attention, false, `${label}: no attention mark`);
      await page.reload();
      await page.evaluate(() => openAccountItem('github-section'));
      await page.locator('#github-flow .signin-code').filter({hasText: 'WXYZ-ABCD'}).waitFor();
      // One press copies the code and opens GitHub; the press alone moves no line.
      const [tab] = await Promise.all([context.waitForEvent('page'), page.locator('#github-flow a.signin-link').click()]);
      await tab.waitForLoadState();
      assert.equal(tab.url(), waitingFlow.verification_uri, `${label}: the page that opens`);
      await tab.close();
      assert.equal(await page.evaluate(() => navigator.clipboard.readText()), 'WXYZ-ABCD', `${label}: the copied code`);
      assert.deepEqual((await look(page)).steps, seen.steps, `${label}: the lines after the press`);
    }},
  {name: 'a code waits beside an expired stored sign-in', github: status('expired', {flow: waitingFlow}),
    check: ({seen}, label) => {
      assert.ok(seen.text.includes('WXYZ-ABCD'), `${label}: the code`);
      assert.equal(seen.attention, true, `${label}: the attention mark`);
    }},
  // The worker has no address of the installation yet, so the link goes to the App's own page.
  {name: 'GitHub said yes, no repository', github: status('disconnected', {flow: approvedFlow}),
    check: ({seen}, label) => assertStopped(seen, APP_PAGE, label)},
  {name: 'GitHub said yes to an App of the owner, no repository',
    github: status('disconnected', {client_id_source: 'option', flow: approvedFlow}),
    check: ({seen}, label) => assertStopped(seen, 'https://github.com/settings/installations', label)},
  {name: 'the stored sign-in lost its repositories', github: status('access_changed', {repositories: [], working: []}),
    check: ({seen}, label) => assertStopped(seen, CONFIGURE, label)},
  ...[
    ['an address that is not on github.com', 'https://github.com.example/x', APP_PAGE],
    ['an address with a user name', 'https://synthetic-name@github.com/x', APP_PAGE],
    ['an address with port 8443', 'https://github.com:8443/x', APP_PAGE],
    ['an address with port 443', 'https://github.com:443/x', 'https://github.com/x'],
  ].map(([name, address, shown]) => ({name,
    github: status('access_changed', {repositories: [], working: [], add_repositories_url: address}),
    check: ({seen}, label) => assertStopped(seen, shown, label)})),
  {name: 'one can be written, one is read only',
    github: status('ok', {repositories: [repo('house', 'Read and write'), repo('shed', 'Read only')],
      last_check: {at: new Date().toISOString(), state: 'ok', reason: ''}}),
    check: ({seen}, label) => {
      assert.equal(seen.headline, WORKS, label);
      assert.match(seen.text, /Tested today at /, `${label}: the time of the worker's check`);
      assert.equal(seen.rows.length, 2, `${label}: ${seen.rows}`);
      assert.match(seen.rows[1], /not allowed/, label);
      assert.doesNotMatch(seen.text, /write worked/, `${label}: nobody tested a write`);
      assert.deepEqual(seen.red, [], `${label}: no red`);
      assert.deepEqual(seen.actions, ['Test again', 'Add a repository', 'Sign out'], label);
    }},
  {name: 'a push has shown that the token can write',
    github: status('ok', {kind: 'token', token_type: 'fine_grained', repositories: [repo('house', 'Read and write')]}),
    check: ({seen}, label) => {
      assert.equal(seen.headline, WORKS, label);
      assert.match(seen.rows[0], /Test write worked/, label);
    }},
  {name: 'write not tested',
    github: status('ok', {kind: 'token', token_type: 'fine_grained', repositories: [repo('house', 'Not tested')]}),
    check: ({seen}, label) => {
      assert.match(seen.rows[0], /Writing is tested at the first push/, label);
      assert.doesNotMatch(seen.text, /write worked|\bConnected\b/, label);
    }},
  {name: 'the check failed', github: status('failed', {last_check: {at: '2026-11-16T13:00:00Z', state: 'failed', reason: FAILED}}),
    check: async ({seen, page, world}, label) => {
      assert.equal(seen.steps[2].mark, '!', label);
      assert.ok(seen.text.includes(FAILED), `${label}: the worker's reason`);
      assert.doesNotMatch(seen.text, /worked|\bConnected\b/, label);
      // Test again runs the worker's check, and the page shows what that check says.
      world.afterCheck = status('ok');
      await page.locator('#github-test').click();
      await page.locator('#github-headline').filter({hasText: WORKS}).waitFor();
      assert.deepEqual(world.posts, ['check'], label);
    }},
  {name: 'the last check did not reach GitHub',
    github: status('ok', {last_check: {at: '2026-11-16T13:00:00Z', state: 'ok', reason: 'unreachable'}}),
    check: async ({seen, page}, label) => {
      assert.doesNotMatch(seen.text, /worked|\bConnected\b/, label);
      assert.ok(seen.actions.includes('Test again'), label);
      const details = await page.locator('#github-details').textContent();
      assert.match(details, /could not be reached, or it cannot answer now/, label);
      assert.doesNotMatch(details, /unreachable/, label);
    }},
];

/** Line 2 stopped: what is missing, the link to GitHub's page, and nowhere the word Connected. */
function assertStopped(seen, address, label) {
  assert.deepEqual(seen.steps.map(step => step.mark), ['✓', '!', '3'], label);
  assert.match(seen.steps[1].text, /shared no repository/, label);
  assert.equal(seen.choose, address, `${label}: Choose on GitHub`);
  for (const name of ['Choose on GitHub', 'Test again']) assert.ok(seen.actions.includes(name), `${label}: ${name}`);
  assert.match(seen.text, /Use a token instead/, label);
  assert.doesNotMatch(seen.text, /\bConnected\b/, label);
}

/** Each row of STATUS_CASES, on a phone. */
async function checkStatuses(browser) {
  for (const {name, github, check} of STATUS_CASES) {
    const context = await browser.newContext({viewport: {width: 390, height: 844}});
    await context.grantPermissions(['clipboard-read', 'clipboard-write'], {origin: 'http://127.0.0.1:9137'});
    await context.route('https://github.com/**', route => route.fulfill({contentType: 'text/html', body: 'Synthetic page'}));
    const page = await context.newPage();
    const errors = []; page.on('pageerror', e => errors.push(e.message));
    const world = {github, posts: [], afterCheck: github};
    await page.route('http://127.0.0.1:9137/**/github', route => route.fulfill({json: {ok: true, github: world.github}}));
    await page.route('**/github/check', route => {
      world.posts.push('check');
      world.github = world.afterCheck;
      return route.fulfill({json: {ok: true, github: world.github}});
    });
    await page.goto('http://127.0.0.1:9137/preview/');
    await page.evaluate(() => openAccountItem('github-section'));
    await page.locator('#github-headline').filter({hasText: /\S/}).waitFor();
    await check({seen: await look(page), page, context, world}, name);
    assert.deepEqual(errors, [], name);
    await context.close();
  }
}

(async () => {
  const browser = await chromium.launch({headless: true});
  try {
    await checkRecovery(browser);
    await checkStatuses(browser);
    for (const width of [390, 1100]) {
      const page = await browser.newPage({viewport: {width, height: 844}});
      const errors = []; page.on('pageerror', e => errors.push(e.message));
      const consoleText = []; page.on('console', m => consoleText.push(m.text()));
      page.on('dialog', d => d.accept());
      let github = status('disconnected');
      const posts = [];
      // Mocked b1 routes: GET /github and the POSTs; replies are {ok, github} or {ok:false, error, github}.
      const reply = (route, code, body) => route.fulfill({status: code, json: body});
      await page.route('**/github', route => reply(route, 200, {ok: true, github}));
      const handlers = {
        connect: () => { github = status('connecting', {flow: {status: 'waiting_for_user', user_code: CODE,
          verification_uri: 'https://github.com/login/device', expires_at: '2026-11-16T13:15:00Z', expires_in: 900, error: ''}}); return [200, {ok: true, github}]; },
        cancel: () => { github = status('disconnected', {flow: {...idle, status: 'canceled'}}); return [200, {ok: true, github}]; },
        accept: () => { github = status('ok'); return [200, {ok: true, github}]; },
        token: (body) => body.token === TOKEN && body.repository === ''
          ? (github = status('ok', {kind: 'token', revoke_url: REVOKE_TOKEN}), [200, {ok: true, github}])
          : [400, {ok: false, error: 'Paste a personal access token (it starts with github_pat_ or ghp_).', github}],
        disconnect: () => posts.filter(p => p.name === 'disconnect').length === 1
          ? [409, {ok: false, error: 'Wait for the running task to end, then disconnect.', github}]
          : (github = status('disconnected', {revoke_url: REVOKE_APP}), [200, {ok: true, github}]),
        'repos/clone': (body) => [200, {ok: true, text: `Cloned ${body.repository}.`, path: `/share/${body.folder}`, github}],
        'repos/link': (body) => [200, {ok: true, text: `${body.path} now uses ${body.repository} as origin.`, path: body.path, github}],
      };
      let localReads = 0;
      await page.route('**/github/repos/local', route => {
        assert.equal(route.request().method(), 'GET');
        localReads += 1;
        return reply(route, 200, {ok: true, more: false, repositories: [
          {name: 'existing', path: '/share/existing', origin_host: 'github.com', origin_repository: 'synthetic-owner/house', linked: true},
          {name: 'homeassistant', path: '/homeassistant', origin_host: null, origin_repository: null, linked: false}]});
      });
      await page.route(/\/github\/(connect|cancel|token|accept|disconnect|repos\/clone|repos\/link)$/, route => {
        const name = new URL(route.request().url()).pathname.replace(/^.*\/github\//, '');
        assert.equal(route.request().method(), 'POST');
        const body = route.request().postDataJSON() || {};
        posts.push({name, body});
        const [code, data] = handlers[name](body);
        return reply(route, code, data);
      });
      // The page has no Check now button: the test reads the status again, as the 5-minute poll does.
      const reread = () => page.evaluate(() => loadGithub());

      await page.goto('http://127.0.0.1:9137/preview/');
      const conversations = page.getByRole('button', {name: 'Open conversations', exact: true});
      if (await conversations.isVisible()) await conversations.click();
      await page.getByRole('button', {name: 'Open settings', exact: true}).click();
      // The GitHub card follows the ChatGPT account card inside Accounts and connections; all start collapsed.
      assert.equal(await page.locator('#settings > section h3 .settings-title').first().textContent(), 'Accounts and connections');
      await page.locator('#accounts-section > h3 .settings-toggle').click();
      const card = page.locator('#github-section');
      await card.waitFor({state: 'visible'});
      assert.deepEqual(await page.evaluate(() => [...document.querySelectorAll('#accounts-section-body > section')]
        .map(section => (section.querySelector('h4 .settings-title') || section.querySelector('h4')).textContent)),
        ['ChatGPT account', 'GitHub', 'ChatGPT app pairing']);
      const toggle = card.locator('.settings-toggle');
      assert.equal(await toggle.getAttribute('aria-expanded'), 'false');
      assert.equal(await page.locator('#github-status').isHidden(), true);
      await page.waitForFunction(() => document.querySelector('#github-section .settings-status').textContent === 'Not connected');
      await toggle.click();
      assert.equal(await toggle.getAttribute('aria-expanded'), 'true');
      await page.waitForFunction(() => document.querySelector('#github-status').textContent === 'Not connected to GitHub.');
      for (const id of ['github-accept', 'github-disconnect', 'github-test', 'github-choose', 'github-add'])
        assert.equal(await page.locator('#' + id).isHidden(), true, id);

      // Connect shows the code and GitHub's device page; Cancel clears it.
      await page.locator('#github-connect').click();
      await card.locator('.signin-code').waitFor();
      assert.equal(await card.locator('.signin-code').textContent(), CODE);
      assert.equal(await card.locator('a[href="https://github.com/login/device"]').count(), 1);
      // The QR code of the same page, from the worker, folded on a phone like the ChatGPT one.
      const qr = card.locator('img.signin-qr');
      assert.equal(await qr.getAttribute('src'), 'github/qr.svg?flow=' + encodeURIComponent('2026-11-16T13:15:00Z'));
      assert.equal(await qr.getAttribute('alt'), 'QR code that opens the GitHub sign-in page');
      assert.equal(await card.locator('details.signin-qr-fold').evaluate(d => d.open), width > 700);
      assert.equal(await page.locator('#github-cancel').isVisible(), true);
      assert.match(await card.locator('.signin-expiry').textContent(), /^The code expires in \d+:\d\d\.$/);
      assert.equal(await card.locator('.settings-status').textContent(), 'Connecting: enter the code');
      await page.locator('#github-cancel').click();
      await card.locator('.signin-code').waitFor({state: 'detached'});
      await page.waitForFunction(() => document.querySelector('#github-flow').textContent.includes('canceled'));

      // A code that runs out says so and offers a new one: Get a new code cancels and connects again.
      const connect = handlers.connect;
      handlers.connect = () => { github = status('connecting', {flow: {status: 'waiting_for_user', user_code: CODE,
        verification_uri: 'https://github.com/login/device', expires_at: '2026-11-16T13:15:00Z', expires_in: 1, error: ''}});
        return [200, {ok: true, github}]; };
      await page.locator('#github-connect').click();
      await card.getByRole('button', {name: 'Get a new code', exact: true}).waitFor({state: 'visible', timeout: 5000});
      assert.equal(await card.locator('.signin-expiry').textContent(), 'This code has expired. Get a new code to sign in.');
      handlers.connect = connect;
      const before = posts.length;
      await card.getByRole('button', {name: 'Get a new code', exact: true}).click();
      await page.waitForFunction(() => /expires in/.test(document.querySelector('#github-flow .signin-expiry')?.textContent || ''));
      assert.deepEqual(posts.slice(before).map(post => post.name), ['cancel', 'connect']);
      await page.locator('#github-cancel').click();
      await card.locator('.signin-code').waitFor({state: 'detached'});

      // Connect; the worker finishes the flow and the 5-second poll shows the connection.
      await page.locator('#github-connect').click();
      await card.locator('.signin-code').waitFor();
      github = status('ok', {email: 'SYNTHETIC_PRIVATE_EMAIL', token: 'ghu_' + 'X'.repeat(36),
        flow: {...idle, status: 'completed'}});
      await page.waitForFunction(() => document.querySelector('#github-status').textContent.includes('synthetic-owner'),
        null, {timeout: 12000});
      await card.locator('.signin-code').waitFor({state: 'detached'});
      assert.equal(await card.locator('.settings-status').textContent(), 'Connected as synthetic-owner, 1 repository');
      const shown = await card.textContent();
      assert.match(shown, /synthetic-owner\/house/);
      assert.match(shown, /Does not expire; revoke it on GitHub/);
      assert.match(shown, /At least Contents read and write, Metadata read/);
      assert.doesNotMatch(shown, /SYNTHETIC_PRIVATE_EMAIL|ghu_X/);
      // '1 repository' is the App installation's set: one line says so and links to GitHub's page that adds more.
      assert.equal(await page.locator('#github-add-repositories').isVisible(), true);
      assert.equal(await page.locator('#github-add').getAttribute('href'), CONFIGURE);

      // A sign-in that works has nothing to sign in to again: Test again, Add a repository and Sign out only.
      assert.equal(await page.locator('#github-connect').isHidden(), true);
      assert.equal(await page.locator('#github-disconnect').textContent(), 'Sign out');
      // Added repositories are a note, not a problem: each is listed with what works there, one line counts them,
      // there is no banner, and Accept lets Codex use the new one.
      github = status('ok', {extra: ['synthetic-owner/new'], expected_repositories: ['synthetic-owner/house', 'synthetic-owner/shed'],
        repositories: [{full_name: 'synthetic-owner/house', private: true, push: true}, {full_name: 'synthetic-owner/new', private: false, push: true},
          {full_name: 'synthetic-owner/shed', private: true, push: true}]});
      await reread();
      await page.locator('#github-accept').waitFor({state: 'visible'});
      assert.deepEqual(await page.locator('#github-repositories li').allTextContents(), [
        '🔒 synthetic-owner/house · Test read worked. Changes are allowed.',
        'synthetic-owner/new · new · Test read worked. Changes are allowed.',
        '🔒 synthetic-owner/shed · Test read worked. Changes are allowed.',
        'This sign-in opens 3 repositories. 1 is new: choose Accept this access to let Codex use it.']);
      assert.equal(await card.locator('.settings-status').textContent(), 'Connected as synthetic-owner, 1 repository');
      assert.equal(await page.locator('#github-banner').isHidden(), true);
      // Clone and Link offer only accepted repositories, never the new one before Accept.
      const offered = await page.locator('#github-clone-repository option').allTextContents();
      assert.deepEqual(offered, ['synthetic-owner/house', 'synthetic-owner/shed']);
      // A broad token is calm: the words per repository, 20 others and a fold with the rest, one line with the number,
      // no banner.
      const many = Array.from({length: 24}, (_, n) => ({full_name: `synthetic-owner/r${n}`, private: false, push: n !== 1,
        access: n === 0 ? 'Not tested' : n === 1 ? 'Read only' : 'Read and write'}));
      github = status('ok', {kind: 'token', token_type: 'classic', repositories: many, working: ['synthetic-owner/r0'],
        usable_repositories: ['synthetic-owner/r0'], expected_repositories: many.map(repo => repo.full_name),
        can_accept: false, next_step: ''});
      await reread();
      const broad = await page.locator('#github-repositories > li').allTextContents();
      assert.equal(broad.length, 23);
      const fold = page.locator('#github-repositories details');
      assert.equal(await fold.locator('summary').textContent(), 'Show 3 more');
      assert.deepEqual(await fold.locator('li').allTextContents(), [21, 22, 23]
        .map(n => `synthetic-owner/r${n} · not chosen · Test read worked. Changes are allowed.`));
      assert.equal(await fold.evaluate(d => d.open), false);
      await fold.locator('summary').click();
      await reread();
      assert.equal(await fold.evaluate(d => d.open), true, 'an opened fold stays open');
      assert.deepEqual(broad.slice(0, 3), ['synthetic-owner/r0 · Test read worked. Writing is tested at the first push.',
        'synthetic-owner/r1 · Test read worked. Changes are not allowed.',
        'synthetic-owner/r2 · not chosen · Test read worked. Changes are allowed.']);
      assert.equal(broad.at(-1), 'This token opens 24 repositories.');
      assert.match(await page.locator('#github-details').textContent(), /Classic token/);
      assert.equal(await page.locator('#github-banner').isHidden(), true);
      assert.equal(await page.locator('#github-accept').isHidden(), true);
      assert.equal(await page.locator('#github-clone-repository option').count(), 23);
      // A repository whose last push was refused can still be cloned and linked; another read-only one cannot.
      github = status('ok', {kind: 'token', token_type: 'fine_grained', repositories: ['house', 'refused', 'shut'].map(name =>
        ({full_name: `synthetic-owner/${name}`, private: true, push: name === 'house', access: name === 'house' ? 'Not tested' : 'Read only'})),
        usable_repositories: ['synthetic-owner/house', 'synthetic-owner/refused'],
        expected_repositories: ['house', 'refused', 'shut'].map(name => `synthetic-owner/${name}`)});
      await reread();
      assert.deepEqual(await page.locator('#github-clone-repository option').allTextContents(),
        ['synthetic-owner/house', 'synthetic-owner/refused']);
      // A token that can write nowhere: red, with the worker's one step.
      github = status('access_changed', {kind: 'token', token_type: 'classic', permission_problem: 'no repo scope',
        can_accept: false, next_step: 'On GitHub, add the repo scope to this token.'});
      await reread();
      assert.match(await page.locator('#github-status').textContent(),
        /has no repository that it can read and write\. On GitHub, add the repo scope to this token\./);
      assert.equal(await page.locator('#github-banner').isHidden(), false);
      // One lost repository among several has its own line and Accept, and no banner.
      github = status('ok', {missing: ['synthetic-owner/old'], can_accept: true});
      await reread();
      assert.match(await page.locator('#github-repositories').textContent(), /synthetic-owner\/old · no longer reached/);
      assert.equal(await page.locator('#github-repositories .github-missing').count(), 0, 'a sign-in that works shows no red line');
      assert.equal(await page.locator('#github-accept').isVisible(), true);
      assert.equal(await page.locator('#github-banner').isHidden(), true);
      // With no repository in use yet, the list says so and the header names no number.
      github = status('ok', {working: []});
      await reread();
      await page.waitForFunction(() => document.querySelector('#github-repositories').textContent.includes('No repository is in use'));
      assert.equal(await card.locator('.settings-status').textContent(), 'Connected as synthetic-owner');
      // An older worker (no can_accept) calls one lost repository access_changed: the banner and Accept still work.
      github = status('access_changed', {missing: ['synthetic-owner/old'], working: ['synthetic-owner/house', 'synthetic-owner/old']});
      await reread();
      await page.waitForFunction(() => document.querySelector('#github-repositories').textContent.includes('no longer reached'));
      assert.match(await page.locator('#github-repositories').textContent(), /synthetic-owner\/old · no longer reached/);
      assert.equal(await page.locator('#github-repositories .github-missing').count(), 1);
      assert.equal(await page.locator('#github-banner').isHidden(), false);
      await page.locator('#github-accept').click();
      await page.locator('#github-accept').waitFor({state: 'hidden'});
      assert.equal(await page.locator('#github-banner').isHidden(), true);
      // Less than the minimum cannot be accepted from the page. Reason, Access and Last check say the same sentence.
      for (const [code, words] of REASONS) {
        github = status('access_changed', {permission_problem: code,
          last_check: {at: '2026-11-16T13:00:00Z', state: 'access_changed', reason: code}});
        await reread();
        const reason = (await page.locator('#github-status').textContent()).split('Reason: ')[1] || '';
        const details = await page.locator('#github-details').textContent();
        assert.match(reason, words, `${code}: Reason`);
        assert.equal(details.split(words).length, 3, `${code}: Access and Last check: ${details}`);
        if (!words.test(code)) assert.ok(!(reason + details).includes(code), `${code}: the code does not show`);
        assert.equal(await page.locator('#github-accept').isHidden(), true, code);
      }

      // A failed new sign-in shows its reason while the old sign-in stays (Astro F2).
      for (const state of ['expired', 'revoked', 'near_expiry']) {
        github = status(state, {flow: {...idle, status: 'failed', error: 'The sign-in was refused on GitHub.'}});
        await reread();
        await page.waitForFunction(() => document.querySelector('#github-flow').textContent.includes('refused on GitHub'));
        assert.equal(await page.locator('#github-flow').textContent(),
          'The new GitHub sign-in failed. The sign-in was refused on GitHub. Your previous sign-in has not changed.');
      }
      // The recovery step fits the kind of sign-in: Sign in starts an App sign-in (Astro F4).
      github = status('expired', {kind: 'token'});
      await reread();
      await page.waitForFunction(() => document.querySelector('#github-status').textContent.includes('token expired'));
      assert.match(await page.locator('#github-status').textContent(), /Create a new token on GitHub, then choose Use a token instead/);
      assert.match(await page.locator('#github-banner-text').textContent(), /Use a token instead/);
      assert.equal(await page.locator('#github-add-repositories').isHidden(), true, 'a token has no Add repositories link');
      assert.equal(await page.locator('#github-flow').textContent(), '');
      github = status('revoked');
      await reread();
      await page.waitForFunction(() => document.querySelector('#github-status').textContent.includes('no longer accepts this sign-in'));
      assert.match(await page.locator('#github-status').textContent(), /Choose Sign in\./);
      github = status('near_expiry');
      await reread();
      await page.waitForFunction(() => document.querySelector('#github-status').textContent.startsWith('GitHub still works'));
      assert.equal(await page.locator('#github-banner').isHidden(), true);
      github = status('ok');
      await reread();
      await page.waitForFunction(() => document.querySelector('#github-headline').textContent === 'Connected and working');

      // Clone into /share/<repository> (the default folder name) and link existing folders, by buttons.
      await page.locator('#github-local summary').click();
      assert.equal(await page.locator('#github-clone-folder').inputValue(), 'house');
      // Opening the section reads the git folders on the box into Link's path suggestions.
      await page.waitForFunction(() => document.querySelectorAll('#github-link-paths option').length === 2);
      assert.equal(await page.locator('#github-link-path').getAttribute('list'), 'github-link-paths');
      assert.deepEqual(await page.evaluate(() => [...document.querySelectorAll('#github-link-paths option')]
        .map(option => [option.value, option.label])),
        [['/share/existing', 'existing · synthetic-owner/house (linked)'], ['/homeassistant', 'homeassistant · no GitHub origin']]);
      const readsBeforeLink = localReads;
      await page.locator('#github-clone').click();
      await page.waitForFunction(() => document.querySelector('#github-result').textContent === 'Cloned into /share/house.');
      assert.deepEqual(posts.at(-1), {name: 'repos/clone', body: {repository: 'synthetic-owner/house', folder: 'house'}});
      for (const path of ['/share/existing', '/homeassistant/existing']) {
        await page.locator('#github-link-path').fill(path);
        await page.locator('#github-link').click();
        await page.waitForFunction(text => document.querySelector('#github-result').textContent === text,
          `${path} now uses synthetic-owner/house as origin.`);
        assert.deepEqual(posts.at(-1), {name: 'repos/link', body: {repository: 'synthetic-owner/house', path}});
      }
      // Clone and each Link read the list again, so a new or relinked folder shows at once.
      for (let wait = 0; wait < 50 && localReads < readsBeforeLink + 3; wait++) await page.waitForTimeout(20);
      assert.equal(localReads, readsBeforeLink + 3, 'the local list is read again after Clone and after each Link');

      // Sign out: 409 while a task runs, then the honest revoke link.
      await page.locator('#github-disconnect').click();
      await page.waitForFunction(() => document.querySelector('#github-result').textContent.includes('running task'));
      await page.locator('#github-disconnect').click();
      await page.locator(`#github-result a[href="${REVOKE_APP}"]`).waitFor();
      assert.match(await page.locator('#github-result').textContent(), /forgets the sign-in on this box/);
      await page.waitForFunction(() => document.querySelector('#github-status').textContent === 'Not connected to GitHub.');

      // The token fallback: a refusal shows the reason; the field never keeps the token; the name may stay empty.
      await page.locator('#github-token summary').click();
      await page.locator('#github-token-value').fill('not-a-token');
      await page.locator('#github-token-save').click();
      await page.waitForFunction(() => document.querySelector('#github-result').textContent.includes('github_pat_'));
      assert.equal(await page.locator('#github-token-value').inputValue(), '');
      await page.locator('#github-token-value').fill(TOKEN);
      await page.locator('#github-token-save').click();
      await page.waitForFunction(() => document.querySelector('#github-result').textContent === 'Token accepted.');
      assert.equal(await page.locator('#github-token-value').inputValue(), '');
      assert.equal(posts.filter(p => p.name === 'token' && p.body.token === TOKEN).length, 1);
      await page.locator('#github-disconnect').click();
      await page.locator(`#github-result a[href="${REVOKE_TOKEN}"]`).waitFor();

      // Nothing secret is kept by the page or written to its console.
      const html = await page.content();
      assert.ok(!html.includes(TOKEN));
      const stored = await page.evaluate(() => JSON.stringify({...localStorage}) + JSON.stringify({...sessionStorage}));
      for (const secret of [CODE, TOKEN]) {
        assert.ok(!stored.includes(secret), 'browser storage');
        assert.ok(!consoleText.some(text => text.includes(secret)), 'console');
      }
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
      assert.deepEqual(errors, []);
      await page.close();
    }

    // A worker before 0.3 has no /github route: the card says so and shows no buttons.
    const page = await browser.newPage({viewport: {width: 1100, height: 844}});
    await page.route('**/github', route => route.fulfill({status: 404, body: 'Not Found'}));
    await page.goto('http://127.0.0.1:9137/preview/');
    await page.getByRole('button', {name: 'Open settings', exact: true}).click();
    await page.waitForFunction(() => document.querySelector('#github-status').textContent.includes('Not available in this version'));
    assert.equal(await page.locator('#github-connect').isHidden(), true);
    await page.close();
    console.log(`PASS: the GitHub steps for each worker status: ${STATUS_CASES.map(row => row.name).join('; ')}`);
    console.log('PASS: GitHub card: device code on the page, cancel, poll, Sign in and Sign out, accept, clone, link, ' +
      'Sign out with the revoke link, token fallback, no secret kept, older worker.');
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
