// The last part of the chat page's browser check: a question from Codex, the settings, the chat the panel
// remembers across a reload, the phone, a touch screen and an Android WebView. Called from browser_smoke.cjs
// against web_fixture.py, on the page that file has already opened; the helpers and the values an earlier part
// made are passed in.
// 1. A question from Codex shows its choices as buttons; picking one sends it, the draft in the message box
//    stays, and an answer to a question that no longer waits is refused.
// 2. The settings sections open, the workspace rules save, and the open chat is remembered across a reload of
//    the panel; a chat that is gone falls back to a new chat quietly.
// 3. On a phone the side bar is inert, the scrim closes it, and the line about the Codex integration stays on
//    top at 320 and 390 px, in the dark too.
// 4. A long press on a chat row opens the actions sheet without selecting the chat; a short press opens the
//    chat instead.
// 5. An Android WebView gets a single-select file input, and everyone else keeps multiple.
const assert = require("node:assert/strict");
const path = require("node:path");

/** Run these cases on the page browser_smoke.cjs opened, with the helpers and the values it passes. */
module.exports = async function checkSettingsAndPhones(browser, output, errors, page, {
  openPicker,
  modelRow,
  effortSaved,
  shot,
  integrationLine,
  integrationLines,
  integrationLineStaysOnTop,
}) {
    // A question from Codex shows its choices as buttons. Picking one sends it
    // as the next message and leaves a draft in the message box alone. The
    // fixture answers a message that starts with "Ask me" with a question.
    await page.getByRole("button", { name: "New chat", exact: false }).click();
    await page
      .locator("#message")
      .fill("Ask me before you remove the duplicate automation.");
    await page
      .getByRole("button", { name: "Send message", exact: true })
      .click();
    const choiceButtons = page.locator("#messages .choices .choice");
    await choiceButtons.first().waitFor();
    assert.deepEqual(await choiceButtons.allTextContents(), [
      "Go ahead",
      "Don't change anything",
    ]);
    assert.equal(
      await page.locator("#messages .choices").getAttribute("aria-label"),
      "Answers Codex offers",
    );
    assert.match(
      await page.locator("#chat-status").textContent(),
      /^Needs your reply · /,
    );
    await page.waitForFunction(() => !document.querySelector("#messages .choice")?.disabled);
    assert.equal(await choiceButtons.first().isEnabled(), true);
    await page.screenshot({
      path: path.join(output, "choices.png"),
      fullPage: true,
      animations: "disabled",
    });
    await page.locator("#message").fill("A draft I am still writing");
    const asked = await page.evaluate(async () => {
      const id = localStorage.getItem("codex-last-chat");
      const task = (await (await fetch(`tasks/${id}`)).json()).task;
      return {
        id,
        turn: task.turns[0].turn_id,
        choices: task.turns[0].choices,
      };
    });
    assert.deepEqual(asked.choices, ["Go ahead", "Don't change anything"]);
    await choiceButtons.nth(1).click();
    await page
      .locator("#messages")
      .getByText("Preview response: Don't change anything", { exact: true })
      .waitFor();
    assert.equal(await choiceButtons.count(), 0);
    // The closed line names the choice, so it has no bubble of its own.
    assert.deepEqual(
      await page.locator("#messages .message.user").allTextContents(),
      ["Ask me before you remove the duplicate automation."],
    );
    const chosenLine = page.locator("#messages details.choice-card > summary");
    assert.equal(await chosenLine.textContent(), "You chose: Don't change anything");
    // The question stays in the history, and the draft in the message box.
    await chosenLine.click();
    await page
      .locator("#messages")
      .getByText("Remove the duplicate automation?", { exact: true })
      .waitFor();
    assert.equal(
      await page.locator("#message").inputValue(),
      "A draft I am still writing",
    );
    await page.locator("#message").fill("");
    // An answer that names a question no longer waiting is refused.
    const late = await page.evaluate(async ({ id, turn }) => {
      const response = await fetch(`tasks/${id}/continue`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ choice: 0, turn_id: turn }),
      });
      return { status: response.status, error: (await response.json()).error };
    }, asked);
    assert.deepEqual(late, {
      status: 409,
      error: "This question is no longer waiting for an answer.",
    });
    await page.getByRole("button", { name: "Open settings" }).click();
    // Settings sections start collapsed; the ChatGPT header inside Accounts and connections carries the short status.
    await page.locator("#accounts-section > h3 .settings-toggle").click();
    await page
      .locator("#chatgpt-section .settings-status")
      .getByText("Signed in", { exact: true })
      .waitFor();
    await page.locator("#chatgpt-section .settings-toggle").click();
    await page
      .getByText("Signed in (local preview)", { exact: true })
      .waitFor();
    let confirmAction = null;
    let confirmCount = 0;
    const onDialog = async (dialog) => {
      confirmCount += 1;
      if (confirmAction === "accept") await dialog.accept();
      else await dialog.dismiss();
    };
    page.on("dialog", onDialog);
    try {
      await page.locator("#workspace-section .settings-toggle").click();
      await page.locator("#workspace-open").click();
      await page.waitForFunction(
        () =>
          document.getElementById("workspace-dialog").open &&
          !document.getElementById("load-starter").disabled,
      );
      const starter = await page.evaluate(async () => (await api("agents/starter")).content);
      assert.ok(starter.length > 0, "starter text is non-empty");
      assert.equal(await page.locator("#agents").inputValue(), "", "editor starts empty");
      // Empty editor: Load starter fills the box without asking or writing AGENTS.md, and marks the dialog dirty.
      await Promise.all([
        page.waitForResponse((response) => response.url().endsWith("/agents/starter")),
        page.locator("#load-starter").click(),
      ]);
      await page.waitForFunction(() => !document.getElementById("load-starter").disabled);
      assert.equal(confirmCount, 0, "empty editor loads starter without confirmation");
      assert.equal(await page.locator("#agents").inputValue(), starter);
      assert.deepEqual(
        await page.evaluate(async () => {
          const data = await api("agents");
          return { exists: data.exists, content: data.content };
        }),
        { exists: false, content: "" },
        "Load starter does not write AGENTS.md",
      );
      await page.mouse.click(2, 2);
      assert.equal(
        await page.locator("#workspace-dialog").evaluate((node) => node.open),
        true,
        "outside click keeps loaded starter text",
      );
      // Non-empty editor: Load starter asks first; dismissing keeps the text, accepting replaces it without saving.
      for (const [action, expected] of [
        ["dismiss", "Keep edits focused."],
        ["accept", starter],
      ]) {
        await page.locator("#agents").fill("Keep edits focused.");
        confirmAction = action;
        const before = confirmCount;
        await Promise.all([
          page.waitForResponse((response) => response.url().endsWith("/agents/starter")),
          page.locator("#load-starter").click(),
        ]);
        await page.waitForFunction(() => !document.getElementById("load-starter").disabled);
        assert.equal(confirmCount, before + 1, `Load starter asks before replacing (${action})`);
        assert.equal(await page.locator("#agents").inputValue(), expected, `Load starter (${action})`);
        assert.equal(
          await page.evaluate(async () => (await api("agents")).exists),
          false,
          `Load starter (${action}) does not save`,
        );
      }
      await page.getByRole("button", { name: "Save instructions" }).click();
      await page.getByText("Instructions saved.").waitFor();
      const savedAgents = await page.evaluate(async () => {
        const data = await api("agents");
        return { exists: data.exists, content: data.content };
      });
      assert.equal(savedAgents.exists, true, "Save instructions writes AGENTS.md");
      assert.equal(savedAgents.content.trim(), starter.trim(), "saved AGENTS.md matches starter text");
      await page.getByRole("button", { name: "Close workspace rules" }).click();
      // A starter answer that arrives after its editor was closed leaves the next editor alone.
      let release;
      let arrived;
      const held = new Promise((resolve) => (release = resolve));
      const requestedStarter = new Promise((resolve) => (arrived = resolve));
      const hold = async (route) => {
        arrived();
        await held;
        await route.continue();
      };
      const openEditor = async () => {
        await page.getByRole("button", { name: "Open settings" }).click();
        if (!(await page.locator("#workspace-open").isVisible()))
          await page.locator("#workspace-section .settings-toggle").click();
        await page.locator("#workspace-open").click();
        await page.waitForFunction(() => !document.getElementById("load-starter").disabled);
      };
      await page.route("**/agents/starter", hold);
      await openEditor();
      await page.locator("#load-starter").click();
      await requestedStarter;
      await page.getByRole("button", { name: "Close workspace rules" }).click();
      await openEditor();
      await page.locator("#agents").fill("");
      const lateAnswer = page.waitForResponse((response) => response.url().endsWith("/agents/starter"));
      release();
      await (await lateAnswer).finished();
      await page.waitForTimeout(300);
      assert.equal(await page.locator("#agents").inputValue(), "", "a late starter answer is ignored");
      await page.unroute("**/agents/starter", hold);
      await page.getByRole("button", { name: "Close workspace rules" }).click();
    } finally {
      page.off("dialog", onDialog);
    }
    // The open chat, here the one created by sending a message above, is
    // remembered across a reload of the panel.
    const openTitle = await page.locator("#chat-title").textContent();
    assert.notEqual(openTitle, "New chat");
    await page.reload();
    // The remembered chat is opened by the boot script itself, so the
    // welcome screen is never shown first.
    assert.notEqual(await page.locator("#chat-title").textContent(), "New chat");
    await page.locator(".chat-row").first().waitFor();
    assert.equal(
      await page.locator("#divider").getAttribute("aria-valuenow"),
      "335",
    );
    await page.locator("#chat-title").getByText(openTitle).waitFor();
    await page.locator('[data-task-id="preview-03"]').click();
    await page.locator("#chat-title").getByText("Earlier chat 3").waitFor();
    await page.reload();
    assert.notEqual(await page.locator("#chat-title").textContent(), "New chat");
    await page.locator("#chat-title").getByText("Earlier chat 3").waitFor();
    assert.equal(
      await page
        .locator('[data-task-id="preview-03"]')
        .getAttribute("aria-current"),
      "true",
    );
    assert.equal(await page.locator("#error").isHidden(), true);
    // A remembered chat that no longer exists falls back to a new chat quietly.
    await page.evaluate(() =>
      localStorage.setItem("codex-last-chat", "preview-gone"),
    );
    await page.reload();
    await page.locator(".chat-row").first().waitFor();
    assert.equal(await page.locator("#chat-title").textContent(), "New chat");
    assert.equal(await page.locator("#error").isHidden(), true);
    assert.equal(
      await page.evaluate(() => localStorage.getItem("codex-last-chat")),
      null,
    );
    // Choosing New chat is remembered too.
    await page.locator('[data-task-id="preview-03"]').click();
    await page.locator("#chat-title").getByText("Earlier chat 3").waitFor();
    await page.getByRole("button", { name: "New chat", exact: false }).click();
    await page.reload();
    await page.locator(".chat-row").first().waitFor();
    assert.equal(await page.locator("#chat-title").textContent(), "New chat");
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForFunction(() => document.querySelector("#sidebar").inert);
    assert.equal(
      await page.locator("#sidebar").evaluate((el) => el.inert),
      true,
    );
    await page
      .getByRole("button", { name: "Open conversations", exact: true })
      .click();
    await page.locator('[data-task-id="preview-00"]').click();
    await page
      .locator("#messages")
      .getByText("Preview response: Apply the first suggestion.", {
        exact: true,
      })
      .waitFor();
    // preview-00 was reset to the default model above, so it shows that model.
    assert.equal(await page.locator("#picker-model").textContent(), "GPT-6.2 Sol");
    assert.equal(await page.locator("#effort-label").textContent(), "Medium");
    // A tap on a chat keeps the side bar open; the scrim closes it.
    assert.equal(await page.locator("#scrim").isHidden(), false);
    await page.locator("#scrim").click({ position: { x: 380, y: 600 } });
    assert.equal(await page.locator("#scrim").isHidden(), true);
    assert.equal(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
      true,
    );
    await page.screenshot({
      path: path.join(output, "mobile.png"),
      fullPage: true,
      animations: "disabled",
    });
    // On a phone the line wraps, and stays above an open chat that is scrolled.
    await integrationLine(page, "not_connected", integrationLines.not_connected);
    assert.equal(await integrationLineStaysOnTop(page), true);
    await page.screenshot({
      path: path.join(output, "mobile-integration-notice.png"),
      animations: "disabled",
    });
    await page.setViewportSize({ width: 320, height: 568 });
    assert.equal(await integrationLineStaysOnTop(page), true);
    await page.emulateMedia({ colorScheme: "dark" });
    await page.screenshot({
      path: path.join(output, "mobile-integration-notice-dark.png"),
      animations: "disabled",
    });
    await page.emulateMedia({ colorScheme: "light" });
    await page.setViewportSize({ width: 390, height: 844 });
    await integrationLine(page, "ok", "");
    await openPicker(page);
    await page.screenshot({
      path: path.join(output, "mobile-reasoning.png"),
      fullPage: true,
    });
    await page.keyboard.press("Escape");
    await page.setViewportSize({ width: 320, height: 568 });
    await openPicker(page);
    const panel = await page.locator("#model-popover").boundingBox();
    assert(panel.x >= 0 && panel.y >= 0 && panel.x + panel.width <= 320);
    assert.equal(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
      true,
    );
    await page.keyboard.press("Escape");
    await page.setViewportSize({ width: 390, height: 844 });
    await page
      .getByRole("button", { name: "Open conversations", exact: true })
      .click();
    await page.screenshot({
      path: path.join(output, "mobile-sidebar.png"),
      fullPage: true,
      animations: "disabled",
    });
    await page
      .getByRole("button", { name: "Close conversations", exact: true })
      .last()
      .click();
    await page.emulateMedia({ colorScheme: "dark" });
    await openPicker(page);
    await page.screenshot({
      path: path.join(output, "mobile-dark.png"),
      fullPage: true,
      animations: "disabled",
    });
    await page.keyboard.press("Escape");
    // On a phone, a long code line scrolls inside its block instead of widening the page.
    await page
      .getByRole("button", { name: "Open conversations", exact: true })
      .click();
    await page.locator('[data-task-id="preview-04"]').click();
    const wideCode = page.locator("#messages .answer pre");
    await wideCode.waitFor();
    assert.equal(
      await wideCode.evaluate((pre) => pre.scrollWidth > pre.clientWidth),
      true,
    );
    assert.equal(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
      true,
    );
    await page.screenshot({
      path: path.join(output, "markdown-mobile-dark.png"),
      fullPage: true,
      animations: "disabled",
    });
    // Long press on a phone opens the actions sheet without selecting the chat.
    const touch = await browser.newContext({
      viewport: { width: 390, height: 844 },
      hasTouch: true,
      isMobile: true,
    });
    const phone = await touch.newPage();
    phone.on("pageerror", (error) => errors.push(error.message));
    await phone.goto("http://127.0.0.1:9137/preview/");
    await phone.locator(".chat-row").first().waitFor({ state: "attached" });
    // The model panel on a phone, by touch only: the chip opens it, a row sets the model, the slider sets
    // the level, and a tap on the dark layer closes it.
    // This page opened on a new chat, so the choices stay in the page and the fixture's chats keep theirs.
    await phone.waitForFunction(
      () => !document.querySelector("#picker-button").disabled,
    );
    await phone.locator("#picker-button").tap();
    await phone.locator("#model-popover").waitFor();
    const phonePanel = await phone.locator("#model-popover").boundingBox();
    assert.ok(
      phonePanel.x >= 0 && phonePanel.y >= 0 && phonePanel.x + phonePanel.width <= 390,
      `phone picker panel is inside the screen (${JSON.stringify(phonePanel)})`,
    );
    await modelRow(phone, "GPT-6 Luna").tap();
    await phone.waitForFunction(
      () =>
        document.querySelector("#picker-model").textContent === "GPT-6 Luna" &&
        !document.querySelector("#effort-slider").disabled,
    );
    assert.equal(await phone.locator("#effort-slider").getAttribute("max"), "4");
    await phone.locator("#effort-slider").fill("2");
    await effortSaved(phone, "High");
    assert.equal(
      await phone.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
      true,
    );
    await phone.locator("#sheet-scrim").tap({ position: { x: 195, y: 10 } });
    assert.equal(await phone.locator("#model-popover").isHidden(), true);
    assert.equal(await phone.locator("#picker-model").textContent(), "GPT-6 Luna");
    assert.equal(await phone.locator("#effort-label").textContent(), "High");
    await phone
      .getByRole("button", { name: "Open conversations", exact: true })
      .click();
    await phone.waitForFunction(
      () => document.querySelector("#sidebar").getBoundingClientRect().x >= 0,
    );
    const input = await touch.newCDPSession(phone);
    /** Touch the middle of the preview-01 chat row for hold milliseconds. */
    const press = async (hold) => {
      const row = phone.locator('[data-task-id="preview-01"]');
      await row.scrollIntoViewIfNeeded();
      const box = await row.boundingBox();
      const point = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
      await input.send("Input.dispatchTouchEvent", {
        type: "touchStart",
        touchPoints: [point],
      });
      await phone.waitForTimeout(hold);
      await input.send("Input.dispatchTouchEvent", {
        type: "touchEnd",
        touchPoints: [],
      });
    };
    await press(700);
    await phone.locator("#chat-menu.sheet").waitFor({ state: "visible" });
    assert.equal(await phone.locator("#chat-title").textContent(), "New chat");
    assert.equal(
      await phone.locator("#chat-menu-title").textContent(),
      "Check the energy dashboard",
    );
    await phone.getByRole("menuitem", { name: "Cancel" }).click();
    assert.equal(await phone.locator("#chat-menu").isHidden(), true);
    await press(50);
    await phone
      .locator("#messages")
      .getByText("The dashboard configuration is valid.", { exact: true })
      .waitFor();
    // The tap kept the side bar open; close it to reach the chat area.
    await phone.locator("#scrim").click({ position: { x: 380, y: 600 } });
    // The screenshot the user attached shows with their message.
    assert.equal(
      await phone.locator("#messages .user-attachments img").count(),
      1,
    );
    // A chat saved before 0.7 holds a readback of its exchange: it draws nothing, and no line stands under the
    // answer for it. Its configuration check still shows.
    assert.equal(await phone.locator(".verification, .check-failed-line").count(), 0);
    assert.equal(
      await phone.locator("#messages .check.check-valid").textContent(),
      "✓Home Assistant configuration check passed",
    );
    await phone.screenshot({path: path.join(output, "saved-checks-mobile.png"), fullPage: true});
    await touch.close();
    // Android WebViews get a single-select file input; everyone else keeps multiple.
    assert.equal(await page.locator("#file-input").getAttribute("multiple"), "");
    const webview = await browser.newContext({
      viewport: { width: 390, height: 844 },
      hasTouch: true,
      isMobile: true,
      userAgent:
        "Mozilla/5.0 (Linux; Android 14; NE2213 Build/UKQ1.230924.001; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/128.0.0.0 Mobile Safari/537.36 Home Assistant/2025.9.1 (Android 14; NE2213)",
    });
    const app = await webview.newPage();
    app.on("pageerror", (error) => errors.push(error.message));
    await app.goto("http://127.0.0.1:9137/preview/");
    await app.locator(".chat-row").first().waitFor({ state: "attached" });
    assert.equal(await app.locator("#file-input").getAttribute("multiple"), null);
    await app.locator("#file-input").setInputFiles({
      name: "IMG_20260924.jpg",
      mimeType: "image/jpeg",
      buffer: shot,
    });
    await app.locator(".pending-file").waitFor();
    await webview.close();
};
