// Run against web_fixture.py with Playwright available on NODE_PATH.
// Both ways a text reaches a chat that already works, on the worker's own routes: a waiting message promoted into the
// running turn with Send now, and a correction of a message that was already sent. The fixture serves the exchanges on
// a stand-in for the Codex program that holds its reply until this check ends it, so the promotion happens in a turn
// that really runs. Every text below is invented and stays in the two chats this run makes and removes; nothing leaves
// the machine, and no conversation of a household is read.
const assert = require("node:assert/strict");
const { isDeepStrictEqual } = require("node:util");

// The texts of the run. FIRST is the message whose reply is held, ADDED the text promoted into that running turn,
// CORRECTED the text that replaces FIRST in a new exchange, and OTHER the message of the second chat.
const FIRST = "List the invented garden lights for me";
const ADDED = "Add the shed light as well";
const CORRECTED = "List the invented garden lamps for me instead";
const OTHER = "A message of its own in the other chat";
const DELIVERED = "delivered to the running turn";
const DELIVERED_LABEL = "Delivered to the running turn";

// What the stand-ins received after each step of the run: the turns each exchange started, the texts added to the
// running turn, and whether a turn was still open. A turn of an exchange carries the whole message the worker wrote,
// so an expected turn text only has to be part of it. One table, checked in order.
const RECEIVED = [
  { after: "the reply of the first message is held",
    stands: [{ turns: [FIRST], steered: [], open_turn: true }] },
  { after: "the waiting text is promoted into the running turn",
    stands: [{ turns: [FIRST], steered: [ADDED], open_turn: true }] },
  { after: "the same delivery is submitted a second time",
    stands: [{ turns: [FIRST], steered: [ADDED], open_turn: true }] },
  { after: "the held reply is ended",
    stands: [{ turns: [FIRST], steered: [ADDED], open_turn: false }] },
  { after: "the correction of the sent message runs",
    stands: [{ turns: [FIRST], steered: [ADDED], open_turn: false },
             { turns: [CORRECTED], steered: [], open_turn: false }] },
  { after: "the other chat sends its own message",
    stands: [{ turns: [FIRST], steered: [ADDED], open_turn: false },
             { turns: [CORRECTED], steered: [], open_turn: false },
             { turns: [OTHER], steered: [], open_turn: false }] },
];

// What the page shows for both chats after a reload: every exchange with its sent messages, whether it is marked as a
// correction, the texts added to a running turn with their delivery state, and its answer. One table, checked once.
function history(answer) {
  return {
    sent_chat: [
      { messages: [FIRST], correction: false, steered: [[ADDED, DELIVERED, DELIVERED_LABEL]], answers: [answer] },
      { messages: [CORRECTED], correction: true, steered: [], answers: [answer] },
    ],
    other_chat: [{ messages: [OTHER], correction: false, steered: [], answers: [answer] }],
  };
}

/** Drop the thread id of every stand-in, which the fixture names, and keep what the check compares. */
function standsOf(report) {
  return (report.stands || []).map(({ turns, steered, open_turn }) => ({ turns, steered, open_turn }));
}

/** Whether the stands received what one row of RECEIVED expects. */
function matches(want, stands) {
  return stands.length === want.length && stands.every((stand, at) => {
    const expected = want[at];
    return stand.open_turn === expected.open_turn && isDeepStrictEqual(stand.steered, expected.steered) &&
      stand.turns.length === expected.turns.length &&
      expected.turns.every((text, index) => stand.turns[index].includes(text));
  });
}

/** One run: hold a reply, promote a waiting text, let the turn end, correct a sent message, and reload. */
async function checkSendNow(browser, errors) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  page.setDefaultTimeout(20000);
  // The errors of this page join the ones of the suite, and are counted here so a failure names this flow.
  const thrown = [];
  page.on("pageerror", (error) => {
    errors.push(error.message);
    thrown.push(error.message);
  });
  /** Call one fixture route with a JSON body and give back its answer. */
  const post = (path, body) => page.evaluate(async ({ path, body }) => {
    const response = await fetch(path, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    return response.json();
  }, { path, body });
  const received = () => page.evaluate(() => fetch("fixture/app-server").then((response) => response.json()));
  /** Wait until the stand-ins received what this step expects, and give back the whole report. */
  const expect = async (step, want) => {
    let stands = standsOf(await received());
    for (let wait = 0; wait < 100 && !matches(want, stands); wait++) {
      await page.waitForTimeout(100);
      stands = standsOf(await received());
    }
    assert.ok(matches(want, stands),
      `${step}: the stand-ins received ${JSON.stringify(stands)}, expected ${JSON.stringify(want)}`);
    return received();
  };
  /** Send a text in the open chat with the button beside Send now, which holds it while the chat works. */
  const sendText = async (text) => {
    await page.locator("#message").fill(text);
    await page.locator("#send").click();
  };

  await page.goto("http://127.0.0.1:9137/preview/");
  await page.locator(".chat-row").first().waitFor();
  // The exchanges of this run go on stand-ins that hold their reply, from the next exchange on.
  const setup = await post("fixture/app-server", { on: true });
  assert.equal(setup.ok, true, "the exchanges were not taken over by the stand-ins");

  // 1. A message whose reply stays open.
  await page.locator("#new-chat").click();
  await sendText(FIRST);
  await page.waitForFunction(() => state.id && state.task?.status === "running");
  const sent_chat = await page.evaluate(() => state.id);
  await expect(RECEIVED[0].after, RECEIVED[0].stands);

  // 2. A waiting message promoted into that running turn, and the same delivery submitted a second time.
  await sendText(ADDED);
  await page.locator("#queued-steer").waitFor();
  await page.waitForFunction(() => !document.querySelector("#queued-steer").disabled);
  const turn = await page.evaluate(() => state.task.current_turn_id);
  await page.locator("#queued-steer").click();
  await page.locator(`.steered-entry[data-steer-state="${DELIVERED}"] .steer-state`).waitFor();
  assert.equal((await page.locator(".steered-entry .steer-state").first().textContent()).trim(), DELIVERED_LABEL);
  assert.equal(await page.evaluate(() => Boolean(state.task?.queued_message)), false,
    "the promoted message is no longer waiting");
  await expect(RECEIVED[1].after, RECEIVED[1].stands);
  // A second submission of the delivery that landed answers with that delivery, and the stand-in hears nothing more.
  const repeated = await page.evaluate(async ({ task, turn, text }) => {
    const node = document.querySelector(".steered-entry");
    const response = await fetch(`tasks/${encodeURIComponent(task)}/steer`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        turn_id: turn, submission_id: node?.dataset.submissionId || "", text,
      }),
    });
    return { status: response.status, body: await response.json() };
  }, { task: sent_chat, turn, text: ADDED });
  assert.deepEqual([repeated.status, repeated.body.state, repeated.body.text], [200, DELIVERED, ADDED],
    "a second submission of one delivery answers with that delivery");
  await expect(RECEIVED[2].after, RECEIVED[2].stands);

  // 3. The held reply ends, and the chat finishes with the answer.
  assert.deepEqual(await post("fixture/app-server/release", {}), { released: true }, "no reply was held");
  await expect(RECEIVED[3].after, RECEIVED[3].stands);
  await page.waitForFunction(() => state.task?.status === "completed");
  const answer = page.locator("#messages .answer > .message").first();
  await answer.waitFor();
  assert.equal((await answer.textContent()).trim(), setup.answer);

  // 4. The message that was sent is corrected in a new exchange; the original stays in the history.
  await page.locator("#messages .exchange").first().locator(".correct-button").click();
  await page.locator("#correction-line").waitFor();
  await sendText(CORRECTED);
  await page.waitForFunction(() => state.task?.turns?.length === 2 && state.task.status === "completed");
  await expect(RECEIVED[4].after, RECEIVED[4].stands);

  // 5. A second chat, whose message must reach no exchange of the first chat.
  await page.locator("#new-chat").click();
  await sendText(OTHER);
  await page.waitForFunction(() => state.id && state.task?.turns?.length === 1 && state.task.status === "completed");
  const other_chat = await page.evaluate(() => state.id);
  const report = await expect(RECEIVED[5].after, RECEIVED[5].stands);
  assert.ok(report.stands.slice(0, 2).every((stand) => !stand.turns.join("\n").includes(OTHER)),
    "a message reached another chat");
  assert.equal(report.stands.reduce((sum, stand) => sum + stand.steered.length, 0), 1,
    "a text was delivered to a running turn more than once");

  // 6. After a reload the history shows what was sent: the added text under the turn it joined, the correction beside
  // the message it corrects, and both answers.
  await page.reload();
  await page.locator(".chat-row").first().waitFor();
  const shown = await page.evaluate(async ({ sent_chat, other_chat }) => {
    const ofChat = async (id) => {
      await selectChat(id);
      let waited = 0;
      while ((state.loading || state.task?.task_id !== id) && waited++ < 100) await new Promise((done) => setTimeout(done, 20));
      return [...document.querySelectorAll("#messages .exchange")].map((exchange) => ({
        messages: [...exchange.querySelectorAll(":scope > .message.user")].map((node) => node.textContent.trim()),
        correction: Boolean(exchange.querySelector(":scope > .correction-label")),
        steered: [...exchange.querySelectorAll(":scope > .steered-entry")].map((node) => [
          node.querySelector(":scope > .message.user").textContent.trim(), node.dataset.steerState,
          node.querySelector(":scope > .steer-state").textContent.trim(),
        ]),
        answers: [...exchange.querySelectorAll(":scope > .answer > .message")].map((node) => node.textContent.trim()),
      }));
    };
    return { sent_chat: await ofChat(sent_chat), other_chat: await ofChat(other_chat) };
  }, { sent_chat, other_chat });
  assert.deepEqual(shown, history(setup.answer));

  // Leave the fixture as it was: the chats of this run are gone, and the exchanges run as they did before.
  const left = await page.evaluate(async (ids) => {
    const statuses = [];
    for (const id of ids) {
      // A chat a runner has not let go of yet answers 409, as the page's own delete waits it out.
      let status = 0;
      for (let attempt = 0; attempt < 20 && status !== 200; attempt++) {
        status = (await fetch(`tasks/${encodeURIComponent(id)}`, { method: "DELETE" })).status;
        if (status !== 200) await new Promise((done) => setTimeout(done, 250));
      }
      statuses.push(status);
    }
    return statuses;
  }, [sent_chat, other_chat]);
  assert.deepEqual(left, [200, 200], "the chats of this run are gone");
  await post("fixture/app-server", { on: false });
  assert.deepEqual(await received(), { holds: false, stands: [] }, "the fixture is put back");
  // The fixture is really put back: the exchange after this run runs on the fixture's own simulated runner,
  // the one the checks that follow this flow expect. The real runner would refuse the launch, as it has no
  // Codex program on this machine.
  const text = "A message after the stand-ins are off";
  const restored = await page.evaluate(async ({ text }) => {
    const created = await (await fetch("tasks", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ prompt: text }),
    })).json();
    const id = created.task_id;
    let task;
    for (let attempt = 0; attempt < 100; attempt++) {
      task = (await (await fetch(`tasks/${encodeURIComponent(id)}`)).json()).task;
      if (task && task.status === "completed") break;
      await new Promise((done) => setTimeout(done, 100));
    }
    const outcome = { status: task ? task.status : "", summary: task ? String(task.summary || "") : "" };
    await fetch(`tasks/${encodeURIComponent(id)}`, { method: "DELETE" });
    return outcome;
  }, { text });
  assert.deepEqual(restored, { status: "completed",
    summary: `Preview response: ${text}` }, "the fixture did not come back to its own runner");
  assert.deepEqual(thrown, [], "page errors");
  await page.close();
}

module.exports = checkSendNow;
