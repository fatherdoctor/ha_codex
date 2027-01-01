// A permission mode picked in an older idle chat changes only the mode, against web_fixture.py and its real save routes.
// Chats A and B get different choices, B last. A's mode is then changed in the page. After a reload A still has its own
// model, level and Fast choice, and a new chat starts on B's choice with A's mode.
// The test puts back what it changed, so the checks that run after it see the fixture as it started.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const base = "http://127.0.0.1:9137/preview/";
const NOTHING = { model: null, reasoning_effort: null, fast: null };
const MODE = "read-only";

/** Send a request to the worker as the page does; a refused request throws. */
const worker = (page, path, body) => page.evaluate(([path, body]) => api(path, body), [path, body ?? undefined]);
/** Save settings of a chat with the page's own route. */
const save = (page, id, body) => worker(page, `tasks/${id}/settings`, body);
/** Wait until the page has started: the list and the chat options are there, and no chat is loading. */
async function started(page) {
  await page.locator(".chat-row").first().waitFor({ state: "attached" });
  await page.waitForFunction(() => state.catalog && !document.querySelector("#picker-button").disabled);
}
/** Open a chat, or a new one for null, and wait until its choices can be changed. */
async function open(page, id) {
  await page.evaluate((id) => selectChat(id), id);
  await page.waitForFunction(
    (id) =>
      state.id === id &&
      (id === null || state.task?.task_id === id) &&
      !document.querySelector("#permission-button").disabled,
    id,
  );
}
/** The choices the page shows and would send with the next message of the open chat. */
const shown = (page) =>
  page.evaluate(() => ({ settings: { ...selectedSettings() }, mode: selectedPermissionMode() }));

/** Simulate a failed defaults write while letting the fixture save the chat. */
async function checkSaveWarnings(page, id, model, initial) {
  const cases = [
    {
      button: "#permission-button",
      choice: `[data-mode="${MODE}"]`,
      dialog: "#permissions-dialog",
      name: "permission mode",
      saved: (current) => current.mode === MODE,
    },
    {
      button: "#picker-button",
      choice: `[data-model="${model.id}"]`,
      dialog: "#model-popover",
      name: "model picker settings",
      saved: (current) => current.settings.model === model.id,
    },
  ];
  const defaults = {
    chat_settings: initial.new_chat_settings || NOTHING,
    permission_mode: initial.new_chat_permission_mode,
  };
  const path = `**/preview/tasks/${id}/settings`;
  for (const test of cases) {
    await open(page, id);
    await page.route(path, async (route) => {
      const response = await route.fetch();
      const data = await response.json();
      assert.ok(data.ok);
      await worker(page, "chat-options/new-chat", defaults);
      await route.fulfill({
        response,
        json: { ...data, warning: `Could not carry over the ${test.name}. Try again in New chat.` },
      });
    }, { times: 1 });
    await page.locator(test.button).click();
    await page.locator(test.choice).click();
    await page.locator(`${test.button}:enabled`).waitFor();
    if (await page.locator(test.dialog).isVisible()) await page.keyboard.press("Escape");
    await page.locator(test.dialog).waitFor({ state: "hidden" });
    const notice = page.locator("#error");
    await notice.waitFor({ state: "visible" });
    const warning = await notice.textContent();
    assert.match(warning, new RegExp(test.name, "i"));
    assert.match(warning, /new chat/i);
    assert.ok(test.saved(await shown(page)), "the saved choice is still selected");

    await open(page, null);
    assert.ok(!test.saved(await shown(page)), "New chat still uses its previous default");
    await page.locator(test.button).click();
    await page.locator(test.choice).click();
    if (test.button === "#permission-button") await page.locator(test.dialog).waitFor({ state: "hidden" });
    await page.locator(`${test.button}:enabled`).waitFor();
    if (await page.locator(test.dialog).isVisible()) await page.keyboard.press("Escape");
    assert.ok(test.saved(await shown(page)), "making the choice in New chat succeeds");
    await worker(page, "chat-options/new-chat", defaults);
  }
}

/** A saved mode still applies when the readback fails. */
async function checkFreshDefaults(page, id) {
  const optionsPath = "**/preview/chat-options";
  const tasksPath = "**/preview/tasks";
  const permission = page.locator("#permission-button");
  const message = page.locator("#message");
  const send = page.locator("#send");
  const notice = page.locator("#error");

  for (const { failedReads, openingFails } of [
    { failedReads: 1, openingFails: false },
    // Fail the readback, the read on opening, and the first Send attempt.
    { failedReads: 3, openingFails: true },
  ]) {
    await save(page, id, { permission_mode: "default" });
    await page.reload();
    await started(page);
    await open(page, id);
    await permission.click();
    const choice = page.locator(`[data-mode="${MODE}"]`);
    const expectedLabel = await choice.locator("strong").textContent();
    let remaining = failedReads;
    const sent = [];
    await page.route(optionsPath, (route) => {
      if (!remaining) return route.continue();
      remaining--;
      return route.fulfill({ status: 503, json: { ok: false, error: "Unavailable" } });
    });
    await page.route(tasksPath, (route) => {
      if (route.request().method() !== "POST") return route.continue();
      sent.push(route.request().postDataJSON());
      return route.fulfill({ json: { ok: true, task_id: id, status: "in_queue" } });
    });

    try {
      await choice.click();
      await page.locator("#permissions-dialog").waitFor({ state: "hidden" });
      await page.locator("#new-chat").click();
      const prompt = "Check the new chat mode.";
      await message.fill(prompt);
      if (openingFails) {
        await notice.waitFor({ state: "visible" });
        assert.ok(await permission.isDisabled(), "the stale permission mode cannot be picked");
        await send.click();
        await page.locator("#send:enabled").waitFor();
        await notice.waitFor({ state: "visible" });
        assert.equal(sent.length, 0, "a failed refresh holds the first message");
        assert.equal(await message.inputValue(), prompt, "the draft stays available to retry");
      } else {
        await page.getByRole("button", { name: expectedLabel, exact: true }).waitFor();
      }

      const request = page.waitForRequest(
        (request) => request.url().endsWith("/preview/tasks") && request.method() === "POST",
      );
      await send.click();
      assert.equal((await request).postDataJSON().permission_mode, MODE);
      await page.waitForFunction((id) => state.task?.task_id === id, id);
    } finally {
      await page.unroute(optionsPath);
      await page.unroute(tasksPath);
    }
  }
}

(async () => {
  const browser = await chromium.launch({
    headless: true,
    executablePath: process.env.CHROMIUM_PATH,
    args: ["--no-sandbox", "--disable-dev-shm-usage"],
  });
  const errors = [];
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
    page.on("pageerror", (error) => errors.push(error.message));
    await page.goto(base);
    await started(page);

    const before = await worker(page, "chat-options");
    const [first, second] = before.models.filter((model) => model.id !== before.default_model);
    const { tasks } = await worker(page, "tasks?summary=true");
    const [a, b] = tasks.filter((task) => task.status === "completed").map((task) => task.task_id);
    assert.ok(first && second && a && b, "the fixture has two other models and two idle chats");
    const choiceA = { model: first.id, reasoning_effort: first.efforts.at(-1), fast: false };
    const choiceB = { model: second.id, reasoning_effort: second.efforts[0], fast: true };
    const earlier = [];
    for (const id of [a, b]) {
      const { task } = await worker(page, `tasks/${id}`);
      earlier.push([id, {
        chat_settings: task.chat_settings || NOTHING,
        permission_mode: task.permission_mode || "default",
      }]);
    }

    try {
      await save(page, a, { chat_settings: choiceA, permission_mode: "default" });
      await save(page, b, { chat_settings: choiceB, permission_mode: "default" });
      // The page reads A only now, so it holds A's saved choice.
      await page.reload();
      await started(page);
      await open(page, a);
      assert.deepEqual(await shown(page), { settings: choiceA, mode: "default" }, "chat A opens on its own choice");

      await page.locator("#permission-button").click();
      await page.locator(`[data-mode="${MODE}"]`).click();
      // The pop-up closes once the worker saved the mode; after a refusal it stays open.
      await page.waitForFunction(
        () => !document.querySelector("#permissions-dialog").open && !state.settingsBusy,
      );

      await page.reload();
      await started(page);
      await open(page, a);
      assert.deepEqual(await shown(page), { settings: choiceA, mode: MODE }, "chat A keeps its choice and has the new mode");
      await open(page, null);
      assert.deepEqual(await shown(page), { settings: choiceB, mode: MODE }, "a new chat gets B's choice and A's mode");
      await open(page, b);
      assert.deepEqual(await shown(page), { settings: choiceB, mode: "default" }, "chat B is unchanged");

      await checkFreshDefaults(page, a);

      const initial = await worker(page, "chat-options");
      initial.new_chat_permission_mode = "default";
      for (const viewport of [{ width: 390, height: 844 }, { width: 1280, height: 800 }]) {
        await page.setViewportSize(viewport);
        await save(page, a, { chat_settings: choiceA, permission_mode: "default" });
        await worker(page, "chat-options/new-chat", {
          chat_settings: choiceA,
          permission_mode: initial.new_chat_permission_mode,
        });
        await page.reload();
        await started(page);
        await checkSaveWarnings(page, a, second, {
          new_chat_settings: choiceA,
          new_chat_permission_mode: initial.new_chat_permission_mode,
        });
      }
    } finally {
      for (const [id, saved] of earlier) await save(page, id, saved);
      await worker(page, "chat-options/new-chat", {
        chat_settings: before.new_chat_settings || NOTHING,
        permission_mode: before.new_chat_permission_mode,
      });
    }
    assert.deepEqual(errors, []);
    console.log(
      "PASS: a permission mode picked in an older idle chat leaves that chat's model, level and Fast choice alone, " +
        "and a new chat starts on the model choice made last with that mode.",
    );
  } finally {
    await browser.close();
  }
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
