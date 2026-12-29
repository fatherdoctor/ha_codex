// Remote Control is back after its pause (the file keeps its name, since a workflow starts it by that name): the fixture's
// real worker no longer marks the page. The Remote row, the ChatGPT app pairing part of Settings and the remote
// connection window are there, with names that a screen reader can say. Phone and desktop width. Nothing of Remote
// Control is mocked: the fixture's worker has it off.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
(async () => {
  const browser = await chromium.launch({headless: true});
  try {
    for (const width of [390, 1280]) {
      const page = await browser.newPage({viewport: {width, height: 844}});
      const errors = [];
      page.on('pageerror', error => errors.push(error.message));
      // The fixture has no Supervisor; without this address the configuration row shows another line.
      await page.route('**/addon-configuration', route =>
        route.fulfill({json: {ok: true, url: '/config/app/fixture/config'}}));
      const fits = async part => assert.equal(
        await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, `${part} at ${width}px`);
      await page.goto('http://127.0.0.1:9137/preview/');
      assert.equal(await page.evaluate(() => document.documentElement.hasAttribute('data-remote-paused')), false);

      // The Remote row at the foot of the side bar.
      const conversations = page.getByRole('button', {name: 'Open conversations', exact: true});
      if (await conversations.isVisible()) await conversations.click();
      const row = page.getByRole('button', {name: 'Remote · Off', exact: true});
      await row.waitFor({state: 'visible'});
      assert.equal(await row.getAttribute('id'), 'remote-status-row');
      await fits('Remote row');

      // Its part in Settings, and the configuration row that names it.
      await page.getByRole('button', {name: 'Open settings', exact: true}).click();
      const accounts = page.locator('#accounts-section > h3 .settings-toggle');
      if (await accounts.getAttribute('aria-expanded') !== 'true') await accounts.click();
      const pairing = page.getByRole('region', {name: /ChatGPT app pairing/});
      await pairing.waitFor({state: 'visible'});
      await page.waitForFunction(() =>
        document.querySelector('#app-pairing-section .settings-status').textContent === 'Off');
      await page.waitForFunction(() => /the remote control name/.test(
        document.querySelector('#addon-configuration-description').textContent));
      const toggle = pairing.locator('.settings-toggle');
      if (await toggle.getAttribute('aria-expanded') !== 'true') await toggle.click();
      assert.match(await page.locator('#app-pairing-status').innerText(), /^Off\. /);
      await fits('pairing part');

      // The window, from the pairing part.
      await pairing.getByRole('button', {name: 'Manage remote connection', exact: true}).click();
      const dialog = page.getByRole('dialog', {name: 'Remote connection · Off', exact: true});
      await dialog.waitFor({state: 'visible'});
      assert.equal(await dialog.getByRole('button', {name: 'Turn on', exact: true}).isVisible(), true);
      assert.equal(await dialog.getByRole('button', {name: 'Turn off', exact: true}).isVisible(), false);
      assert.equal(await dialog.getByRole('textbox', {name: 'Name in the ChatGPT app', exact: true}).isVisible(), true);
      assert.equal(await dialog.evaluate(element => element.scrollWidth <= element.clientWidth), true, 'window');
      await fits('window');
      await dialog.getByRole('button', {name: 'Close remote connection', exact: true}).click();
      await dialog.waitFor({state: 'hidden'});
      assert.deepEqual(errors, []);
      await page.close();
    }
    console.log('PASS: Remote Control shown: the Remote row, the pairing part and the remote connection window, phone and desktop.');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
