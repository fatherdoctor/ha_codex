// The GitHub card's words for the codes the worker keeps in its state: one map from a code to a sentence, and a
// code the map does not know shown as it is. Run with tests/web_fixture.py serving the page. Every code,
// account and repository here is synthetic.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');

const BASE = 'http://127.0.0.1:9137/preview/';
const idle = {status: 'idle', user_code: '', verification_uri: '', expires_at: null, error: ''};

function status(state, extra = {}) {
  const connected = !['disconnected', 'connecting'].includes(state);
  return {
    state, kind: connected ? 'app' : null, account: connected ? {login: 'synthetic-owner'} : null,
    client_id_source: 'built_in',
    repositories: connected ? [{full_name: 'synthetic-owner/house', private: true, push: true, access: 'Read and write'}] : [],
    expected_repositories: connected ? ['synthetic-owner/house'] : [], missing: [], extra: [],
    working: connected ? ['synthetic-owner/house'] : [],
    permissions: connected ? {contents: 'write', metadata: 'read'} : null, permission_problem: null,
    expires_at: null, connected_at: connected ? '2026-11-16T12:00:00Z' : null,
    last_check: connected ? {at: '2026-11-16T13:00:00Z', state, reason: ''} : null, last_test: null,
    revoke_url: 'https://github.com/settings/apps/authorizations', add_repositories_url: '', flow: idle, ...extra,
  };
}

// One row per code: the code, and the sentence the card shows for it. A failed check shows the reason under
// Reason on the card and, in the details, under Access and Last check. "unreachable" is its own row below:
// the card's own sentence stands there, and the details carry the sentence.
const WORDS = [
  ['read only', 'This sign-in is read only and cannot change a repository'],
  ['no Contents access', 'GitHub gave the sign-in no access to Contents; change it on GitHub'],
  ['no Metadata read', 'GitHub gave the sign-in no read of Metadata; change it on GitHub'],
  ['no repo scope', 'The token has no repo scope; add it on GitHub'],
  ['the App is not installed on any repository', 'The App is not installed on any repository; install it on GitHub'],
  ['no repository is reached', 'GitHub shared no repository with the sign-in; choose one on GitHub'],
  ['repositories removed', 'A repository in use is no longer reached by this sign-in'],
];

(async () => {
  const browser = await chromium.launch({headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 390, height: 844}});
    const errors = []; page.on('pageerror', e => errors.push(e.message));
    let github = status('disconnected');
    await page.route('**/github', route => route.fulfill({json: {ok: true, github}}));
    await page.goto(BASE);
    await page.waitForFunction(() => typeof openAccountItem === 'function');
    await page.evaluate(() => openAccountItem('github-section'));
    const reread = () => page.evaluate(() => loadGithub());
    const shown = () => page.evaluate(() => ({
      status: document.querySelector('#github-status').textContent,
      details: document.querySelector('#github-details').textContent,
    }));

    for (const [code, sentence] of WORDS) {
      github = status('failed', {permission_problem: code,
        last_check: {at: '2026-11-16T13:00:00Z', state: 'failed', reason: code}});
      await reread();
      const seen = await shown();
      assert.ok(seen.status.includes(sentence), `${code}: Reason shows the sentence, got "${seen.status}"`);
      assert.ok(seen.details.includes(sentence), `${code}: Access and Last check show the sentence`);
      if (code === 'read only')
        assert.ok(seen.details.includes('read only'), `${code}: the details still say read only`);
    }

    // "unreachable" is a code too: the card keeps its own sentence for Reason, and the details show the sentence.
    github = status('ok', {last_check: {at: '2026-11-16T13:00:00Z', state: 'ok', reason: 'unreachable'}});
    await reread();
    let seen = await shown();
    assert.ok(seen.status.includes('The last test did not reach GitHub.'),
      `unreachable: the card's own sentence, got "${seen.status}"`);
    assert.ok(seen.details.includes('The last check did not reach GitHub'), 'unreachable: Last check shows the sentence');

    // One repository in use turned read only while the sign-in still works: the words are about that repository.
    github = status('ok', {last_check: {at: '2026-11-16T13:00:00Z', state: 'ok', reason: 'read only'}});
    await reread();
    seen = await shown();
    assert.ok(seen.details.includes('A repository in use is now read only'), 'a lost repository: Last check names it so');
    assert.ok(!seen.details.includes('This sign-in is read only'), 'a lost repository: the sign-in still writes');

    // A code the map does not know shows as it is, so a newer worker's words reach the card unchanged.
    github = status('failed', {last_check: {at: '2026-11-16T13:00:00Z', state: 'failed', reason: 'a code from a newer worker'}});
    await reread();
    seen = await shown();
    assert.ok(seen.status.includes('Reason: a code from a newer worker.'),
      `an unknown code shows as it is, got "${seen.status}"`);

    assert.deepEqual(errors, [], 'no page error');
    await page.close();
    console.log(`PASS: the GitHub card's words for each code in the worker's state: ${WORDS.map(([code]) => code).join('; ')}`);
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
