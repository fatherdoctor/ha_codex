// The sidebar's 5h and 7d rows and the plan line start at the left edge of the status dots, and the Settings cog is
// centered under the dots. Measured at a phone width and a PC width. The usage bars are empty until the first answer. A
// failed usage read clears the old figures, and its note says to wait only where waiting helps. Run with
// tests/web_fixture.py serving the page.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');

const signedIn = {status: 'authenticated', pending: false, codex_login: {status_ok: true, message: 'Signed in'}};

const good = (five, week) => ({status: 'ok', error: '', five_hour_percent: five, five_hour_reset: '19:20',
  weekly_percent: week, weekly_reset: '12:00 on 8 Oct'});
const failed = (category, reason) => ({status: 'unavailable', error: `Codex usage is unavailable. ${reason}`,
  rate_limits_error: reason, rate_limits_error_category: category, five_hour_percent: '', five_hour_reset: '',
  weekly_percent: '', weekly_reset: ''});
// Each failure: its name, the worker's usage (null: the status request itself fails), its reason, and whether to wait.
const FAILURES = [
  ['failed status request', null, /unavailable/i, true],
  ['generic failure', failed('unavailable', 'Codex usage could not be read.'), /could not be read/i, true],
  ['missing window', failed('missing_window', 'The usage read named no supported usage window.'), /no supported/i, true],
  ['rejected sign-in', failed('sign_in_rejected', 'Codex reported an expired or revoked sign-in. Sign in again.'),
    /sign in again/i, false],
  ['signed out', failed('signed_out', 'Codex is not signed in.'), /not signed in/i, false],
];

// A read deferred by a running task: its name, the weekly figure kept, and what the note says and does not say.
const DEFERRED = [
  ['deferred with figures', '37', /last known/i, /is read after/i],
  ['deferred without figures', '', /is read after the task/i, /last known/i],
];

/**
 * After a good read, each failure clears the figures and gives fitting guidance; the next good read replaces it. A
 * deferred read names a last known quota only when it has a figure.
 */
async function checkFailures(page, name) {
  let usage;
  await page.route('**/preview/status', async route => {
    if (!usage) return route.fulfill({status: 500, json: {ok: false, error: 'synthetic failure'}});
    const response = await route.fetch();
    return route.fulfill({response, json: {...await response.json(), codex_usage: usage}});
  });
  const read = async next => {
    usage = next;
    // A read of the page's own timer may be running; loadUsage would then not start another.
    await page.waitForFunction(() => !usageLoading);
    return page.evaluate(async () => {
      await loadUsage();
      const rows = ['usage-five-hour', 'usage-weekly'].map(id => document.getElementById(id));
      const bars = rows.map(row => document.getElementById(`${row.id}-bar`));
      const note = document.getElementById('usage-note');
      return {figures: rows.map(row => row.textContent), widths: bars.map(bar => parseFloat(bar.style.width)),
        titles: [...rows, ...bars.map(bar => bar.parentElement)].map(el => el.title),
        plan: document.getElementById('usage-plan').textContent, note: note.hidden ? '' : note.textContent};
    });
  };
  const checkGood = (shown, five, week, label) => {
    assert.ok(shown.figures[0].includes(five) && shown.figures[1].includes(week), `${label}: the figures show`);
    assert.ok(shown.titles.every(Boolean), `${label}: the reset titles show`);
    assert.equal(shown.note, '', `${label}: no note`);
  };
  for (const [failure, answer, reason, wait] of FAILURES) {
    const label = `${name}, ${failure}`;
    checkGood(await read(good('64', '37')), '64', '37', `${label}, before`);
    const shown = await read(answer);
    assert.ok(shown.figures.every(text => !/\d/.test(text)), `${label}: old figures are gone`);
    assert.deepEqual(shown.widths, [0, 0], `${label}: the bars are empty`);
    assert.ok(shown.titles.every(title => !title), `${label}: old reset titles are gone`);
    assert.doesNotMatch(shown.plan, /resets/i, `${label}: old resets leave the plan line`);
    assert.match(shown.note, reason, `${label}: the reason stays`);
    for (const part of [/automatic/i, /idle/i, /few minutes/i])
      assert.equal(part.test(shown.note), wait, `${label}: guidance ${part} in "${shown.note}"`);
    checkGood(await read(good('58', '31')), '58', '31', `${label}, after`);
  }
  for (const [deferred, week, says, saysNot] of DEFERRED) {
    const label = `${name}, ${deferred}`;
    const shown = await read({...good('', week), status: 'deferred', error: 'A Codex task is running.'});
    assert.equal(/\d/.test(shown.figures[1]), Boolean(week), `${label}: the weekly figure`);
    assert.match(shown.note, says, `${label}: the note`);
    assert.doesNotMatch(shown.note, saysNot, `${label}: the note of the other case`);
  }
}

/** Until the first status answer both bars are empty; then each is as long as its quota left, and only 0% reads low. */
async function checkFirstRead(browser, name, size) {
  const page = await browser.newPage({viewport: size});
  const errors = []; page.on('pageerror', e => errors.push(e.message));
  let release, asked;
  const held = new Promise(resolve => { release = resolve; });
  const waiting = new Promise(resolve => { asked = resolve; });
  await page.route('**/auth/status', r => r.fulfill({json: {ok: true, auth: signedIn}}));
  await page.route('**/preview/status', async route => {
    asked();
    await held;
    const response = await route.fetch();
    return route.fulfill({response, json: {...await response.json(), codex_usage: good('0', '60')}});
  });
  const measure = () => page.evaluate(async () => {
    const bars = ['usage-five-hour-bar', 'usage-weekly-bar'].map(id => document.getElementById(id));
    // The width moves to its new value; measure where it ends.
    await Promise.all(bars.flatMap(bar => bar.getAnimations()).map(move => move.finished));
    return bars.map(bar => {
      const track = bar.parentElement.getBoundingClientRect().width;
      return {track, share: bar.getBoundingClientRect().width / track, low: bar.parentElement.classList.contains('low')};
    });
  });
  const check = (bars, shares, lows, label) => {
    assert.ok(bars.every(bar => bar.track > 0), `${label}: both tracks have a width`);
    bars.forEach((bar, i) => assert.ok(Math.abs(bar.share - shares[i]) <= 0.02,
      `${label}: bar ${i} fills ${bar.share} of its track, not ${shares[i]}`));
    assert.deepEqual(bars.map(bar => bar.low), lows, `${label}: the low indication`);
  };
  await page.goto('http://127.0.0.1:9137/preview/');
  await waiting;
  check(await measure(), [0, 0], [false, false], `${name}, before the first answer`);
  release();
  await page.waitForFunction(() => document.getElementById('usage-weekly').textContent.includes('60'));
  check(await measure(), [0, 0.6], [true, false], `${name}, after the first answer`);
  assert.deepEqual(errors, []);
  await page.close();
}

(async () => {
  const browser = await chromium.launch({headless: true});
  try {
    for (const [name, size] of [['phone', {width: 390, height: 844}], ['pc', {width: 1280, height: 800}]]) {
      await checkFirstRead(browser, name, size);
      const page = await browser.newPage({viewport: size});
      const errors = []; page.on('pageerror', e => errors.push(e.message));
      await page.route('**/auth/status', r => r.fulfill({json: {ok: true, auth: signedIn}}));
      await page.goto('http://127.0.0.1:9137/preview/');
      await page.waitForFunction(() => document.getElementById('codex-status-row').dataset.state === 'ready');
      const edges = await page.evaluate(() => {
        const rect = el => el.getBoundingClientRect();
        // A hidden row has no box to align.
        const dots = [...document.querySelectorAll('.foot-row .status-dot')].filter(el => el.checkVisibility())
          .map(el => rect(el));
        const cog = rect(document.querySelector('#settings-button .mdi-icon'));
        const left = id => {
          const box = rect(document.getElementById(id));
          const pad = parseFloat(getComputedStyle(document.getElementById(id)).paddingLeft);
          return box.left + pad;
        };
        return {
          dotLefts: dots.map(d => d.left), dotCenter: dots[0].left + dots[0].width / 2,
          cogCenter: cog.left + cog.width / 2, usage: left('usage'), plan: left('usage-plan'),
        };
      });
      assert.equal(edges.dotLefts.length, 3, `${name}: three status dots, with the row of Remote`);
      for (const d of edges.dotLefts) assert.ok(Math.abs(d - edges.dotLefts[0]) <= 1, `${name}: dots share one left edge`);
      assert.ok(Math.abs(edges.usage - edges.dotLefts[0]) <= 1, `${name}: 5h and 7d start at the dots' left edge`);
      assert.ok(Math.abs(edges.plan - edges.dotLefts[0]) <= 1, `${name}: plan line starts at the dots' left edge`);
      assert.ok(Math.abs(edges.cogCenter - edges.dotCenter) <= 1, `${name}: the cog is centered under the dots`);
      await checkFailures(page, name);
      assert.deepEqual(errors, []);
      await page.close();
    }
    console.log('PASS usage align: usage rows and plan line start at the status dots; the cog is centered under them; '
      + 'the bars are empty until the first answer; a failed usage read clears the figures and says when to look again');
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exit(1); });
