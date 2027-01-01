// Two chats that work at the same time, on a phone and on a computer: each has its own dot, working line and Stop, and
// the box of an idle chat adds to the queue only when the worker says that it is full. A queued row says what it waits for.
// Run with tests/web_fixture.py serving the page; the chats are answers mocked here. Every name is synthetic.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');

const CHATS = ['chat-a', 'chat-b', 'chat-c'];
const TIME = '2026-12-01T12:00:00Z';

// What the rows of the queue say. `asks` is what chat-a wants from the user; a follow-up was sent while its chat worked,
// an answer was sent to the question that waits.
const FOLLOW_UP = {task_id: 'chat-a', message: 'Then dim the hall', sent_during_turn_id: '0'.repeat(32)};
const ANSWER = {task_id: 'chat-a', message: 'The porch lamp', answers_turn_id: '0'.repeat(32)};
const QUEUE_ROWS = [
  {name: 'a question holds a follow-up', working: ['chat-b'], asks: 'question', held: true,
    queue: [FOLLOW_UP], says: ['Needs your reply']},
  {name: 'a permission holds a follow-up', working: ['chat-a', 'chat-b'], asks: 'permission', held: true,
    queue: [FOLLOW_UP], says: ['Permission needed']},
  {name: 'an answer is queued', working: ['chat-b'], asks: 'question',
    queue: [ANSWER], says: ['Next in queue']},
  {name: 'an answer is queued after a follow-up', working: ['chat-b'], asks: 'question',
    queue: [FOLLOW_UP, ANSWER], says: ['Sent after your answer', 'In queue · 2 of 2']},
  {name: 'a follow-up waits for its working chat', working: ['chat-a', 'chat-b'],
    queue: [FOLLOW_UP], says: ['Next in queue']},
  {name: 'an ordinary queue', working: ['chat-b'],
    queue: [{task_id: 'chat-a', message: 'Close the blinds'}, {task_id: 'chat-c', message: 'Water the garden'}],
    says: ['Next in queue', 'In queue · 2 of 2']},
];

/** A worker with three chats. `working` holds the ids that work; `places` is how many can. An old one names one chat. */
class MockWorker {
  constructor() {
    this.reset([]);
  }

  reset(working, {places = 2, old = false} = {}) {
    Object.assign(this, {working, places, old, queue: [], sent: [], stopped: [], asks: null, unread: [], started: null});
  }

  /** Put one message in the queue, behind the others. */
  enqueue(fields) {
    this.queue = [...this.queue, {queue_id: `entry-${this.queue.length}`, title: `Synthetic ${fields.task_id}`,
      position: this.queue.length + 1, created_at: TIME, updated_at: TIME, prompt_attachments: [], ...fields}];
  }

  task(id) {
    const asks = id === 'chat-a' ? this.asks : null;
    const status = asks === 'question' ? 'waiting_for_input' : this.working.includes(id) ? 'running' : 'completed';
    const question = asks === 'question' ? 'Which lamp do you mean?' : '';
    const turn = {turn_id: String(CHATS.indexOf(id)).repeat(32), message: `Message of ${id}`, status, created_at: TIME,
      summary: status === 'running' ? '' : `Answer of ${id}`, question};
    const turns = [{...turn, steered: this.deliveries?.filter(record => record.task_id === id)}];
    if (this.started?.task_id === id) {
      turns[0].status = 'completed';
      turns.push({...turn, turn_id: '3'.repeat(32), message: this.started.message});
    }
    return {task_id: id, title: `Synthetic ${id}`, status, created_at: TIME, updated_at: TIME, summary: turn.summary,
      question, pinned: false, archived: false, can_continue: true, permission_required: asks === 'permission',
      unread: this.unread.includes(id),
      history_incomplete: false, turns, current_turn_id: turns.at(-1).turn_id,
      queued_message: this.queue.find(entry => entry.task_id === id) || null};
  }

  list() {
    const now = this.old ? {} : {active_task_ids: this.working, full: this.working.length >= this.places};
    return {ok: true, tasks: CHATS.map(id => this.task(id)), total: CHATS.length, next_offset: null, queue: this.queue,
      active_task_id: this.working[0] || null, ...now};
  }

  /** Take a message as the worker does: it waits when its chat works or every place is taken. */
  send(id, body) {
    this.sent.push({id, queue: body.queue});
    if (!this.working.includes(id) && this.working.length < this.places) {
      this.working = [...this.working, id];
      return {ok: true, task_id: id, status: 'queued'};
    }
    const during = this.working.includes(id) ? {sent_during_turn_id: this.task(id).current_turn_id} : {};
    this.enqueue({task_id: id, message: body.message, ...during});
    return {ok: true, task_id: id, status: 'in_queue'};
  }

  answer(route) {
    const request = route.request();
    const [, id, action] = new URL(request.url()).pathname.split('/tasks')[1].split('/');
    if (!id) return route.fulfill({json: this.list()});
    if (action === 'activity') return route.fulfill({json: {ok: true, steps: [], seq: 0,
      turn_id: this.task(id).current_turn_id, running: this.working.includes(id), elapsed_ms: 1000}});
    if (action === 'steer') return this.deliver(route, id, request.postDataJSON());
    if (action === 'continue') return route.fulfill({json: this.send(id, request.postDataJSON())});
    if (action === 'cancel') {
      this.stopped.push(id);
      this.working = this.working.filter(other => other !== id);
      return route.fulfill({json: {ok: true, task_id: id, status: 'cancelled'}});
    }
    return route.fulfill({json: {ok: true, task: this.task(id)}});
  }
}

module.exports = {MockWorker, FOLLOW_UP};
if (require.main === module) (async () => {
  const browser = await chromium.launch({executablePath: process.env.BROWSER_EXECUTABLE});
  try {
    for (const [width, height] of [[390, 844], [1280, 900]]) {
      const page = await browser.newPage({viewport: {width, height}});
      const errors = []; page.on('pageerror', e => errors.push(e.message));
      const worker = new MockWorker();
      worker.reset(['chat-a', 'chat-b']);
      await page.route(/\/preview\/tasks(\?|\/)/, route => worker.answer(route));
      await page.goto('http://127.0.0.1:9137/preview/');
      await page.waitForFunction(() => state.catalog && state.chats.length === 3);

      const dots = () => page.evaluate(() => [...document.querySelectorAll('.chat-row')]
        .filter(row => row.querySelector('.row-spinner'))
        .map(row => row.querySelector('.row-main').dataset.taskId).sort());
      const open = async id => {
        await page.evaluate(async chat => { await selectChat(chat); await refresh(); }, id);
        await page.waitForFunction(chat => state.task?.task_id === chat && !state.loading, id);
      };
      const look = () => page.evaluate(() => ({
        works: document.getElementById('messages').innerText.includes('Working on your request'),
        stop: document.getElementById('cancel').offsetParent !== null,
        queueing: document.getElementById('send').classList.contains('queueing'),
        label: document.getElementById('send').getAttribute('aria-label'),
      }));
      const idle = {works: false, stop: false, queueing: false, label: 'Send message'};
      const full = {works: false, stop: false, queueing: true, label: 'Add message to queue'};
      const busy = {works: true, stop: true, queueing: true, label: 'Add message to queue'};
      const write = async text => {
        await page.locator('#message').fill(text);
        await page.locator('#send').click();
        await page.waitForFunction(() => !state.busy && !document.getElementById('message').value);
      };

      // Two chats work: two dots, and each has its own working line and Stop.
      assert.deepEqual(await dots(), ['chat-a', 'chat-b'], `${width} two dots`);
      if (width < 700) await page.locator('#phone-history').click();
      assert.equal(await page.locator('.chat-row .row-spinner:visible').count(), 2, `${width} the dots can be seen`);
      for (const [id, expected] of [['chat-b', busy], ['chat-c', full], ['chat-a', busy]]) {
        await open(id);
        assert.deepEqual(await look(), expected, `${width} two work, ${id} is open`);
      }
      await write('Follow up in this chat');
      assert.equal(worker.queue[0].task_id, 'chat-a');
      await page.locator('.chat-row.queued:has([data-task-id="chat-a"])').waitFor({state: 'attached'});
      assert.deepEqual(await dots(), ['chat-a', 'chat-b'], `${width} a follow-up leaves both dots visible`);
      // Stop in the first chat leaves the second one alone.
      await page.locator('#cancel').click();
      await page.waitForFunction(() => !state.busy && !state.activeIds.has('chat-a'));
      assert.deepEqual(worker.stopped, ['chat-a'], `${width} Stop names one chat`);
      assert.deepEqual(await dots(), ['chat-b'], `${width} the other dot stays`);
      await open('chat-b');
      assert.deepEqual(await look(), busy, `${width} the other chat goes on`);

      // One chat works and a place is free: the normal Send, and the message starts.
      worker.reset(['chat-a']);
      await open('chat-c');
      assert.deepEqual(await look(), idle, `${width} a free place`);
      await write('Start this now');
      assert.deepEqual(worker.sent, [{id: 'chat-c', queue: true}], `${width} sent with queue`);
      await page.locator('.chat-row:has([data-task-id="chat-c"]) .row-spinner').waitFor({state: 'attached'});
      assert.deepEqual(await dots(), ['chat-a', 'chat-c'], `${width} the message started`);

      // Every place is taken: the Send of the queue, and the waiting line under the message.
      worker.reset(['chat-a', 'chat-b']);
      await open('chat-c');
      assert.deepEqual(await look(), full, `${width} no free place`);
      await write('Start this later');
      assert.deepEqual(worker.sent, [{id: 'chat-c', queue: true}], `${width} queued`);
      assert.equal(await page.locator('#queued-note').textContent(), 'Starts when a chat finishes.', `${width} waiting line`);

      // The second chat ends: the page sees it by itself within the quick check, and the first dot stays.
      worker.reset(['chat-a', 'chat-b']);
      await open('chat-c');
      worker.working = ['chat-a'];
      await page.waitForFunction(() => !state.activeIds.has('chat-b'), null, {timeout: 6000});
      assert.deepEqual(await dots(), ['chat-a'], `${width} one dot goes`);

      // An older worker names one chat: any chat that works means a wait, as before.
      worker.reset(['chat-a'], {places: 1, old: true});
      await open('chat-c');
      assert.deepEqual(await dots(), ['chat-a'], `${width} older worker, one dot`);
      assert.deepEqual(await look(), full, `${width} older worker, another chat works`);
      await open('chat-a');
      assert.deepEqual(await look(), busy, `${width} older worker, this chat works`);
      worker.reset([], {places: 1, old: true});
      await open('chat-c');
      assert.deepEqual(await look(), idle, `${width} older worker, nothing works`);

      // Each row of the queue says what its message waits for, and keeps the message and the mark of an unseen answer.
      for (const {name, working, asks = null, held = false, queue, says} of QUEUE_ROWS) {
        worker.reset(working);
        Object.assign(worker, {asks, unread: ['chat-a']});
        for (const entry of queue) worker.enqueue(entry);
        await open('chat-b');
        await page.evaluate(() => loadList());
        const rows = await page.$$eval('.chat-row.queued', found => {
          // Text that a user can read: not hidden, clipped away or shrunk to a dot.
          const readable = element => {
            const {width: wide, height: high} = element.getBoundingClientRect();
            const {clipPath, fontSize} = getComputedStyle(element);
            return wide >= 40 && high >= 10 && clipPath === 'none' && parseFloat(fontSize) >= 10;
          };
          return found.map(row => {
            const words = row.querySelector('.row-meta > span');
            const preview = row.querySelector('.row-preview');
            return {
              says: words.textContent,
              message: preview.textContent,
              marked: Boolean(row.querySelector('.unread-dot')),
              wordsReadable: readable(words) && words.scrollWidth <= words.clientWidth,
              messageReadable: readable(preview),
            };
          });
        });
        assert.deepEqual(rows, queue.map((entry, index) => ({
          says: says[index], message: entry.message, marked: entry.task_id === 'chat-a',
          wordsReadable: true, messageReadable: true,
        })), `${width} ${name}`);
        if (!held) continue;
        // In the chat itself, the line under the message does not promise a start when another chat finishes.
        await open('chat-a');
        assert.notEqual(await page.locator('#queued-note').textContent(), 'Starts when a chat finishes.',
          `${width} ${name}: waiting line`);
      }

      // The worker starts the waiting message while its editor is still open.
      worker.reset(['chat-a']);
      worker.enqueue(FOLLOW_UP);
      await open('chat-a');
      await page.locator('#message').fill('Existing draft');
      await page.locator('#queued-edit-button').click();
      const editor = page.locator('#queued-edit');
      await editor.fill('');
      assert(await page.locator('#queued-save').isDisabled(), 'An empty edit cannot be saved');
      assert(await page.locator('#queued-edit-help').isVisible(), 'The editor explains how to enable Save');
      await editor.fill('Unsaved edit');
      [worker.started] = worker.queue;
      worker.queue = [];
      await page.locator('#refresh').evaluate(button => button.click());
      await editor.waitFor({state: 'detached'});
      await page.locator('.message.user').filter({hasText: FOLLOW_UP.message}).waitFor();
      assert.equal(await page.locator('#message').inputValue(), 'Unsaved edit\n\nExisting draft');
      await open('chat-b');
      await open('chat-a');
      assert.match(await page.locator('#message').inputValue(), /Unsaved edit/);

      assert.deepEqual(errors, [], `${width} page errors`);
      await page.close();
    }
    console.log('browser_parallel: ok');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
