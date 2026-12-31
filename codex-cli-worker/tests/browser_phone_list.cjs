// The phone chat list: a tap on a chat keeps the side bar open, a tap on the page to its right closes it, the selected
// chat shows its menu button where its date was, the targets are 44 px or more, and a desktop window is unchanged.
// Run with tests/web_fixture.py serving the page. Every name is synthetic.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');

/** One invented chat for the move cases; `age` in minutes keeps the order of the list. */
function moveChat(id, age, fields = {}) {
  const at = new Date(Date.UTC(2026, 0, 1, 12) - age * 60000).toISOString();
  return {
    task_id: id, title: `Chat ${id}`, status: "completed", created_at: at, updated_at: at, summary: "Done",
    question: "", pinned: false, archived: false, can_continue: true, permission_required: false, ...fields,
  };
}
/** Answer the page's reads of the list and of its chats, and its moves, from `world`, so no chat of the fixture is read or changed. */
async function answerMove(route, world) {
  const request = route.request();
  const url = new URL(request.url());
  const match = /\/tasks\/([^/]+)(?:\/(.+))?$/.exec(url.pathname);
  if (!match) {
    const rows = url.searchParams.get("archived") === "true" ? world.archived : world.chats;
    const from = Number(url.searchParams.get("offset") || 0);
    const limit = Number(url.searchParams.get("limit") || rows.length);
    return route.fulfill({ json: {
      ok: true, tasks: rows.slice(from, from + limit), total: rows.length, queue: [], full: false,
      active_task_ids: rows.filter((row) => row.status === "running").map((row) => row.task_id),
    } });
  }
  const [, id, part] = match;
  if (part === "activity") return route.fulfill({ json: { ok: true, turn_id: "t1", steps: [], seq: 0, running: false } });
  const all = [...world.chats, ...world.archived];
  const task = all.find((row) => row.task_id === id);
  if (request.method() === "GET") {
    if (!task) return route.fulfill({ status: 404, json: { ok: false, error: "task not found" } });
    return route.fulfill({ json: { ok: true, task: { ...task, turns: [] } } });
  }
  if (part === "archive") {
    if (world.archiveReply) {
      const reply = world.archiveReply;
      world.archiveReply = null;
      return route.fulfill({ status: reply.status, json: { ok: false, error: reply.error } });
    }
    const archived = request.postDataJSON().archived;
    world.chats = world.chats.filter((row) => row.task_id !== id);
    world.archived = world.archived.filter((row) => row.task_id !== id);
    (archived ? world.archived : world.chats).push({ ...task, archived });
    return route.fulfill({ json: { ok: true } });
  }
  return route.fulfill({ json: { ok: true } });
}

(async () => {
  const browser = await chromium.launch({headless: true});
  try {
    const errors = [];
    const phone = await browser.newPage({viewport: {width: 390, height: 844}});
    phone.on('pageerror', e => errors.push(e.message));
    await phone.goto('http://127.0.0.1:9137/preview/');
    await phone.locator('.chat-row').nth(1).waitFor({state: 'attached'});
    await phone.getByRole('button', {name: 'Open conversations', exact: true}).first().click();
    const open = () => phone.evaluate(() => document.body.classList.contains('sidebar-open'));
    assert.equal(await open(), true, 'the side bar opens');

    await phone.locator('.chat-row .row-main').nth(1).click();
    assert.equal(await open(), true, 'a tap on a chat keeps the side bar open');
    // The clicked row holds the focus, which shows its date; move the focus away so the rule alone decides.
    await phone.evaluate(() => document.activeElement.blur());
    // A hovered row hides its date too, so move the pointer off it (onto the scrim).
    await phone.mouse.move(380, 600);
    const state = await phone.evaluate(() => {
      const visible = el => getComputedStyle(el).visibility !== 'hidden';
      const rows = [...document.querySelectorAll('.chats-card .chat-row')];
      const current = rows.filter(r => r.classList.contains('current'));
      const others = rows.filter(r => !r.classList.contains('current') && r.querySelector('.row-meta > span:last-child'));
      const menu = current[0]?.querySelector('.row-menu');
      return {
        current: current.length,
        currentDate: current[0] ? visible(current[0].querySelector('.row-meta > span:last-child')) : null,
        otherDates: others.map(r => visible(r.querySelector('.row-meta > span:last-child'))),
        menuOpacity: menu ? getComputedStyle(menu).opacity : null,
        menuEvents: menu ? getComputedStyle(menu).pointerEvents : null,
        menuBox: menu ? menu.getBoundingClientRect().toJSON() : null,
        rowBoxes: rows.map(r => r.querySelector('.row-main').getBoundingClientRect().height),
      };
    });
    assert.equal(state.current, 1, 'one chat is selected');
    assert.equal(state.currentDate, false, 'the selected chat hides its date');
    assert.ok(state.otherDates.length && state.otherDates.every(Boolean), 'other chats keep their date');
    assert.equal(state.menuOpacity, '1', 'the selected chat shows its menu button');
    assert.equal(state.menuEvents, 'auto', 'the menu button takes taps');
    assert.ok(state.menuBox.width >= 44 && state.menuBox.height >= 44, 'the menu button is 44 px or more');
    assert.ok(state.rowBoxes.every(h => h >= 44), `every chat row is 44 px or more: ${state.rowBoxes}`);

    await phone.locator('.chat-row.current .row-menu').click();
    await phone.locator('#chat-menu').waitFor({state: 'visible'});
    await phone.keyboard.press('Escape');

    await phone.mouse.click(380, 600);
    assert.equal(await open(), false, 'a tap on the page right of the side bar closes it');
    // The open chat's own menu button is in reach with the side bar closed.
    const own = await phone.locator('#phone-title-menu').boundingBox();
    assert.ok(own.width >= 44 && own.height >= 44 && own.x + own.width <= 390, `the title row's menu button: ${JSON.stringify(own)}`);
    await phone.locator('#phone-title-menu').click();
    await phone.locator('#chat-menu.sheet').waitFor({state: 'visible'});
    await phone.keyboard.press('Escape');
    assert.deepEqual(errors, []);

    const desktop = await browser.newPage({viewport: {width: 1280, height: 860}});
    await desktop.goto('http://127.0.0.1:9137/preview/');
    await desktop.locator('.chat-row').first().waitFor({state: 'attached'});
    const desk = await desktop.evaluate(() => {
      const menu = document.querySelector('.chats-card .chat-row.current .row-menu') || document.querySelector('.chats-card .row-menu');
      return menu ? getComputedStyle(menu).opacity : '0';
    });
    assert.equal(desk, '0', 'on a desktop the menu button still shows only on hover');

    // A move of a chat that fails shows its notice where the list is: in the list while the list is in view, and
    // under the chat when the list is out of reach. The row stays where it is, the notice carries the recovery
    // step, and a retry that works moves the row and clears the notice. Each case answers the list and the move
    // from a world of its own, so no chat of the fixture is read or changed and the ids stay the test's own.
    const busyWait = 'Wait for this task and its queued message to finish.';
    const saveStep = 'Refresh the page and check the list before retrying.';
    const moveCases = [
      {name: 'Archive', fail: 'busy', via: 'menu', phone: true},
      {name: 'Archive', fail: 'save', via: 'title', phone: true},
      {name: 'Restore', fail: 'busy', via: 'menu', phone: true},
      {name: 'Restore', fail: 'save', via: 'menu', phone: true},
      // The same failed move on a desktop, where the list is always in view, so its notice is in the list.
      {name: 'Archive', fail: 'save', via: 'menu', phone: false},
    ];
    for (const item of moveCases) {
      const world = {
        chats: item.name === 'Archive' ? [moveChat('own-a', 0), moveChat('own-b', 1)] : [],
        archived: item.name === 'Restore' ? [moveChat('own-a', 0, {archived: true})] : [],
        archiveReply: null,
      };
      const page = await browser.newPage({viewport: item.phone ? {width: 390, height: 844} : {width: 1280, height: 860}});
      page.on('pageerror', (e) => errors.push(e.message));
      await page.route(/\/preview\/tasks(?:[/?]|$)/, (route) => answerMove(route, world));
      await page.goto('http://127.0.0.1:9137/preview/');
      const id = 'own-a';
      const row = page.locator(`#chat-list .row-main[data-task-id="${id}"]`);
      const listed = () => page.evaluate(() => [...document.querySelectorAll('#chat-list .row-main')].map((r) => r.dataset.taskId));
      const drawerOpen = () => page.evaluate(() => document.body.classList.contains('sidebar-open'));
      const openMenu = async () => {
        if (item.via === 'title') await page.locator('#phone-title-menu').click();
        else await page.evaluate((chatId) => {
          const target = document.querySelector(`#chat-list .row-main[data-task-id="${chatId}"]`);
          target.dispatchEvent(new KeyboardEvent('keydown', {key: 'F10', shiftKey: true, bubbles: true, cancelable: true}));
        }, id);
        await page.locator('#chat-menu').waitFor({state: 'visible'});
      };
      const archiveItem = page.locator('#chat-menu [data-action="archive"]');

      if (item.phone) {
        await page.getByRole('button', {name: 'Open conversations', exact: true}).first().click();
        assert.equal(await drawerOpen(), true, item.name + ': the side bar opens');
      }
      if (item.name === 'Restore') await page.locator('#archive-list').click();
      await row.waitFor({state: 'attached'});
      if (item.via === 'title') {
        // The title menu belongs to the open chat, so open it and then shut the list.
        await row.click();
        if (item.phone) {
          await page.locator('#close-sidebar').click();
          assert.equal(await drawerOpen(), false, item.name + ': the list is shut for the title menu');
        }
      }
      const before = await listed();
      assert.ok(before.includes(id), item.name + ': the chat is in the list before the move');

      world.archiveReply = item.fail === 'busy'
        ? {status: 409, error: busyWait}
        : {status: 500, error: 'Could not save the archive choice.'};
      await openMenu();
      await archiveItem.click();
      // The notice shows where the list is, with the recovery step, and the row stays where it is.
      const alert = item.phone && item.via === 'title' ? '#error' : '#sidebar-error';
      await page.waitForFunction((sel) => {
        const el = document.querySelector(sel);
        return Boolean(el) && !el.hidden && el.textContent.trim() !== '';
      }, alert);
      const shown = await page.locator(alert).textContent();
      const recovery = item.fail === 'busy' ? busyWait : saveStep;
      assert.ok(shown.includes(recovery), item.name + ' / ' + item.fail + ': the notice in the visible pane carries the recovery step, got: ' + shown);
      // A busy refusal keeps the worker's own wait instruction and adds no refresh step; a save failure adds it.
      if (item.fail === 'busy') {
        assert.ok(!shown.includes(saveStep), item.name + ': a busy refusal adds no refresh step, got: ' + shown);
      } else {
        assert.ok(shown.includes(saveStep), item.name + ': a save failure asks for a refresh and a look at the list, got: ' + shown);
      }
      // On a desktop the list is in view, so the notice is in the list and never under the chat.
      if (!item.phone) {
        assert.equal(await page.locator('#error').evaluate((el) => el.hidden), true, item.name + ': a desktop move keeps its notice in the list');
      }
      assert.deepEqual(await listed(), before, item.name + ': the row stays where it is after a failed move');

      world.archiveReply = null;
      await openMenu();
      await archiveItem.click();
      // The retry moves the row out of this list, and the notice the failed move left is cleared on its own,
      // whatever the row does: the two are checked apart so neither hides a break in the other.
      await row.waitFor({state: 'detached'});
      const cleared = await page.evaluate((sel) => document.querySelector(sel).hidden, alert);
      assert.equal(cleared, true, item.name + ': a successful retry clears the notice in the visible pane');
      await page.close();
    }
    assert.deepEqual(errors, []);
    console.log('phone chat list holds');
  } finally {
    await browser.close();
  }
})().catch(e => { console.error(e); process.exit(1); });
