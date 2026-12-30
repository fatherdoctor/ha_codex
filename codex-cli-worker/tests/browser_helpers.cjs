// The Helpers group of the chat page: the mount above the activity or "Worked for" line, the rows with their task,
// state and clocks, the fold, the Stop of one child, and the activity reads that go on while a child runs. Run with
// tests/web_fixture.py serving the page; the fixture seeds the rows and the real stop route answers the presses.
const assert = require("node:assert/strict");
const path = require("node:path");

// The children of A's seed: two that run and one that finished. The names are the invented ones of this repository.
const CHILDREN = (turnId) => [
  {child_id: "helper-rivet", turn_id: turnId, label: "Rivet", elapsed_ms: 5000, turn: "child-turn-rivet"},
  {child_id: "helper-moss", turn_id: turnId, label: "Moss", elapsed_ms: 3000, turn: "child-turn-moss"},
  {child_id: "helper-kite", turn_id: turnId, label: "Kite", status: "Done", elapsed_ms: 9000},
];
// One table of viewports: a phone that stacks the state and the button under the task, and a wide screen that keeps
// them on one row. The sidebar is closed by the existing phone layout below 700 px.
const VIEWPORTS = [
  {width: 360, height: 780},
  {width: 2560, height: 1440},
];

/** POST one fixture route from the page and return the parsed body. */
async function fixturePost(page, path, body) {
  return page.evaluate(async ({ path, body }) => {
    const response = await fetch(path, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(body),
    });
    return response.json();
  }, { path, body });
}
/** The state words one row shows. */
const stateText = (page, child) =>
  page.evaluate((child) =>
    document.querySelector(`.helper-mount [data-child="${child}"] .helper-state`).textContent, child);
/** The seconds of one duration label, as a number. */
const secondsOf = (text) => Number(text.match(/(\d+)s/)?.[1] ?? NaN);
/** The fold summary of the group of one exchange, found by a scope selector such as ".exchange:has(#pending)". */
const foldSummary = (page, scope) =>
  page.evaluate((scope) => document.querySelector(`${scope} .helper-summary`).textContent, scope);
/** Whether one part of the open group is hidden. */
const partHidden = (page, selector) => page.evaluate((selector) => document.querySelector(selector).hidden, selector);
/** Run one activity read of the open chat, once no read is under way, and wait for it to end. */
async function readActivity(page) {
  await page.waitForFunction(() => !state.activity?.loading);
  await page.evaluate(async () => polls.activity.run());
}
/** Wait until the page's activity loop has neither a scheduled read nor one under way. */
const idleActivity = (page) => page.waitForFunction(() => !polls.activity.waiting && !state.activity?.loading, null, { timeout: 8000 });
/** Select the text of one node the way a drag does, and return nothing. */
const selectContents = (page, selector) =>
  page.evaluate((selector) => {
    const node = document.querySelector(selector);
    const selection = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(node);
    selection.removeAllRanges();
    selection.addRange(range);
  }, selector);
const selectTask = (page, child) => selectContents(page, `.helper-mount [data-child="${child}"] .helper-task`);
/**
 * Count the activity reads of one chat over a window of milliseconds, with the counter on for the whole window.
 */
async function activityRequests(page, chatId, ms) {
  let count = 0;
  const counter = (request) => { if (request.url().includes(`/tasks/${chatId}/activity`)) count += 1; };
  page.on("request", counter);
  await page.waitForTimeout(ms);
  page.off("request", counter);
  return count;
}

/**
 * Check the rows of A: the task as text, the state and duration of each, and Stop on the running ones only. The
 * running exchange is the one that shows the waiting line.
 */
async function checkRows(page, label) {
  const running = ".exchange:has(#pending)";
  assert.equal(await page.locator(`${running} .helper-row`).count(), 3, label);
  assert.deepEqual(
    await page.evaluate(() => [...document.querySelectorAll(".exchange:has(#pending) .helper-task")].map((node) => node.textContent)),
    ["Rivet", "Moss", "Kite"], label);
  const [rivet, moss, kite] = await Promise.all(["helper-rivet", "helper-moss", "helper-kite"].map((child) => stateText(page, child)));
  assert.match(rivet, /^Running · [4-7]s$/, label);
  assert.match(moss, /^Running · [2-5]s$/, label);
  assert.equal(kite, "Done · 9s", label); // An ended child keeps its final duration.
  assert.deepEqual(
    await page.evaluate(() => [...document.querySelectorAll(".exchange:has(#pending) .helper-row")].map((row) => Boolean(row.querySelector(".helper-stop")))),
    [true, true, false], label); // Stop stands by each addressable running child, and by none else.
}

/**
 * Check the group of B: one row per seeded child, open while a child runs, with the running and finished counts,
 * mounted above the activity line of the exchange it started. The finished exchange is the one with the step list.
 */
async function checkMount(page, label) {
  const finished = ".exchange:has(#activity)";
  assert.equal(await page.locator(`${finished} .helper-row`).count(), 2, label); // One running and one finished.
  assert.equal(await foldSummary(page, finished), "1 running · 1 finished", label);
  assert.equal(
    await page.evaluate(() => {
      const line = document.querySelector("#activity");
      const exchange = line?.parentElement;
      const mount = exchange?.querySelector(".helper-mount");
      return Boolean(line && mount) && [...exchange.children].indexOf(mount) < [...exchange.children].indexOf(line);
    }),
    true, label);
  assert.equal(await page.evaluate(() => document.querySelector(".helper-mount .helper-fold").getAttribute("aria-expanded")), "true", label);
}

/**
 * Check the measured controls of one viewport: the Stop and the fold summary, and where the state and the button
 * stand beside the task. The group takes the message width of the exchange.
 */
async function checkMeasured(page, viewport, label) {
  const {box, fold, task, state, sidebar} = await page.evaluate(() => {
    const bounds = (selector) => document.querySelector(selector).getBoundingClientRect().toJSON();
    const row = '.helper-mount [data-child="helper-juniper"]';
    return {
      box: bounds(`${row} .helper-stop`),
      fold: bounds(".helper-mount .helper-fold"),
      task: bounds(`${row} .helper-task`),
      state: bounds(`${row} .helper-state`),
      sidebar: bounds("#sidebar"),
    };
  });
  if (viewport.width <= 700) {
    assert.ok(sidebar.right <= 1, `${label}: the sidebar is closed`);
    // The phone: Stop and the fold summary at least 44 px high and wide, and the state stacked under the task.
    assert.ok(box.height >= 44 && box.width >= 44, `${label}: the Stop is ${box.width}x${box.height}`);
    assert.ok(fold.height >= 44 && fold.width >= 44, `${label}: the fold summary is ${fold.width}x${fold.height}`);
    assert.ok(box.y >= state.y + state.height - 1, `${label}: Stop stacks under the state`);
    assert.ok(state.y >= task.y + task.height - 1, `${label}: the state stacks under the task`);
  } else {
    // The wide screen: the same centered column, task and state on one row, and a 36 px Stop.
    assert.ok(Math.abs(box.height - 36) <= 1, `${label}: the Stop is ${box.height} px high`);
    assert.ok(Math.abs(state.y - task.y) < 20, `${label}: the task and the state share one row`);
  }
  assert.equal(
    await page.evaluate(() => {
      const group = document.querySelector(".helper-mount .helper-group");
      const exchange = group.closest(".exchange");
      return Math.abs(group.getBoundingClientRect().width - exchange.clientWidth) <= 1;
    }),
    true, `${label}: the group takes the message width`);
}

/**
 * Run the whole check at one viewport. A is the chat whose later reads Playwright answers with controlled replies;
 * B is the chat whose reads and Stop outcomes go through the real fixture routes.
 */
async function checkHelpers(browser, errors, viewport) {
  const label = `at ${viewport.width}x${viewport.height}`;
  const context = await browser.newContext({ viewport });
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  const stops = [];
  let parentHeld = false;
  page.on("request", (request) => { if (request.url().includes("/helpers/helper-juniper/stop")) stops.push(request.url()); });
  // The rows this check seeds, cleared at the end so the chats stay as the checks that follow find them.
  const clearSeeds = () =>
    page.evaluate(async () => {
      for (const id of ["preview-09", "preview-01"])
        await fetch("fixture/helpers", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({task_id: id, children: []}),
        });
    }).catch(() => {});
  try {
  await page.goto("http://127.0.0.1:9137/preview/");
  await page.locator(".chat-row").first().waitFor();
  // The fixture keeps one chat working at a time; wait until the worker is free, so this chat's message runs.
  await page.waitForFunction(async () => {
    const listing = await (await fetch("tasks?summary=true")).json();
    return !listing.active_task_id;
  }, null, { timeout: 20000 });

  // A: a running exchange of the chat, seeded before its answer text exists, above the waiting line. The earlier
  // answer of the chat gets a row of its own, so its group stands above the "Worked for" line of that exchange.
  await page.evaluate(() => selectChat("preview-09"));
  await page.locator("#message").fill("Take your time and review the invented shed lights.");
  parentHeld = true;
  await page.locator("#send").click();
  await page.locator("#pending").waitFor({state: "attached"});
  const turnId = await page.evaluate(() => state.task.turns.at(-1).turn_id);
  const savedTurnId = await page.evaluate(() => state.task.turns[0].turn_id);
  assert.equal((await fixturePost(page, "fixture/helpers", {
    task_id: "preview-09",
    children: [...CHILDREN(turnId),
      {child_id: "helper-pebble", turn_id: savedTurnId, label: "Pebble", status: "Done", elapsed_ms: 7000}],
  })).ok, true, label);
  await page.evaluate(() => selectChat("preview-09")); // The task read seeds the group of the running exchange.
  await page.locator(".exchange:has(#pending) .helper-row").first().waitFor();
  await checkRows(page, label);
  assert.equal(
    await page.evaluate(() => {
      const exchange = [...document.querySelectorAll(".exchange")].find(node => node.querySelector("#pending"));
      const mount = exchange?.querySelector(".helper-mount");
      const activity = exchange?.querySelector("#activity");
      return Boolean(mount && activity) &&
        [...exchange.children].indexOf(mount) < [...exchange.children].indexOf(activity);
    }),
    true, `${label}: the mount stands above the activity line, before any answer text`);
  // The earlier answer's exchange carries its own group above its "Worked for" line.
  assert.deepEqual(
    await page.evaluate(() => {
      const older = document.querySelectorAll(".exchange")[0];
      const mount = older?.querySelector(".helper-mount");
      return mount ? [...mount.querySelectorAll(".helper-task")].map((node) => node.textContent) : null;
    }),
    ["Pebble"], `${label}: the earlier answer's exchange carries its own group`);

  // The task read seeds the group on its own, and the children's clocks tick beside the parent's: hold the activity
  // reads aside (a valid reply that carries no helper rows) while the chat is opened again and the seconds go by.
  // With the reads aside, only the task read can draw the rows again, and only the clock tick can move the seconds.
  const activityPath = /\/tasks\/preview-09\/activity/;
  await page.route(activityPath, (route) =>
    route.fulfill({ json: { ok: true, turn_id: turnId, seq: 0, steps: [], running: true, elapsed_ms: 1000 } }));
  await page.evaluate(() => selectChat("preview-09"));
  await page.locator(".exchange:has(#pending) .helper-row").first().waitFor({ timeout: 5000 });
  const before = secondsOf(await stateText(page, "helper-rivet"));
  await page.waitForTimeout(1400);
  const after = secondsOf(await stateText(page, "helper-rivet"));
  assert.ok(after > before, `${label}: the child clock ticks (${before}s -> ${after}s)`);
  await page.unroute(activityPath);

  // The parent finishes while a child runs: the reads go on, independent of the parent flag. The scheduled reads
  // must keep coming by themselves for as long as the child runs.
  await fixturePost(page, "fixture/release", {});
  parentHeld = false;
  await page.locator("#activity .activity-toggle").getByText(/^Worked for/).waitFor();
  const running = ".exchange:has(#activity)"; // The running exchange is the latest one; its line is the step list now.
  assert.equal(await activityRequests(page, "preview-09", 2500) >= 2, true,
    `${label}: the reads go on with a running child, beside the parent`);
  assert.equal(await foldSummary(page, running), "2 running · 1 finished", label);

  // A's later reads are controlled replies. The first changes Moss to Done while text is selected: the draw waits,
  // the held text and scroll stay, and the latest snapshot lands once the hold ends. The route comes off right
  // after the hold clears: a later real read carries an older revision and cannot redraw the group, so the group
  // can only show the change if the hold's own draw did.
  const reply = (revision, rows) => ({
    ok: true, turn_id: turnId, seq: 0, steps: [], running: true, elapsed_ms: 1000,
    helpers: {revision, turns: {[turnId]: rows}},
  });
  let control = reply(50, [
    {child_id: "helper-rivet", label: "Rivet", status: "Running", elapsed_ms: 6000, addressable: true, revision: 2},
    {child_id: "helper-moss", label: "Moss", status: "Done", elapsed_ms: 3100, addressable: false, revision: 3},
    {child_id: "helper-kite", label: "Kite", status: "Done", elapsed_ms: 9000, addressable: false, revision: 4},
  ]);
  const controlRoute = (route) => route.fulfill({ json: control });
  await page.route(activityPath, controlRoute);
  await selectTask(page, "helper-rivet");
  const held = await page.evaluate(() => $("messages").scrollTop);
  const selected = await page.evaluate(() => window.getSelection().toString());
  await readActivity(page);
  await page.waitForTimeout(300);
  assert.match(await stateText(page, "helper-moss"), /^Running/, `${label}: the draw waits for the selection`);
  assert.equal(await page.evaluate(() => $("messages").scrollTop), held, `${label}: the scroll stays`);
  assert.equal(await page.evaluate(() => window.getSelection().toString()), selected, label);
  await page.evaluate(() => window.getSelection().removeAllRanges());
  await page.unroute(activityPath);
  await page.waitForFunction(() => document.querySelector('.helper-mount [data-child="helper-moss"] .helper-state').textContent.startsWith("Done"),
    null, { timeout: 5000 });
  assert.equal(await page.evaluate(() => $("messages").scrollTop), held, `${label}: the held text and scroll are intact`);

  // A's revision: a reply older than the last one applied changes nothing.
  control = reply(49, [
    {child_id: "helper-rivet", label: "Scout", status: "Running", elapsed_ms: 6000, addressable: true, revision: 2},
    {child_id: "helper-moss", label: "Moss", status: "Done", elapsed_ms: 3100, addressable: false, revision: 3},
    {child_id: "helper-kite", label: "Kite", status: "Done", elapsed_ms: 9000, addressable: false, revision: 4},
  ]);
  await page.route(activityPath, controlRoute);
  await readActivity(page);
  assert.equal(
    await page.evaluate(() => document.querySelector('.helper-mount [data-child="helper-rivet"] .helper-task').textContent),
    "Rivet", `${label}: an older revision is left out`);
  // A delayed empty task GET asked before a Running child arrived changes nothing; an empty answer asked after clears it.
  const taskPath = /\/tasks\/preview-09$/;
  let releaseTask, taskReceived;
  const taskGate = new Promise((done) => { releaseTask = done; });
  const taskRequested = new Promise((done) => { taskReceived = done; });
  await page.route(taskPath, async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    body.task.helpers = {revision: 0, turns: {}};
    taskReceived();
    await taskGate;
    await route.fulfill({ json: body });
  }, {times: 1});
  const delayedTask = page.evaluate(() => fetchSelected());
  await taskRequested;
  control = reply(51, [
    {child_id: "helper-scout", label: "Scout", status: "Running", elapsed_ms: 1000, addressable: true, revision: 5},
  ]);
  await readActivity(page);
  await page.waitForFunction(
    () => document.querySelector('.helper-mount [data-child="helper-scout"] .helper-state')?.textContent.startsWith("Running"),
    null, { timeout: 5000 });
  const delayedDone = page.waitForResponse(taskPath);
  releaseTask();
  await Promise.all([delayedTask, delayedDone]);
  await page.waitForTimeout(100);
  assert.match(await stateText(page, "helper-scout"), /^Running/,
    `${label}: a delayed empty task GET asked before the Running child changes nothing`);
  // A restarted worker holds no helper record and counts from 0 again: an empty answer asked after clears the row.
  control = {...reply(0, []), helpers: {revision: 0, turns: {}}};
  await readActivity(page);
  await page.waitForFunction(() => !document.querySelector('.helper-mount [data-child="helper-scout"]'),
    null, { timeout: 5000 });
  await page.unroute(activityPath);

  // A chat switch during a delayed response: the reply of the chat that was left is dropped by the same checks.
  let release, received;
  const gate = new Promise((done) => { release = done; });
  const requested = new Promise((done) => { received = done; });
  await page.route(activityPath, async (route) => {
    received();
    await gate;
    await route.fulfill({ json: reply(60, [{child_id: "helper-scout", label: "Scout", status: "Running", elapsed_ms: 1000, addressable: true, revision: 5}]) });
  });
  const late = page.evaluate(() => polls.activity.run());
  await requested;
  await page.evaluate(() => selectChat("preview-01"));
  await page.locator("#messages .message").first().waitFor();
  release();
  await late;
  await page.waitForTimeout(300);
  assert.equal(await page.evaluate(() => $("messages").textContent.includes("Scout")), false,
    `${label}: the response of the chat that was left does not land`);
  await page.unroute(activityPath);

  // B: the real fixture routes. The chat is idle, so its reads have stopped; a child that starts on the worker
  // reaches the page only on the refresh button, and the refresh must set the reads going again, because a child
  // runs whatever the parent's flag says.
  await page.evaluate(() => selectChat("preview-01"));
  await page.locator("#messages .message").first().waitFor();
  const turnB = await page.evaluate(() => state.task.turns.at(-1).turn_id);
  await idleActivity(page);
  assert.equal((await fixturePost(page, "fixture/helpers", {
    task_id: "preview-01",
    children: [
      {child_id: "helper-juniper", turn_id: turnB, label: "Juniper", elapsed_ms: 2000, turn: "child-turn-juniper"},
      {child_id: "helper-pebble", turn_id: turnB, label: "Pebble", status: "Done", elapsed_ms: 4000},
    ],
  })).ok, true, label);
  await page.evaluate(() => $("refresh").click()); // The task read seeds the group; the reads must start again.
  assert.ok(await activityRequests(page, "preview-01", 1000) >= 1,
    `${label}: a running child starts the reads again after a refresh`);
  await page.locator(".helper-mount .helper-row").first().waitFor();
  await checkMount(page, label);
  await checkMeasured(page, viewport, label);

  const stopPath = /\/tasks\/preview-01\/helpers\/helper-juniper\/stop/;
  let releaseStop, dispatched;
  const stopGate = new Promise((done) => { releaseStop = done; });
  const stopDispatched = new Promise((done) => { dispatched = done; });
  await page.route(stopPath, async (route) => {
    const response = await route.fetch();
    dispatched(response.status());
    await stopGate;
    await route.fulfill({response});
  }, {times: 1});

  // One Stop, with a pending second press and a terminal reply, on the real route. The answer text is selected
  // first: a tap on Stop that leaves text selected must show its result at once, also here.
  await selectContents(page, ".exchange:has(#activity) .answer");
  await page.evaluate(() => {
    const button = document.querySelector('.helper-mount [data-child="helper-juniper"] .helper-stop');
    button.click();
    button.click(); // The second press of a run whose stop waits adds nothing.
  });
  assert.equal(await stopDispatched, 200, `${label}: the worker accepted the Stop`);
  assert.equal(stops.length, 1, `${label}: one stop request goes out`);
  await page.waitForFunction(() => document.querySelector('.helper-mount [data-child="helper-juniper"] .helper-state').textContent.startsWith("Stopping"));
  assert.equal(await page.evaluate(() => document.querySelector('.helper-mount [data-child="helper-juniper"] .helper-stop').disabled), true,
    `${label}: the action is disabled while the stop waits`);
  assert.equal((await fixturePost(page, "fixture/helpers/end", {task_id: "preview-01", child_id: "helper-juniper"})).ok, true, label);
  await readActivity(page);
  await page.waitForFunction(() => document.querySelector('.helper-mount [data-child="helper-juniper"] .helper-state').textContent.startsWith("Stopped"),
    null, { timeout: 5000 });
  const staleStop = page.waitForResponse(stopPath);
  releaseStop();
  await staleStop;
  const stopped = await stateText(page, "helper-juniper");
  assert.match(stopped, /^Stopped · .+s$/, `${label}: the terminal reply ends the run`);
  await page.evaluate(() => window.getSelection().removeAllRanges());
  await page.waitForTimeout(1200);
  assert.equal(await stateText(page, "helper-juniper"), stopped, `${label}: the final duration holds`);

  // When the last child ends the group folds once, by default, to the total and stopped counts; the owner's choice
  // is kept across the redraws, and a keyboard press works through them.
  assert.equal(await foldSummary(page, ".exchange:has(#activity)"), "2 helpers · 1 stopped", label);
  assert.equal(await partHidden(page, ".helper-mount .helper-rows"), true, `${label}: the group folds once the last child ends`);
  await page.locator(".helper-mount .helper-fold").click();
  assert.equal(await partHidden(page, ".helper-mount .helper-rows"), false, label);
  await readActivity(page); // A redraw with the same snapshot keeps the open choice.
  assert.equal(await partHidden(page, ".helper-mount .helper-rows"), false, `${label}: the open choice survives the redraw`);
  await page.evaluate(() => document.querySelector('.helper-mount [data-control="fold"]').focus());
  await page.keyboard.press("Enter");
  assert.equal(await partHidden(page, ".helper-mount .helper-rows"), true, `${label}: the keyboard closes the group through the redraw`);
  assert.equal(await page.evaluate(() => document.activeElement.dataset.control), "fold", `${label}: the focus stays on the fold through the redraw`);

  // A child that runs again reopens the group, and the reads go on while it runs.
  assert.equal((await fixturePost(page, "fixture/helpers/restart", {
    task_id: "preview-01", child_id: "helper-juniper", turn: "child-turn-juniper-2",
  })).ok, true, label);
  await readActivity(page);
  assert.equal(await partHidden(page, ".helper-mount .helper-rows"), false, `${label}: a child that runs again reopens the group`);
  assert.match(await stateText(page, "helper-juniper"), /^Running/, label);

  // A held button belongs to the run the owner saw, even if its replacement has the same label.
  await selectTask(page, "helper-juniper");
  const priorStops = stops.length;
  assert.equal((await fixturePost(page, "fixture/helpers/restart", {
    task_id: "preview-01", child_id: "helper-juniper", turn: "child-turn-juniper-3",
  })).ok, true, label);
  await readActivity(page);
  await page.evaluate(() => document.querySelector('.helper-mount [data-child="helper-juniper"] .helper-stop').click());
  assert.match(await stateText(page, "helper-juniper"), /^Running/, label);
  await page.evaluate(() => window.getSelection().removeAllRanges());
  await readActivity(page);
  assert.equal(stops.length, priorStops, `${label}: a held Stop cannot interrupt a replacement run`);

  // A reply from a chat that was left cannot clear a newer Stop for the same run after reopening it.
  let releaseOld, releaseNew, oldArrived, newArrived;
  const oldGate = new Promise((done) => { releaseOld = done; });
  const newGate = new Promise((done) => { releaseNew = done; });
  const oldRequest = new Promise((done) => { oldArrived = done; });
  const newRequest = new Promise((done) => { newArrived = done; });
  let stopCount = 0;
  await page.route(stopPath, async (route) => {
    const first = ++stopCount === 1;
    (first ? oldArrived : newArrived)();
    await (first ? oldGate : newGate);
    await route.fulfill({status: 502, json: {ok: false, error: "The helper could not be stopped.", retryable: true}});
  });
  await page.locator('.helper-mount [data-child="helper-juniper"] .helper-stop').click();
  await oldRequest;
  await page.evaluate(() => selectChat("preview-09"));
  await page.locator("#messages .message").first().waitFor();
  await page.evaluate(() => selectChat("preview-01"));
  await page.locator('.helper-mount [data-child="helper-juniper"] .helper-stop').click();
  await newRequest;
  const oldResponse = page.waitForResponse(stopPath);
  releaseOld();
  await oldResponse;
  await page.waitForTimeout(100);
  assert.match(await stateText(page, "helper-juniper"), /^Stopping/, `${label}: the old reply leaves the new Stop pending`);
  assert.equal(await page.locator('.helper-mount [data-child="helper-juniper"] .helper-stop').isDisabled(), true, label);
  const newResponse = page.waitForResponse(stopPath);
  releaseNew();
  await newResponse;
  await page.locator('.helper-mount [data-child="helper-juniper"] .helper-error').waitFor();
  await page.unroute(stopPath);

  // The failure of one stop, answered by the check itself: the row shows the worker's word, and the action comes
  // back only when the word says a retry may work.
  let stopReply = {ok: false, error: "The helper could not be stopped.", retryable: true};
  await page.route(stopPath, (route) => route.fulfill({ status: stopReply.retryable ? 502 : 409, json: stopReply }));
  // A message queued in the open chat raises state.generation while a stop is out: its reply must still land.
  const pressStop = () => page.evaluate(() => {
    document.querySelector('.helper-mount [data-child="helper-juniper"] .helper-stop').click();
    state.generation++;
  });
  await pressStop();
  await page.locator('.helper-mount [data-child="helper-juniper"] .helper-error').waitFor();
  assert.equal(await page.evaluate(() =>
    document.querySelector('.helper-mount [data-child="helper-juniper"] .helper-error').textContent),
    "The helper could not be stopped.", label);
  assert.equal(await page.evaluate(() =>
    document.querySelector('.helper-mount [data-child="helper-juniper"] .helper-stop').disabled), false,
    `${label}: the action comes back when a retry may work`);
  // A proxy's own error page is no word of the worker, so the action comes back.
  await page.route(stopPath, (route) => route.fulfill({status: 502, contentType: "text/html", body: "<h1>Bad gateway</h1>"}), {times: 1});
  await pressStop();
  await page.locator('.helper-mount [data-child="helper-juniper"] .helper-error').filter({hasText: "HTTP 502"}).waitFor();
  assert.equal(await page.locator('.helper-mount [data-child="helper-juniper"] .helper-stop').isDisabled(), false, label);
  stopReply = {ok: false, error: "The helper could not be stopped.", retryable: false};
  await pressStop();
  await page.locator('.helper-mount [data-child="helper-juniper"] .helper-error').waitFor();
  assert.equal(await page.locator('.helper-mount [data-child="helper-juniper"] .helper-stop').isDisabled(), true, label);
  // That refusal is out of date once another stop waits: when it fails too, the worker's retry brings the action back.
  // The snapshots keep the revision, so the real reads that follow still land.
  const shown = await page.evaluate(() => ({turnId: state.activity.turnId, helpers: state.helperSnapshots.get(state.id)}));
  const juniper = shown.helpers.turns[shown.turnId].find((row) => row.child_id === "helper-juniper");
  const readsPath = /\/tasks\/preview-01\/activity/;
  await page.route(readsPath, (route) =>
    route.fulfill({ json: { ok: true, turn_id: shown.turnId, seq: 0, steps: [], running: false, helpers: shown.helpers } }));
  // A fast failure may arrive before the first poll sees the other page's pending interrupt.
  juniper.stop_error = {error: "The stop did not work.", retryable: true};
  await readActivity(page);
  assert.equal(await page.locator('.helper-mount [data-child="helper-juniper"] .helper-stop').isDisabled(), false, label);
  delete juniper.stop_error;
  await readActivity(page);
  await pressStop();
  await page.locator('.helper-mount [data-child="helper-juniper"] .helper-error').waitFor();
  assert.equal(await page.locator('.helper-mount [data-child="helper-juniper"] .helper-stop').isDisabled(), true, label);
  await page.unroute(stopPath);
  juniper.status = "Stopping";
  await readActivity(page);
  Object.assign(juniper, {status: "Running", stop_error: {error: "The stop did not work.", retryable: true}});
  await readActivity(page);
  assert.equal(await page.locator('.helper-mount [data-child="helper-juniper"] .helper-stop').isDisabled(), false, label);
  await page.unroute(readsPath);

  // The reads stop when the parent and all children settle: no read goes out any more, and the group stays folded.
  assert.equal((await fixturePost(page, "fixture/helpers/end", {task_id: "preview-01", child_id: "helper-juniper", status: "Done"})).ok, true, label);
  await readActivity(page);
  await idleActivity(page);
  assert.equal(await activityRequests(page, "preview-01", 2200), 0, `${label}: the reads stop when the parent and all children settle`);
  assert.equal(await foldSummary(page, ".exchange:has(#activity)"), "2 helpers · 0 stopped", label);

  // The open choice belongs to the originating exchange and survives a chat switch.
  await page.locator(".helper-mount .helper-fold").click();
  assert.equal(await partHidden(page, ".helper-mount .helper-rows"), false, label);
  await page.evaluate(() => selectChat("preview-09"));
  await page.locator("#messages .message").first().waitFor();
  await page.evaluate(() => selectChat("preview-01"));
  await page.locator(".helper-mount .helper-row").first().waitFor();
  assert.equal(await partHidden(page, ".helper-mount .helper-rows"), false,
    `${label}: reopening the chat keeps the exchange open`);
  } finally {
    // Let go of a held message if a check failed before its release, and clear the rows this check seeded.
    if (parentHeld) await fixturePost(page, "fixture/release", {}).catch(() => {});
    await clearSeeds();
    await context.close();
  }
}

// Where a user is in a running answer when an activity read comes, and where that read may put them. `above` is the
// distance in pixels to the end of the chat; `grows` says whether the read brings more helpers.
const PLACES = [
  {name: "at the end, more helpers", above: 0, grows: true, atEnd: true},
  {name: "a little above the end, the same helpers", above: 60, grows: false, atEnd: false},
  {name: "a little above the end, more helpers", above: 60, grows: true, atEnd: false},
  {name: "at the top, more helpers", above: Infinity, grows: true, atEnd: false},
];

/**
 * Check the place of a user in a running answer while its group grows, with the real heights of the page. The chat is
 * mocked here: a long earlier answer, then a running exchange whose group is in view with other text above it, so
 * the browser's own scroll anchoring does not move the page along.
 */
async function checkGrowth(browser, output, errors, viewport) {
  const size = `${viewport.width}x${viewport.height}`;
  const time = new Date(Date.UTC(2026, 11, 1, 12)).toISOString();
  const [id, turnId] = ["chat-growth", "2".padStart(32, "0")];
  const turn = {message: "Which lights are off?", created_at: time, updated_at: time};
  const task = {
    task_id: id, title: "Porch lights", status: "running", created_at: time, updated_at: time, summary: "", question: "",
    pinned: false, archived: false, unread: false, can_continue: true, permission_required: false,
    history_incomplete: false, current_turn_id: turnId, queued_message: null,
    turns: [
      {...turn, turn_id: "1".padStart(32, "0"), status: "completed",
        summary: Array.from({length: 60}, (_, n) => `Invented light ${n + 1} is off.`).join("\n\n")},
      {...turn, turn_id: turnId, status: "running", summary: ""},
    ],
  };
  let helpers = {revision: 0, turns: {}};
  const context = await browser.newContext({ viewport });
  try {
    const page = await context.newPage();
    page.on("pageerror", (error) => errors.push(error.message));
    await page.route(/\/preview\/tasks(\?|\/)/, (route) => {
      const [, chat, action] = new URL(route.request().url()).pathname.split("/tasks")[1].split("/");
      if (!chat)
        return route.fulfill({ json: { ok: true, tasks: [task], total: 1, next_offset: null, queue: [],
          active_task_id: id, active_task_ids: [id], full: false } });
      if (action === "activity")
        return route.fulfill({ json: { ok: true, turn_id: turnId, seq: 0, steps: [], running: true, elapsed_ms: 1000, helpers } });
      return route.fulfill({ json: { ok: true, task } });
    });
    /** Give the running exchange these helpers and wait until the page shows them. */
    const show = async (names) => {
      const revision = helpers.revision + 1;
      helpers = {revision, turns: {[turnId]: names.map((name) => ({
        child_id: `helper-${name.toLowerCase()}`, label: name, status: "Running", elapsed_ms: 1000, addressable: true, revision: 1,
      }))}};
      await readActivity(page);
      await page.waitForFunction((revision) => state.helperSnapshots.get(state.id)?.revision === revision, revision);
      // Two frames, so that the browser's own scroll anchoring has had its turn too.
      await page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
      assert.equal(await page.locator(".helper-row").count(), names.length, size);
    };
    const place = () => page.evaluate(() => {
      const area = $("messages");
      return {top: area.scrollTop, height: area.scrollHeight, below: area.scrollHeight - area.scrollTop - area.clientHeight};
    });
    await page.goto("http://127.0.0.1:9137/preview/");
    await page.waitForFunction(() => state.catalog && state.chats.length === 1);
    await page.evaluate((id) => selectChat(id), id);
    await page.locator("#pending").waitFor();
    for (const {name, above, grows, atEnd} of PLACES) {
      const label = `at ${size}, ${name}`;
      await show(["Rivet"]);
      await page.evaluate((above) => {
        const area = $("messages");
        area.scrollTop = above === null ? 0 : area.scrollHeight - area.clientHeight - above;
      }, above === Infinity ? null : above);
      const before = await place();
      await show(grows ? ["Rivet", "Moss", "Kite", "Scout", "Juniper"] : ["Rivet"]);
      const after = await place();
      if (atEnd) await page.screenshot({ path: path.join(output, `helpers-end-${size}.png`), animations: "disabled" });
      assert.equal(after.height > before.height, grows, `${label}: the height of the chat`);
      if (atEnd) assert.ok(after.below <= 1, `${label}: the end is ${after.below} px below the edge`);
      else assert.equal(after.top, before.top, `${label}: the page stays where the user is`);
    }
  } finally {
    await context.close();
  }
}

/** Run the Helpers checks at every viewport of the table; page errors go to the caller's list. */
async function testHelpers(browser, output, errors) {
  for (const viewport of [{width: 390, height: 844}, {width: 1280, height: 900}])
    await checkGrowth(browser, output, errors, viewport);
  for (const viewport of VIEWPORTS) await checkHelpers(browser, errors, viewport);
}

module.exports = testHelpers;
