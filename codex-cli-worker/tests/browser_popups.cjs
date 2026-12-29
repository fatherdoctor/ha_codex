// Pop-ups on the chat page, against web_fixture.py (synthetic chats only), at a phone and a PC width.
// 1. The mode and model panels open right above their buttons on a PC; on a phone they are sheets at the bottom
//    edge, above an open keyboard, with a dark layer behind them.
// 2. Escape and a press outside close them, and the focus is on their button. Full access that is locked stays locked.
// 3. Model, level and Fast change in one opening of the model panel, for this chat only.
// 4. A press on the dim area behind a dialog closes it, unless a field in it was changed (then it stays open).
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const base = 'http://127.0.0.1:9137/preview/';
// Each screen changes the settings of its own chat.
const SCREENS = [
  {width: 390, height: 844, chat: 'preview-05'},
  {width: 1280, height: 900, chat: 'preview-07'},
];
const OTHER_CHAT = 'preview-06';
const PANELS = [
  {button: '#permission-button', panel: '#permissions-dialog', width: 430},
  {button: '#picker-button', panel: '#model-popover', width: 360},
];
/** The settings the worker has saved for a chat. */
const savedSettings = (page, id) => page.evaluate(async task => (await api(`tasks/${task}`)).task.chat_settings || null, id);
/** Wait until a choice in the model panel is saved. */
const saved = page => page.waitForFunction(() => !document.getElementById('picker-button').disabled);

(async () => {
  const browser = await chromium.launch({headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  try {
    for (const {width, height, chat} of SCREENS) {
      const phone = width <= 700;
      const page = await browser.newPage({viewport: {width, height}});
      const errors = [];
      page.on('pageerror', e => errors.push(e.message));
      // One model gets a description, as a worker that passes on Codex's own would send it.
      await page.route('**/chat-options', async route => {
        const response = await route.fetch();
        const catalog = await response.json();
        catalog.models[0].description = 'An invented description.';
        await route.fulfill({response, json: catalog});
      });
      await page.goto(base);
      await page.locator('.chat-row').first().waitFor();
      await saved(page);
      const label = `width ${width}`;
      const isOpen = id => page.evaluate(i => document.getElementById(i).open, id);
      const isShown = id => page.evaluate(i => !document.getElementById(i).hidden, id);
      const blank = {x: width - 4, y: 4};

      const focused = () => page.evaluate(() => `#${document.activeElement.id}`);

      // 1 and 2. The two panels: their place, and the ways to close them.
      for (const {button, panel, width: panelWidth} of PANELS) {
        const name = `${label} ${panel}`;
        await page.locator(button).click();
        await page.locator(panel).waitFor();
        const anchor = await page.locator(button).boundingBox();
        const box = await page.locator(panel).boundingBox();
        assert.equal(await page.locator('#sheet-scrim').isVisible(), phone, `${name}: a dark layer on a phone only`);
        if (phone) {
          assert.ok(Math.abs(box.x) <= 1 && Math.abs(box.width - width) <= 1, `${name}: full width`);
          assert.ok(Math.abs(box.y + box.height - height) <= 1 && box.y >= 0, `${name}: at the bottom edge`);
          // The page as keyboard.js marks it while a keyboard covers all but the top 420 px.
          await page.evaluate(() => {
            document.documentElement.style.setProperty('--visible-height', '420px');
            document.documentElement.dataset.keyboard = 'open';
          });
          const above = await page.locator(panel).boundingBox();
          assert.ok(above.y >= 0 && above.y + above.height <= 421, `${name}: fits above the keyboard`);
          await page.evaluate(() => {
            document.documentElement.style.removeProperty('--visible-height');
            delete document.documentElement.dataset.keyboard;
          });
        } else {
          const gap = anchor.y - (box.y + box.height);
          assert.ok(gap >= -1 && gap <= 30, `${name}: right above its button (${gap} px)`);
          assert.equal(Math.round(box.width), panelWidth, `${name}: its width`);
          assert.ok(box.x >= 0 && box.y >= 0 && box.x + box.width <= width, `${name}: inside the viewport`);
        }
        await page.mouse.click(blank.x, blank.y);
        await page.locator(panel).waitFor({state: 'hidden'});
        assert.equal(await focused(), button, `${name}: a press outside returns the focus`);
        await page.locator(button).click();
        await page.keyboard.press('Escape');
        await page.locator(panel).waitFor({state: 'hidden'});
        assert.equal(await focused(), button, `${name}: Escape returns the focus`);
        // On a phone the dark layer covers the button.
        if (!phone) {
          await page.locator(button).click();
          await page.locator(button).click();
          assert.equal(await page.locator(panel).isVisible(), false, `${name}: the button toggles it`);
        }
      }

      await page.locator('#permission-button').click();
      const mode = await page.locator('#permission-button').getAttribute('aria-label');
      assert.equal(await page.locator('[data-mode="full-access"]').isDisabled(), true, `${label}: Full access is locked`);
      await page.locator('[data-mode="full-access"]').click({force: true});
      assert.equal(await page.locator('#permission-button').getAttribute('aria-label'), mode, `${label}: the mode stays`);
      await page.keyboard.press('Escape');

      await page.locator('#attach').click();
      assert.equal(await isShown('plus-menu'), true, `${label}: add menu opens`);
      await page.mouse.click(blank.x, blank.y);
      assert.equal(await isShown('plus-menu'), false, `${label}: outside press closes the add menu`);

      // 3. Model, level and Fast in one opening of the panel. The chat's row can be in the closed drawer.
      await page.evaluate(id => document.querySelector(`.row-main[data-task-id="${id}"]`).click(), chat);
      await page.waitForFunction(id => state.id === id && !state.loading, chat);
      await saved(page);
      const otherBefore = await savedSettings(page, OTHER_CHAT);
      await page.locator('#picker-button').click();
      const help = page.locator('.model-option-help');
      assert.equal(await help.count(), 1, `${label}: a help line only for the model with a description`);
      assert.equal(await help.isVisible(), !phone, `${label}: no help lines on a phone`);
      for (const [what, change, expected] of [
        ['the model', () => page.locator('[data-model="gpt-6-astra"]').click(),
          {model: 'gpt-6-astra', reasoning_effort: null, fast: null}],
        ['the level', () => page.locator('#effort-slider').press('End'),
          {model: 'gpt-6-astra', reasoning_effort: 'ultra', fast: null}],
        ['Fast', () => page.locator('#effort-fast').click(),
          {model: 'gpt-6-astra', reasoning_effort: 'ultra', fast: true}],
        // GPT-6 Luna has no Ultra, so the level goes back to its default.
        ['a model without the level', () => page.locator('[data-model="gpt-6-luna"]').click(),
          {model: 'gpt-6-luna', reasoning_effort: null, fast: true}],
      ]) {
        await change();
        await saved(page);
        assert.deepEqual(await savedSettings(page, chat), expected, `${label}: ${what} is saved`);
        assert.equal(await isShown('model-popover'), true, `${label}: the panel stays open after ${what}`);
      }
      assert.equal(await page.locator('#effort-slider').getAttribute('max'), '4', `${label}: the slider has the model's levels`);
      assert.deepEqual(await savedSettings(page, OTHER_CHAT), otherBefore, `${label}: another chat keeps its settings`);
      await page.keyboard.press('Escape');

      // 4. Dialogs: the dim area closes; a changed field keeps the dialog open.
      await page.evaluate(() => document.getElementById('settings-button').click());
      assert.equal(await isOpen('settings'), true, `${label}: settings opens`);
      await page.mouse.click(3, 3);
      assert.equal(await isOpen('settings'), false, `${label}: a press on the dim area closes settings`);
      await page.evaluate(() => document.getElementById('settings-button').click());
      await page.mouse.click(width / 2, 400);
      assert.equal(await isOpen('settings'), true, `${label}: a press inside settings keeps it open`);
      await page.keyboard.press('Escape');
      assert.equal(await isOpen('settings'), false, `${label}: Escape closes settings`);

      await page.evaluate(() => document.getElementById('rename-dialog').showModal());
      await page.locator('#rename-dialog input').first().fill('Typed words');
      await page.mouse.click(3, 3);
      assert.equal(await isOpen('rename-dialog'), true, `${label}: a changed field keeps the rename dialog open`);
      assert.equal(await page.locator('#rename-dialog input').first().inputValue(), 'Typed words', `${label}: the input is kept`);
      await page.evaluate(() => document.getElementById('rename-dialog').close());
      await page.evaluate(() => document.getElementById('delete-dialog').showModal());
      await page.mouse.click(3, 3);
      assert.equal(await isOpen('delete-dialog'), false, `${label}: a press on the dim area closes the delete dialog`);
      assert.deepEqual(errors, [], `${label}: no page errors`);
      await page.close();
    }

    // 5. The thinking time slider is 44 px high, with a finger and with a mouse, and overlaps nothing.
    for (const {device, width, height, touch, mobile, chat} of [
      {device: 'phone', width: 360, height: 780, touch: true, mobile: true, chat: 'preview-05'},
      {device: 'small phone', width: 320, height: 568, touch: true, mobile: true, chat: 'preview-05'},
      {device: 'tablet', width: 820, height: 1180, touch: true, mobile: false, chat: 'preview-07'},
      {device: 'desktop', width: 1280, height: 900, touch: false, mobile: false, chat: 'preview-07'},
    ]) {
      const context = await browser.newContext({viewport: {width, height}, hasTouch: touch, isMobile: mobile});
      const page = await context.newPage();
      await page.goto(base);
      await page.locator('.chat-row').first().waitFor();
      await saved(page);
      await page.evaluate(id => document.querySelector(`.row-main[data-task-id="${id}"]`).click(), chat);
      await page.waitForFunction(id => state.id === id && !state.loading, chat);
      await saved(page);
      await page.locator('#picker-button').click();
      const slider = page.locator('#effort-slider');
      await slider.scrollIntoViewIfNeeded();
      const box = await slider.boundingBox();
      assert.ok(box.height >= 44, `${device}: the slider is ${box.height} px high`);
      const above = await page.locator('label[for="effort-slider"]').boundingBox();
      const below = await page.locator('.effort-scale').boundingBox();
      assert.ok(above.y + above.height <= box.y + 0.5 && box.y + box.height <= below.y + 0.5, `${device}: no overlap`);
      await slider.press('Home');
      await saved(page);
      const pointer = touch ? page.touchscreen : page.mouse;
      await pointer[touch ? 'tap' : 'click'](box.x + box.width - 2, box.y + box.height / 2 - 20);
      assert.equal(await slider.inputValue(), await slider.getAttribute('max'), `${device}: a press above the bar`);
      await saved(page);

      // The last row comes into view, inside the panel and the screen.
      await page.locator('#effort-reset').scrollIntoViewIfNeeded();
      const panel = await page.locator('#model-popover').boundingBox();
      const last = await page.locator('#effort-reset').boundingBox();
      assert.ok(panel.y >= 0 && panel.y + panel.height <= height + 1, `${device}: the panel fits`);
      assert.ok(last.y >= panel.y && last.y + last.height <= panel.y + panel.height + 1, `${device}: the last row`);

      if (mobile) {
        // A low page, as with an open keyboard, so that the panel has to scroll.
        await page.evaluate(() => {
          document.documentElement.style.setProperty('--visible-height', '320px');
          document.documentElement.dataset.keyboard = 'open';
          document.getElementById('effort-slider').scrollIntoView({block: 'center'});
        });
        const scrolled = () => page.evaluate(() => document.getElementById('model-popover').scrollTop);
        const before = await scrolled();
        const start = await slider.boundingBox();
        const input = await context.newCDPSession(page);
        await input.send('Input.synthesizeScrollGesture', {
          x: Math.round(start.x + start.width / 2), y: Math.round(start.y + start.height / 2),
          yDistance: -80, gestureSourceType: 'touch',
        });
        await page.waitForFunction(top => document.getElementById('model-popover').scrollTop > top, before);
      }
      await context.close();
    }
  } finally {
    await browser.close();
  }
  console.log('pop-up checks passed');
})().catch(error => {
  console.error(error);
  process.exit(1);
});
