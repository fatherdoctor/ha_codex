// Run against the fixture page with delayed worker delivery replies.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const {MockWorker, FOLLOW_UP} = require('./browser_parallel.cjs');

const cases = [
  {width: 390, height: 844, touch: false, state: 'refused'},
  {width: 390, height: 844, touch: true, state: 'unconfirmed'},
  {width: 1280, height: 900, touch: false, state: 'delivered to the running turn'},
  {width: 1280, height: 900, touch: true, state: 'delivered to the running turn'},
];

// A correction goes out with the buttons of the box: as a follow-up of an idle chat, by Queue and by Send now.
const CORRECTIONS = [
  {name: 'follow-up', working: [], button: '#send', marked: false}, // The mock adds no new exchange to mark.
  {name: 'Queue', working: ['chat-a'], button: '#send', marked: true},
  {name: 'Send now', working: ['chat-a'], button: '#steer-send', marked: true},
];
const DELIVERED = 'delivered to the running turn';

/** One way to send a correction: Cancel, a chat switch, a reload, a refusal, and then the accepted send. */
async function checkCorrection(browser, {name, working, button, marked}) {
  const page = await browser.newPage({viewport: {width: 1280, height: 900}});
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const worker = new MockWorker();
  worker.reset(working);
  worker.deliveries = [];
  const bodies = [];
  const send = worker.send.bind(worker);
  worker.send = (id, body) => {
    bodies.push(body);
    const answer = send(id, body);
    if (answer.status === 'in_queue') worker.queue.at(-1).corrects_turn_id = body.corrects_turn_id;
    return answer;
  };
  worker.deliver = (route, id, body) => {
    bodies.push(body);
    worker.deliveries.push({task_id: id, ...body, state: DELIVERED});
    return route.fulfill({json: {ok: true, ...body, state: DELIVERED}});
  };
  await page.route(/\/preview\/tasks(\?|\/)/, route => worker.answer(route));
  const loaded = id => page.waitForFunction(
    chat => state.catalog && state.task?.task_id === chat && !state.loading && !state.busy, id);
  const open = async id => {
    await page.evaluate(chat => selectChat(chat), id);
    await loaded(id);
  };
  const shows = async (text, correcting, when) => assert.deepEqual(
    [await page.locator('#message').inputValue(), await page.locator('#correction-line').isVisible()],
    [text, correcting], `${name}: ${when}`);
  const correct = page.locator('#messages').getByRole('button', {name: 'Edit this message', exact: true}).first();
  const [before, original, revised] = ['A text that was there', 'Message of chat-a', 'The corrected message'];

  await page.goto('http://127.0.0.1:9137/preview/');
  await page.waitForFunction(() => state.catalog && state.chats.length === 3);
  await open('chat-a');
  await page.locator('#message').fill(before);
  await correct.click();
  await shows(original, true, 'the box holds the text to correct');
  await page.locator('#correction-cancel').click();
  await shows(before, false, 'Cancel brings the earlier text back');

  await correct.click();
  await page.locator('#message').fill(revised);
  await open('chat-b');
  await shows('', false, 'another chat has no correction');
  await open('chat-a');
  await shows(revised, true, 'the correction is kept on a chat switch');
  await page.reload();
  await loaded('chat-a');
  await shows(revised, true, 'the correction is kept on a reload');

  await page.route(/\/preview\/tasks\/chat-a\/(continue|steer)$/, route => route.fulfill(
    {status: 409, json: {ok: false, error: 'The message is not in this chat.'}}), {times: 1});
  await page.locator(button).click();
  await page.locator('#error').filter({hasText: 'The message is not in this chat.'}).waitFor();
  await shows(revised, true, 'a refusal keeps the correction');
  assert.equal(bodies.length, 0, `${name}: nothing was accepted so far`);

  await page.locator(button).click();
  await page.waitForFunction(text => document.querySelector('#message').value === text &&
    document.querySelector('#correction-line').hidden, before);
  await shows(before, false, 'the earlier text is back after the send');
  assert.deepEqual(bodies.map(body => [body.message ?? body.text, body.corrects_turn_id]), [[revised, '0'.repeat(32)]],
    `${name}: one message names the one it corrects`);
  if (marked) await page.locator('#messages .correction-label').waitFor();

  // Only the plain message can be corrected: not the answer to its question, and not a slash command.
  await loaded('chat-a');
  assert.equal(await page.evaluate(() => {
    const turns = [
      {message: 'Turn on a lamp', status: 'waiting_for_input', question: 'Which lamp do you mean?'},
      {message: 'The porch lamp', status: 'completed', summary: 'Done'},
      {message: '/compact', command: 'compact', status: 'completed', summary: 'Done'},
    ].map((turn, index) => ({turn_id: String(index).repeat(32), ...turn}));
    state.task = {...state.task, status: 'completed', turns, queued_message: null};
    renderTask(true);
    return document.querySelectorAll('#messages .correct-button').length;
  }), 1, `${name}: messages that can be corrected`);
  assert.deepEqual(errors, [], `${name}: page errors`);
  await page.close();
}

(async () => {
  const browser = await chromium.launch({executablePath: process.env.BROWSER_EXECUTABLE});
  try {
    for (const item of CORRECTIONS) await checkCorrection(browser, item);
    for (const {width, height, touch, state: outcome} of cases) {
      const page = await browser.newPage({viewport: {width, height}, hasTouch: touch});
      page.setDefaultTimeout(8000);
      const errors = [];
      page.on('pageerror', error => errors.push(error.message));
      const worker = new MockWorker();
      worker.reset(['chat-a']);
      worker.deliveries = [];
      const replies = [];
      worker.deliver = async (route, id, body) => {
        const entry = worker.queue.find(item => item.queue_id === body.queue_id);
        const record = {task_id: id, ...body, text: body.text || entry.message, state: 'reserved'};
        worker.deliveries.push(record);
        if (entry) entry.steer = {state: 'reserved'};
        record.state = await new Promise(resolve => replies.push(resolve));
        if (entry && record.state === 'delivered to the running turn') worker.queue = [];
        else if (entry && record.state === 'unconfirmed') entry.steer = {state: record.state};
        else if (entry) delete entry.steer;
        await route.fulfill({json: {ok: true, ...record}});
      };
      await page.route(/\/preview\/tasks(\?|\/)/, route => worker.answer(route));
      await page.goto('http://127.0.0.1:9137/preview/');
      const open = async id => {
        const row = page.locator(`.row-main[data-task-id="${id}"]`).first();
        if (width <= 700) await page.locator('#phone-history').click();
        await row.click();
        if (width <= 700) await page.locator('#close-sidebar').click();
        await page.waitForFunction(chat => document.querySelector('#chat-title').textContent.includes(chat) &&
          !document.querySelector('#chat-status').textContent.includes('Loading'), id);
      };
      const activate = async button => {
        if (touch) {
          const size = await button.boundingBox();
          assert(size.width >= 44 && size.height >= 44, 'Send now has a touch-sized target');
          await button.tap();
        } else {
          await button.focus();
          await page.keyboard.press('Enter');
        }
      };
      const refresh = () => page.locator('#refresh').evaluate(button => button.click());
      const message = page.locator('#message');
      const composer = page.locator('#steer-send');
      const row = page.locator('#queued-steer');
      const stop = page.locator('#cancel');
      const disabled = async (button, help) => {
        assert(await button.isDisabled());
        assert(await page.locator(help).isVisible());
        assert((await page.locator(help).innerText()).trim());
      };

      await open('chat-a');
      // The edit button ends where the message above it ends, and a finger can hit it.
      const edit = await page.locator('#messages .correct-button').first().evaluate(button => {
        const box = button.getBoundingClientRect();
        return {height: box.height, off: box.right - button.previousElementSibling.getBoundingClientRect().right};
      });
      assert(Math.abs(edit.off) <= 8, `${width} touch=${touch}: the edit button ends ${edit.off} px off its message`);
      if (touch) assert(edit.height >= 44, `${width}: the edit button is ${edit.height} px high`);
      await composer.waitFor();
      await disabled(composer, '#steer-help');
      await message.fill('/compact');
      await disabled(composer, '#steer-help');
      await open('chat-b');
      await message.fill('Draft in the other chat');
      await open('chat-a');
      await message.fill('Add this detail');
      assert(await page.locator('#send').isEnabled(), 'Queue is available beside Send now');
      await activate(composer);
      await disabled(composer, '#steer-help');
      assert(await stop.isEnabled(), 'Delivery leaves Stop available');
      await open('chat-b');
      await page.waitForFunction(() => document.querySelector('#message').value === 'Draft in the other chat');
      assert.equal(replies.length, 1);
      const response = page.waitForResponse(result => result.url().endsWith('/steer'));
      replies.shift()(outcome);
      await response;
      assert.equal(await message.inputValue(), 'Draft in the other chat');
      await open('chat-a');
      await page.locator('.steer-state').waitFor();
      assert.equal(await message.inputValue(), outcome === 'refused' ? 'Add this detail' : '');
      assert.equal(worker.deliveries[0].task_id, 'chat-a');

      worker.enqueue({...FOLLOW_UP, prompt_attachments: [{kind: 'file'}]});
      await refresh();
      await row.waitFor();
      await disabled(row, '#queued-steer-help');
      worker.queue[0].prompt_attachments = [];
      await refresh();
      await page.waitForFunction(() => !document.querySelector('#queued-steer')?.disabled);
      await activate(row);
      await disabled(row, '#queued-steer-help');
      assert(await stop.isEnabled());
      await refresh();
      await page.locator('.exchange.queued[data-steer-state="reserved"] .queued-label').waitFor();
      replies.shift()(outcome);
      if (outcome === 'unconfirmed') {
        await page.locator('.exchange.queued[data-steer-state="unconfirmed"] .queued-label').waitFor();
        assert(await page.locator('#queued-move-box').isEnabled());
      } else if (outcome === 'refused') {
        await page.waitForFunction(() => document.querySelector('#queued-steer')?.disabled === false);
      } else {
        await page.locator('.exchange.queued').waitFor({state: 'detached'});
      }
      assert.equal(worker.deliveries[1].queue_id, 'entry-0');

      // An edit whose save fails after a chat switch goes to the draft of its own chat.
      worker.queue = [];
      worker.enqueue({...FOLLOW_UP});
      await refresh();
      await message.fill('');
      await page.waitForFunction(() => document.querySelector('#queued-edit-button')?.disabled === false);
      let failSave;
      const saveWaits = new Promise(resolve => { failSave = resolve; });
      await page.route(/\/preview\/queue\//, async route => {
        await saveWaits;
        await route.fulfill({status: 500, json: {ok: false, error: 'The worker is busy.'}});
      });
      await page.locator('#queued-edit-button').click();
      await page.locator('.exchange.queued textarea').fill('The edited text');
      const saving = page.waitForRequest(/\/preview\/queue\//);
      await page.locator('#queued-save').click();
      await saving;
      await open('chat-b');
      const failed = page.waitForResponse(/\/preview\/queue\//);
      failSave();
      await failed;
      assert.equal(await message.inputValue(), 'Draft in the other chat');
      await open('chat-a');
      await page.waitForFunction(() => document.querySelector('#message').value === 'The edited text');

      // The row starts before the next poll, with a separate composer delivery still pending.
      await message.fill('');
      await message.fill('Separate detail');
      await page.locator('#queued-edit-button').click();
      await page.locator('#queued-edit').fill('Keep this revision');
      const submitting = page.waitForRequest(/\/steer$/);
      await activate(composer);
      await submitting;
      [worker.started] = worker.queue;
      worker.queue = [];
      await open('chat-b');
      assert.equal(await message.inputValue(), 'Draft in the other chat');
      const delivered = page.waitForResponse(/\/steer$/);
      replies.shift()('delivered to the running turn');
      await delivered;
      await open('chat-a');
      await page.waitForFunction(() => !document.querySelector('#message').readOnly);
      assert.equal(await message.inputValue(), 'Keep this revision');
      assert.deepEqual(errors, [], `${width} touch=${touch} page errors`);
      await page.close();
    }
    console.log('browser_composer: ok');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
