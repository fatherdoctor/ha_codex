// Core-access blocked banner against web_fixture.py, phone and desktop: banned shows both texts with the
// address inside the window, restart_needed shows its text, and clear hides the banner.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const base = 'http://127.0.0.1:9137/preview/';

const BLOCKED_MESSAGE =
  'Home Assistant has blocked this app after too many failed sign-ins. ' +
  'The Home Assistant tools still work. Commands that call Home Assistant directly do not.';

async function open(context, coreAccess) {
 const page = await context.newPage();
 const errors = []; page.on('pageerror', e => errors.push(e.message));
 await page.route('**/preview/status', async route => {
  const response = await route.fetch();
  const body = await response.json();
  body.core_access = coreAccess;
  await route.fulfill({response, json: body});
 });
 const statusDone = page.waitForResponse(r => new URL(r.url()).pathname === '/preview/status');
 await page.goto(base);
 await page.locator('.chat-row').first().waitFor();
 await statusDone;
 await page.waitForFunction(() => document.getElementById('usage-note').textContent !== 'Loading quota…');
 return {page, errors};
}

(async () => {
 const browser = await chromium.launch({headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
 try {
  const banned = {
   state: 'banned',
   message: BLOCKED_MESSAGE,
   steps: "To lift the block, remove the entry for 192.0.2.10 from ip_bans.yaml in Home Assistant's configuration folder, then restart Home Assistant.",
   address: '192.0.2.10',
   since: '2026-12-23T00:00:00+00:00',
  };
  const restartNeeded = {
   state: 'restart_needed',
   message: BLOCKED_MESSAGE,
   steps: 'The entry is gone from the block list. Restart Home Assistant to lift the block.',
   address: '192.0.2.10',
   since: '2026-12-23T00:00:00+00:00',
  };
  const clear = {state: 'clear', message: '', steps: '', address: null, since: null};

  for (const width of [1280, 390]) {
   const context = await browser.newContext({viewport: {width, height: 900}});

   let {page, errors} = await open(context, banned);
   await page.locator('#core-access-banner').waitFor();
   assert.equal(await page.locator('#core-access-banner').getAttribute('role'), 'alert');
   assert.equal(await page.locator('#core-access-message').textContent(), banned.message);
   assert.equal(await page.locator('#core-access-steps').textContent(), banned.steps);
   assert.equal(await page.locator('#core-access-banner button').count(), 0, `${width}: no Dismiss button`);
   const box = await page.locator('#core-access-banner').boundingBox();
   assert.ok(box.x >= 0 && box.x + box.width <= width, `${width}: #core-access-banner stays inside the window`);
   assert.deepEqual(errors, []);
   await page.close();

   ({page, errors} = await open(context, restartNeeded));
   await page.locator('#core-access-banner').waitFor();
   assert.equal(await page.locator('#core-access-message').textContent(), restartNeeded.message);
   assert.equal(await page.locator('#core-access-steps').textContent(), restartNeeded.steps);
   const restartBox = await page.locator('#core-access-banner').boundingBox();
   assert.ok(restartBox.x >= 0 && restartBox.x + restartBox.width <= width, `${width}: restart banner inside window`);
   assert.deepEqual(errors, []);
   await page.close();

   ({page, errors} = await open(context, clear));
   assert.equal(await page.locator('#core-access-banner').isHidden(), true, `${width}: clear hides banner`);
   assert.deepEqual(errors, []);
   await page.close();

   await context.close();
  }
  console.log('browser_core_access PASS');
 } finally {
  await browser.close();
 }
})().catch(error => { console.error(error); process.exit(1); });
