// Run against web_fixture.py. Remote Control traffic is scripted at the two chat read routes.
const assert = require("node:assert/strict");
const { chromium } = require("playwright");

const CHAT = "preview-02";
const OTHER_CHAT = "preview-01";
const TURN = "2".repeat(32);
const MESSAGE = "A message from Remote Control";
const REPLY = "The shared reply";

async function check(browser, viewport, initiallyPossible) {
  const page = await browser.newPage({ viewport });
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  let stage = 0;
  let reads = 0;
  let hold;
  await page.route(`**/tasks/${CHAT}`, async route => {
    const upstream = await route.fetch();
    const data = await upstream.json();
    reads++;
    const wait = hold;
    if (wait) {
      hold = null;
      wait.arrived();
      await wait.release;
    }
    data.task.shared_possible = initiallyPossible || stage > 0;
    data.task.shared_live = stage > 0; // Poll also while the socket is reconnecting.
    if (stage) data.task.turns.push({
      turn_id: TURN, shared_source: "remote", shared_steps: 1, shared_steps_version: stage,
      status: stage === 1 ? "running" : "completed", created_at: "2026-01-01T00:00:00Z",
      shared_inputs: [{ id: "remote-input", text: MESSAGE }], summary: stage === 1 ? "" : REPLY,
    });
    await route.fulfill({ response: upstream, json: data });
    wait?.delivered();
  });
  await page.route(`**/tasks/${CHAT}/activity?turn=${TURN}`, route => route.fulfill({
    json: { ok: true, turn_id: TURN, running: stage === 1, seq: 1, total: 1,
      steps: [{ id: "step", seq: 1, index: 1, kind: "command", status: stage === 1 ? "running" : "done",
        text: stage === 1 ? "Checking a file" : "Checked a file" }] },
  }));
  try {
    await page.clock.install();
    await page.goto("http://127.0.0.1:9137/preview/");
    await page.evaluate(id => selectChat(id), CHAT);
    const readBefore = reads;
    stage = 1;
    if (!initiallyPossible) await page.clock.fastForward(60000);
    await page.getByText(MESSAGE, { exact: true }).waitFor({ timeout: 10000 });
    const exchange = page.locator(".exchange").filter({ hasText: MESSAGE });
    await exchange.locator(".activity-toggle").click();
    await exchange.getByText("Checking a file", { exact: true }).waitFor();
    stage = 2;
    await page.getByText(REPLY, { exact: true }).waitFor({ timeout: 10000 });
    await exchange.getByText("Checked a file", { exact: true }).waitFor();
    assert.ok(reads > readBefore);

    await page.reload();
    await page.getByText(REPLY, { exact: true }).waitFor();
    await exchange.locator(".activity-toggle").click();
    await exchange.getByText("Checked a file", { exact: true }).waitFor();

    let release;
    let arrived;
    let delivered;
    const responseHeld = new Promise(resolve => { arrived = resolve; });
    const responseDelivered = new Promise(resolve => { delivered = resolve; });
    hold = { arrived, delivered, release: new Promise(resolve => { release = resolve; }) };
    await page.evaluate(() => {
      Object.defineProperty(document, "hidden", { configurable: true, value: true });
      document.dispatchEvent(new Event("visibilitychange"));
      delete document.hidden;
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await responseHeld;
    await page.evaluate(id => selectChat(id), OTHER_CHAT);
    release();
    await responseDelivered;
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.equal(await page.getByText(MESSAGE, { exact: true }).count(), 0);
    assert.deepEqual(errors, []);
  } finally {
    await page.close();
  }
}

(async () => {
  const browser = await chromium.launch();
  try {
    for (const viewport of [{ width: 390, height: 844 }, { width: 1440, height: 900 }])
      for (const initiallyPossible of [true, false])
        await check(browser, viewport, initiallyPossible);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
