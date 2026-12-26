// The list of schedules says when a schedule waits because a daily limit is reached, not a next run in the past.
// Runs against the disposable web fixture (python codex-cli-worker/tests/web_fixture.py).
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
(async () => {
  const browser = await chromium.launch({headless:true});
  try {
    const page = await browser.newPage({viewport:{width:1100, height:844}});
    const errors = []; page.on('pageerror', (error) => errors.push(error.message));
    const base = {prompt:'Inspect sample.', mode:'default', model:null, chat_id:'', author:'owner', approved:true, enabled:true,
      revision:'one', spec:{kind:'interval', seconds:3600}, next_due:Date.now() / 1000 - 600, daily_limit:false};
    const cases = [
      ['Moss', {daily_limit:true}, 'Daily limit reached'],
      ['Kite', {}, 'Next run'],
      ['Pebble', {enabled:false}, 'Paused'],
    ];
    const schedules = cases.map(([name, changes]) => ({...base, id:name, name, ...changes}));
    await page.route('**/schedules**', (route) => {
      if (route.request().method() !== 'GET' || /assets\//.test(route.request().url())) return route.continue();
      return route.fulfill({json:{ok:true, timezone:'America/Chicago', schedules, runs:[]}});
    });
    await page.goto('http://127.0.0.1:9137/preview/');
    await page.waitForFunction(() => typeof state !== 'undefined' && document.querySelector('.chat-row'));
    await page.getByRole('button', {name:'Open settings', exact:true}).click();
    const toggle = page.locator('#scheduled-work .settings-toggle');
    if (await toggle.getAttribute('aria-expanded') === 'false') await toggle.click();
    for (const [name, , expected] of cases) {
      const row = page.locator('#schedule-list .schedule-row').filter({hasText:name});
      await row.waitFor();
      const text = await row.innerText();
      for (const [, , words] of cases) assert.equal(text.includes(words), words === expected, `${name}: ${words} in ${text}`);
    }
    assert.deepEqual(errors, []);
    console.log('browser_sched_limit: PASS');
  } finally {
    await browser.close();
  }
})().catch((error) => { console.error(error); process.exit(1); });
