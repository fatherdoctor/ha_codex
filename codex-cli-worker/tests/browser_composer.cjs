// The message box at the bottom of the chat, on a phone and a desktop, in light and dark. Run with
// tests/web_fixture.py serving the page; every chat in the fixture is synthetic.
// 1. No hint line sits under the box ("Continue this conversation with its saved context." is gone).
// 2. The permissions button's chevron is an icon centered on its label, as on the reasoning-level button.
// 3. The send button's arrow is an icon centered in its circle, not a text glyph on the font's baseline.
// 4. On a phone at the middle text size, the row under the box and the hint in it cut no text.
// 5. While a chat works, its next message can be written and sent, and Stop stands beside the running answer.
// 6. A paste with text is left to the browser; a paste without text attaches its picture.
// Screenshots go to COMPOSER_SHOTS (default: a folder in the system temporary directory).
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {chromium} = require('playwright');

const base = 'http://127.0.0.1:9137/preview/';
const SHOTS = process.env.COMPOSER_SHOTS || path.join(os.tmpdir(), 'codex-composer-qa');
// Home Assistant's own arrow-up icon path (@mdi/js 7.4.47).
const MDI_ARROW_UP = 'M13,20H11V8L5.5,13.5L4.08,12.08L12,4.16L19.92,12.08L18.5,13.5L13,8V20Z';
// Half a pixel of rounding either way is allowed when two centers are compared.
const TOLERANCE = 1;

/** The vertical and horizontal center of an element, from its layout box. */
async function center(page, selector) {
  const box = await page.locator(selector).boundingBox();
  assert.ok(box, `${selector} has a layout box`);
  return {x: box.x + box.width / 2, y: box.y + box.height / 2};
}

/** Check the composer of the chat that is open now. */
async function checkComposer(page, label) {
  assert.equal(await page.locator('#compose-hint').count(), 0, `${label}: the hint line is gone`);
  const below = await page.locator('main').innerText();
  assert.ok(!below.includes('Continue this conversation'), `${label}: no "Continue this conversation" text`);
  assert.ok(!below.includes('A new chat starts a separate conversation'), `${label}: no new-chat hint`);

  const pill = page.locator('#permission-button');
  assert.equal(await pill.locator('svg.picker-chevron').count(), 1, `${label}: the pill has the chevron icon`);
  assert.ok(!(await pill.textContent()).includes('⌄'), `${label}: no text caret in the pill`);
  const labelCenter = await center(page, '#permission-label');
  const chevronCenter = await center(page, '#permission-button svg.picker-chevron');
  assert.ok(Math.abs(labelCenter.y - chevronCenter.y) <= TOLERANCE,
    `${label}: chevron centered on the label (${labelCenter.y} vs ${chevronCenter.y})`);
  assert.ok(chevronCenter.x > labelCenter.x, `${label}: chevron after the label`);

  // The plus is an icon centered on both axes in a round button.
  assert.equal((await page.locator('#attach').innerText()).trim(), '', `${label}: the attach button holds no text glyph`);
  const attachBox = await page.locator('#attach').boundingBox();
  assert.ok(Math.abs(attachBox.width - attachBox.height) <= 1, `${label}: the attach button is round (${attachBox.width} x ${attachBox.height})`);
  const attachCenter = await center(page, '#attach');
  const plusCenter = await center(page, '#attach svg');
  assert.ok(Math.abs(attachCenter.x - plusCenter.x) <= TOLERANCE && Math.abs(attachCenter.y - plusCenter.y) <= TOLERANCE,
    `${label}: plus centered in the attach button`);

  // The New chat icon is about 20 px, not the 142 px an unsized SVG fills on a desktop.
  const newChatIcon = await page.locator('#new-chat svg').boundingBox();
  assert.ok(newChatIcon && Math.abs(newChatIcon.width - 20) <= 2 && Math.abs(newChatIcon.height - 20) <= 2,
    `${label}: the New chat icon is about 20 px (${newChatIcon && newChatIcon.width} x ${newChatIcon && newChatIcon.height})`);

  const send = page.locator('#send');
  if (await send.isVisible()) {
    assert.equal((await send.innerText()).trim(), '', `${label}: the send button holds no text glyph`);
    const icon = await page.evaluate(() => getComputedStyle(document.querySelector('#send .mdi-arrow-up')).maskImage
      || getComputedStyle(document.querySelector('#send .mdi-arrow-up')).webkitMaskImage);
    assert.ok(decodeURIComponent(icon).includes(MDI_ARROW_UP), `${label}: the send arrow is the arrow-up icon`);
    const buttonCenter = await center(page, '#send');
    const arrowCenter = await center(page, '#send .mdi-arrow-up');
    assert.ok(Math.abs(buttonCenter.x - arrowCenter.x) <= TOLERANCE && Math.abs(buttonCenter.y - arrowCenter.y) <= TOLERANCE,
      `${label}: arrow centered in the send button`);
    // The pill and the send button share one middle line in the bottom row.
    const sendCenter = buttonCenter.y;
    const pillCenter = (await center(page, '#permission-button')).y;
    assert.ok(Math.abs(sendCenter - pillCenter) <= 2, `${label}: pill and send button on one line`);
  }
}

/** The parts of the row under the message box that are wider than their place, and the hint when it does not fit. */
function cutText(page) {
  return page.evaluate(() => {
    const row = ['.compose-tools', '#permission-button', '#permission-label', '#chat-picker', '#picker-button',
      '.picker-text', '#picker-model', '#effort-label'];
    const cut = row.filter(selector => {
      const part = document.querySelector(selector);
      return part.scrollWidth > part.clientWidth;
    });
    const box = document.getElementById('message');
    const style = getComputedStyle(box);
    const pen = document.createElement('canvas').getContext('2d');
    pen.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
    const room = box.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
    if (pen.measureText(box.placeholder).width > room) cut.push('#message placeholder');
    return cut;
  });
}

/** Check a touch phone at one text size, with the usual choices and with long ones. */
async function checkWholeWords(browser, theme, width, size) {
  const context = await browser.newContext({viewport: {width, height: 844}, colorScheme: theme, hasTouch: true, isMobile: true});
  await context.addInitScript(value => localStorage.setItem('codex-text-size', value), size);
  const page = await context.newPage();
  await page.goto(base);
  await page.waitForFunction(() => !document.getElementById('picker-button').disabled);
  for (const [mode, settings] of [
    ['default', {model: null, reasoning_effort: null, fast: null}],
    ['auto-review', {model: 'gpt-6.3-astra', reasoning_effort: 'xhigh', fast: true}],
  ]) {
    await page.evaluate(([mode, settings]) => {
      state.permissionModes.set(state.id, mode);
      state.chatSettings.set(state.id, settings);
      controls();
    }, [mode, settings]);
    assert.deepEqual(await cutText(page), [], `${theme} phone of ${width} px, ${size}, ${mode}: cut text`);
    await page.locator('#composer').screenshot({path: path.join(SHOTS, `composer-words-${mode}-${theme}-${width}.png`)});
  }
  await context.close();
}

const NEXT = 'Then list the invented garden lights.';
const DRAFT = 'And the invented hall lights.';

/** What the worker holds now: the open chat and the whole queue. */
function workerState(page) {
  return page.evaluate(async () => {
    const list = await (await fetch('tasks?summary=true&limit=1')).json();
    const {task} = await (await fetch(`tasks/${state.id}`)).json();
    return {task, queue: list.queue, active: list.active_task_id};
  });
}

/** Send the next message while the chat works, and return what the page sent to the worker. */
async function sendNext(page) {
  await page.locator('#message').fill(NEXT);
  const request = page.waitForRequest(item => /\/tasks\/[^/]+\/continue$/.test(item.url()));
  await page.getByRole('button', {name: 'Add message to queue', exact: true}).click();
  const sent = (await request).postDataJSON();
  await page.locator('#messages .message.user.queued').waitFor();
  return sent;
}

/** Press Stop and wait until the page shows the chat as stopped. */
async function stop(page) {
  await page.locator('#cancel').click();
  await page.waitForFunction(() => state.task?.status === 'cancelled' && !state.busy);
  assert.equal(await page.locator('#cancel').isHidden(), true);
  assert.equal(await page.locator('#send').isVisible(), true);
}

/** The waiting message is below the running answer, its choices are locked and Stop is still there. */
async function checkWaiting(page, label) {
  const [answer, waiting] = [await page.locator('#activity').boundingBox(),
    await page.locator('#messages .message.user.queued').boundingBox()];
  assert.ok(waiting.y >= answer.y + answer.height, `${label}: the message waits below the answer`);
  for (const id of ['#cancel', '#queued-edit-button', '#queued-remove'])
    assert.equal(await page.locator(id).isEnabled(), true, `${label}: ${id} can be used`);
  for (const id of ['#send', '#picker-button', '#permission-button'])
    assert.equal(await page.locator(id).isDisabled(), true, `${label}: ${id} is locked`);
}

// What is pressed while the chat works, and what must come of it. "after" runs once the held answer may end.
const WORKING_CASES = [
  {
    name: 'type and send',
    async press(page, label) {
      await sendNext(page);
      await checkWaiting(page, label);
    },
    after: page => page.locator('#messages').getByText(`Preview response: ${NEXT}`, {exact: true}).waitFor({timeout: 15000}),
  },
  {
    name: 'another model and mode, then send',
    async press(page, label) {
      const before = (await workerState(page)).task;
      const saved = [];
      page.on('request', item => { if (/\/tasks\/[^/]+\/settings$/.test(item.url())) saved.push(item.url()); });
      await page.locator('#picker-button').click();
      const model = await page.evaluate(() => [...document.querySelectorAll('.model-option[aria-pressed="false"]')]
        .map(row => row.dataset.model).find(id => id !== state.catalog.default_model));
      await page.locator(`.model-option[data-model="${model}"]`).click();
      await page.locator(`.model-option[data-model="${model}"][aria-pressed="true"]:enabled`).waitFor();
      await page.keyboard.press('Escape');
      await page.locator('#permission-button').click();
      await page.locator('[data-mode="read-only"]').click();
      await page.waitForFunction(() => document.getElementById('permission-button').getAttribute('aria-label') === 'Read only');
      const name = await page.locator('#picker-model').textContent();
      assert.ok((await page.locator('#notice').textContent()).includes(name), `${label}: a line names the next model`);
      const sent = await sendNext(page);
      assert.equal(sent.chat_settings.model, model, `${label}: the request has the model`);
      assert.equal(sent.permission_mode, 'read-only', `${label}: the request has the mode`);
      const {task} = await workerState(page);
      assert.deepEqual([task.chat_settings, task.permission_mode, task.turns.at(-1).execution_settings],
        [before.chat_settings, before.permission_mode, before.turns.at(-1).execution_settings], `${label}: the running turn is the same`);
      assert.deepEqual(saved, [], `${label}: nothing is saved on the working chat`);
    },
    after: page => page.locator('#messages').getByText(`Preview response: ${NEXT}`, {exact: true}).waitFor({timeout: 15000}),
  },
  {
    name: 'Stop with a waiting message and a draft',
    async press(page, label) {
      await sendNext(page);
      await page.locator('#message').fill(DRAFT);
      await stop(page);
      assert.equal(await page.locator('#message').inputValue(), `${NEXT}\n\n${DRAFT}`, `${label}: both texts are in the box`);
      assert.equal(await page.locator('#messages .queued').count(), 0, `${label}: nothing waits on the page`);
      assert.deepEqual((await workerState(page)).queue, [], `${label}: nothing waits in the worker`);
    },
  },
  {
    name: 'Stop with a waiting file',
    async press(page, label) {
      await page.locator('#document-input').setInputFiles({name: 'invented.txt', mimeType: 'text/plain',
        buffer: Buffer.from('An invented note.')});
      await page.locator('.pending-file:not(.preparing)').waitFor();
      await sendNext(page);
      await stop(page);
      assert.match(await page.locator('#error').textContent(), /files again/, `${label}: the files must be added again`);
    },
  },
  {
    name: 'Stop with nothing waiting',
    async press(page, label) {
      await page.locator('#message').fill(DRAFT);
      await stop(page);
      assert.equal(await page.locator('#message').inputValue(), DRAFT, `${label}: the draft stays`);
    },
  },
];

/**
 * Paste one clipboard into the message box with a synthetic paste event, and return whether the page left the
 * paste to the browser (true) or took it itself (false). The picture is a few bytes with a PNG signature; the
 * page need not decode it to attach it.
 */
async function pasteClipboard(page, {text, picture}) {
  return page.evaluate(({text, picture}) => {
    const data = new DataTransfer();
    if (text !== undefined) data.setData('text/plain', text);
    if (picture) data.items.add(new File([new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10])],
      'invented-shot.png', {type: 'image/png'}));
    return document.getElementById('message')
      .dispatchEvent(new ClipboardEvent('paste', {clipboardData: data, bubbles: true, cancelable: true}));
  }, {text, picture});
}

// What the message box does with a paste, one table for the like cases: "takesFiles" says whether the page
// attaches the picture itself; a paste the browser keeps pastes its text and takes nothing.
const PASTE_CASES = [
  {name: 'text and a picture', text: 'An invented note.', picture: true, takesFiles: false},
  {name: 'a picture only', text: undefined, picture: true, takesFiles: true},
];

/** Check the paste cases on one page: text on the clipboard wins, a picture without text is attached. */
async function checkPaste(browser) {
  const context = await browser.newContext({viewport: {width: 1280, height: 900}});
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto(base);
  await page.waitForFunction(() => !document.getElementById('picker-button').disabled);
  for (const item of PASTE_CASES) {
    const leftToBrowser = await pasteClipboard(page, item);
    assert.equal(leftToBrowser, !item.takesFiles,
      `${item.name}: the paste is ${item.takesFiles ? 'taken by the page' : 'left to the browser'}`);
    if (item.takesFiles) {
      await page.locator('#pending-files .pending-file:not(.preparing)').waitFor();
      assert.equal(await page.locator('#pending-files .pending-file').count(), 1,
        `${item.name}: the picture is attached`);
      await page.locator('#pending-files .pending-remove').click();
      assert.equal(await page.locator('#pending-files .pending-file').count(), 0,
        `${item.name}: the attached picture can be removed again`);
    } else {
      // Had the page taken the paste, its attachment would show within this wait.
      await page.waitForTimeout(300);
      assert.equal(await page.locator('#pending-files .pending-file').count(), 0,
        `${item.name}: the picture is left out`);
    }
  }
  assert.deepEqual(errors, [], 'paste: no page errors');
  await context.close();
}

/** Let the next new chat start in Ask for approval, whatever mode was picked before. */
async function askForApproval(page) {
  const response = await page.request.post(`${base}chat-options/new-chat`, {data: {permission_mode: 'default'}});
  assert.equal(response.ok(), true, 'the mode for new chats is set back');
}

/** Start a chat that works until it is released, press what the case says, and check the result. */
async function checkWorkingChat(browser, phone, {name, press, after}) {
  const label = `${phone ? 'phone' : 'desktop'}, ${name}`;
  const context = await browser.newContext(phone
    ? {viewport: {width: 390, height: 844}, hasTouch: true, isMobile: true}
    : {viewport: {width: 1280, height: 900}});
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  // An earlier case picked another mode, and a new chat starts on the mode picked last.
  await askForApproval(page);
  await page.goto(base);
  await page.waitForFunction(() => !document.getElementById('picker-button').disabled);
  await page.locator('#message').fill('Take your time and list the invented porch lights.');
  await page.locator('#send').click();
  // Stop is in the line of the running answer, at its right end.
  await page.locator('#activity #cancel').waitFor();
  const [line, button] = [await page.locator('#activity').boundingBox(), await page.locator('#cancel').boundingBox()];
  assert.ok(Math.abs(line.x + line.width - button.x - button.width) <= TOLERANCE, `${label}: Stop is at the right end`);
  const middle = await center(page, '#activity .activity-toggle');
  assert.ok(Math.abs(middle.y - button.y - button.height / 2) <= TOLERANCE, `${label}: Stop is on the line`);
  if (phone) assert.ok(button.width >= 44 && button.height >= 44, `${label}: Stop is a finger high`);
  await page.screenshot({path: path.join(SHOTS, `working-${phone ? 'phone' : 'desktop'}.png`)});

  await press(page, label);
  await page.evaluate(() => fetch('fixture/release', {method: 'POST'}));
  if (after) await after(page);
  // The next case needs a free worker.
  await page.waitForFunction(async () => (await (await fetch('tasks?summary=true&limit=1')).json()).active_task_id === null);
  assert.deepEqual(errors, [], `${label}: no page errors`);
  await context.close();
}

/** A mode chosen while the chat works also goes with an answer button, when the running answer ends with a question. */
async function checkModeOfChoice(browser) {
  const context = await browser.newContext({viewport: {width: 1280, height: 900}});
  const page = await context.newPage();
  await page.goto(base);
  await page.waitForFunction(() => !document.getElementById('picker-button').disabled);
  // The fixture plays this chat slowly, so there is time to choose before the question comes.
  await page.evaluate(() => selectChat('preview-00'));
  await page.locator('#message').fill('Ask me about the invented porch lights.');
  await page.locator('#send').click();
  await page.locator('#activity #cancel').waitFor();
  await page.locator('#permission-button').click();
  await page.locator('[data-mode="read-only"]').click();
  const choice = page.locator('#messages .choice:enabled').first();
  await choice.waitFor({timeout: 20000});
  const request = page.waitForRequest(item => /\/tasks\/[^/]+\/continue$/.test(item.url()));
  await choice.click();
  assert.equal((await request).postDataJSON().permission_mode, 'read-only', 'the answer button sends the mode chosen before');
  await page.waitForFunction(() => state.task?.status === 'completed' && !state.active);
  await askForApproval(page); // The checks that run after this one find the mode as it was.
  await context.close();
}

(async () => {
  fs.mkdirSync(SHOTS, {recursive: true});
  const browser = await chromium.launch({headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  try {
    for (const theme of ['light', 'dark'])
      for (const [width, size] of [[390, 'larger'], [390, 'largest'], [320, 'larger'], [320, 'largest']])
        await checkWholeWords(browser, theme, width, size);
    for (const phone of [true, false])
      for (const item of WORKING_CASES) await checkWorkingChat(browser, phone, item);
    await checkModeOfChoice(browser);
    await checkPaste(browser);
    for (const [width, height] of [[390, 844], [1280, 900]]) for (const theme of ['light', 'dark']) {
      const context = await browser.newContext({viewport: {width, height}, colorScheme: theme});
      const page = await context.newPage();
      const errors = [];
      page.on('pageerror', error => errors.push(error.message));
      await page.goto(base);
      await page.locator('.chat-row').first().waitFor();
      const label = `${theme} ${width}`;

      await checkComposer(page, `${label} new chat`);
      await page.locator('#message').fill('Synthetic draft');
      await checkComposer(page, `${label} new chat with a draft`);
      await page.locator('#composer').screenshot({path: path.join(SHOTS, `composer-new-${theme}-${width}.png`)});

      // An existing chat is where the old hint said "Continue this conversation with its saved context."
      if (width <= 700) await page.locator('#phone-history').click();
      await page.locator('.chat-row').first().click();
      await page.waitForFunction(() => document.body.dataset.newChat === 'false');
      await checkComposer(page, `${label} saved chat`);
      await page.locator('#composer').screenshot({path: path.join(SHOTS, `composer-chat-${theme}-${width}.png`)});

      assert.deepEqual(errors, [], `${label}: no page errors`);
      await context.close();
    }
  } finally {
    await browser.close();
  }
  console.log(`composer checks passed; screenshots in ${SHOTS}`);
})().catch(error => {
  console.error(error);
  process.exit(1);
});
