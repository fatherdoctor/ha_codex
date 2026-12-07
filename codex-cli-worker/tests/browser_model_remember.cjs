// A new chat starts on the model last chosen in the picker, as in the ChatGPT desktop app, against web_fixture.py.
// 1. A model chosen for a new chat is still chosen after a reload, and on another device.
// 2. The reset button returns new chats to the add-on default.
// 3. With the Reasoning effort option set, a level chosen in a saved chat is not sent by the next new chat.
// 4. The reset button clears Fast for new chats.
// The test ends with no remembered choice, so the checks that run after it see the fixture as it started.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const base = "http://127.0.0.1:9137/preview/";

/** Open the page in a fresh browser context, which remembers no chat and so opens a new one; wait for the picker. */
async function openNewChat(page) {
  await page.goto(base);
  await page.locator(".chat-row").first().waitFor({ state: "attached" });
  await page.waitForFunction(
    () => !document.querySelector("#picker-button").disabled,
  );
}
/** Wait until the chip names the model label. */
async function chipShows(page, label) {
  await page.waitForFunction(
    (label) => document.querySelector("#picker-model").textContent === label,
    label,
    { timeout: 5000 },
  );
}
/** Choose a model in the picker and wait until the choice is saved. */
async function chooseModel(page, label) {
  await page.locator("#picker-button").click();
  await page.locator("#effort-model").click();
  await page
    .locator("#model-options .model-option")
    .filter({ has: page.getByText(label, { exact: true }) })
    .click();
  await page.waitForFunction(
    (label) =>
      document.querySelector("#picker-model").textContent === label &&
      !document.querySelector("#picker-button").disabled,
    label,
  );
  await page.keyboard.press("Escape");
}
/** Press the reset button of the picker and wait until it is saved. */
async function reset(page) {
  await page.locator("#picker-button").click();
  await page.locator("#effort-reset").click();
  await page.waitForFunction(
    () => !document.querySelector("#picker-button").disabled,
  );
  await page.keyboard.press("Escape");
}
/** Send a request to the worker as the page does; options go through the fixture's own route. */
async function worker(page, path, body) {
  return page.evaluate(
    ([path, body]) =>
      fetch(path, {
        method: body ? "POST" : "GET",
        headers: { Authorization: "Bearer preview-only", "Content-Type": "application/json" },
        body: body ? JSON.stringify(body) : undefined,
      }).then((r) => r.json()),
    [path, body],
  );
}
/** Move the open picker's level slider to its highest level and wait until the choice is saved. */
async function chooseHighestLevel(page) {
  await page.locator("#picker-button").click();
  await page.evaluate(() => {
    const slider = document.querySelector("#effort-slider");
    slider.value = slider.max;
    slider.dispatchEvent(new Event("input"));
    slider.dispatchEvent(new Event("change"));
  });
  await page.waitForFunction(
    () => !document.querySelector("#picker-button").disabled,
  );
  await page.keyboard.press("Escape");
}
/** Click New chat, send a message and return the chat_settings of the request; the request never reaches the worker. */
async function sentSettings(page) {
  let sent = null;
  await page.route("**/preview/tasks", (route) => {
    if (route.request().method() !== "POST") return route.continue();
    sent = route.request().postDataJSON().chat_settings;
    return route.abort();
  });
  await page.locator("#new-chat").click();
  await page.waitForFunction(
    () => !document.querySelector("#picker-button").disabled,
  );
  await page.locator("#message").fill("Which level do you run on?");
  await page.locator("#send").click();
  for (let wait = 0; sent === null && wait < 50; wait += 1)
    await page.waitForTimeout(100);
  await page.unroute("**/preview/tasks");
  return sent;
}

(async () => {
  const browser = await chromium.launch({
    headless: true,
    args: ["--no-sandbox", "--disable-dev-shm-usage"],
  });
  const errors = [];
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
    page.on("pageerror", (error) => errors.push(error.message));
    await openNewChat(page);
    // An earlier check may have left a choice; start from the add-on default.
    await reset(page);
    const { default_model: defaultId, models } = await page.evaluate(() =>
      fetch("chat-options", { headers: { Authorization: "Bearer preview-only" } }).then((r) => r.json()),
    );
    const defaultLabel = models.find((model) => model.id === defaultId).label;
    const other = models.find((model) => model.id !== defaultId).label;
    await chipShows(page, defaultLabel);

    // 1. The choice stays for new chats, after a reload and on another device.
    await chooseModel(page, other);
    await page.reload();
    await page.locator(".chat-row").first().waitFor({ state: "attached" });
    await chipShows(page, other);
    const phone = await browser.newPage({ viewport: { width: 390, height: 800 } });
    phone.on("pageerror", (error) => errors.push(error.message));
    await openNewChat(phone);
    await chipShows(phone, other);
    await phone.close();

    // 2. The reset button returns new chats to the default.
    await reset(page);
    await chipShows(page, defaultLabel);
    await page.reload();
    await page.locator(".chat-row").first().waitFor({ state: "attached" });
    await chipShows(page, defaultLabel);

    // 3. The Reasoning effort option sets the level of a new chat, whatever a saved chat chose, in the same tab.
    assert.deepEqual(await worker(page, "fixture/options", { reasoning_effort_choice: "low" }), { ok: true });
    try {
      await page.reload();
      await page.locator(".chat-row").first().click();
      await page.waitForFunction(
        () => !document.querySelector("#picker-button").disabled,
      );
      await chooseHighestLevel(page);
      const offered = (await worker(page, "chat-options")).new_chat_settings;
      assert.equal(offered.reasoning_effort, null);
      const sent = await sentSettings(page);
      assert.ok(sent, "the new chat sent no request");
      assert.equal(sent.reasoning_effort, null);
    } finally {
      await worker(page, "fixture/options", {});
    }

    // 4. The reset button clears Fast for new chats.
    await page.reload();
    await page.locator(".chat-row").first().waitFor({ state: "attached" });
    await page.waitForFunction(
      () => !document.querySelector("#picker-button").disabled,
    );
    await page.locator("#picker-button").click();
    await page.locator("#effort-fast").click();
    await page.waitForFunction(
      () => !document.querySelector("#picker-button").disabled,
    );
    await page.keyboard.press("Escape");
    assert.equal((await worker(page, "chat-options")).new_chat_settings.fast, true);
    await reset(page);
    assert.deepEqual((await worker(page, "chat-options")).new_chat_settings, {
      model: null,
      reasoning_effort: null,
      fast: null,
    });
    assert.deepEqual(errors, []);
    console.log(
      "PASS: a new chat starts on the last model chosen (reload, second device), follows the Reasoning effort " +
        "option over a saved chat's level, and the reset button clears the choice and Fast.",
    );
  } finally {
    await browser.close();
  }
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
