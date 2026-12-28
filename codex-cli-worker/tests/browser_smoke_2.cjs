// The second part of the chat page's browser check: the model chip and the panel it opens, the menus that close
// each other, the draft a chat keeps, the live line of a run, the choices a chat saves, the divider, and a
// hostile message. Called from browser_smoke.cjs against web_fixture.py, on the page that file has already
// opened, so the chat it left open is the one these cases continue in. The helpers and the values the cases
// share with the other parts are passed in.
// 1. One chip shows the model and then the level, and opens one panel with the models, one stop per level and
//    the Fast switch; the panel sits on the chip's right edge at 1280 px.
// 2. Ctrl+Shift+M opens the panel and a press outside closes it; the picker, the add menu, the command list and
//    the permissions pop-up close each other, one menu at a time.
// 3. A draft stays in its chat, and a saved chat shows its configuration check and no verdict on its copies.
// 4. The working line and its timer, the closed list at the end, and the narration blocks inside the list,
//    spaced apart from each other and starting where the answer starts.
// 5. The choices a chat saves, the reset back to the model's own, and the divider a drag and a key move.
// 6. A new chat names the model it runs on, and a message that holds an image tag draws no image and runs no
//    script.
const assert = require("node:assert/strict");
const path = require("node:path");

/** Run these cases on the page browser_smoke.cjs opened, with the helpers it defines. */
module.exports = async function checkModelPicker(browser, output, errors, page, {
  openPicker,
  chooseModel,
  effortSaved,
  settingsSaved,
}) {
    // One chip, the model name and then the level. It opens one panel above it:
    // the models, a slider with one stop per level, and the Fast switch.
    assert.equal(await page.locator("#model-button, #effort-button").count(), 0);
    assert.equal(await page.locator("#chat-picker button.picker-pill").count(), 1);
    assert.equal(await page.locator("#picker-model").isVisible(), true);
    assert.equal(await page.locator("#effort-label").isVisible(), true);
    await openPicker(page);
    assert.equal(await page.locator("#picker-button").getAttribute("aria-expanded"), "true");
    // The Fast switch turns Fast mode on for this chat and keeps the panel open; the chip
    // shows a small bolt. Fast stays on to the run checked below.
    assert.equal(await page.locator("#effort-fast").getAttribute("aria-checked"), "false");
    await page.locator("#effort-fast").click();
    await page.waitForFunction(
      () =>
        document.querySelector("#effort-fast").getAttribute("aria-checked") === "true" &&
        !document.querySelector("#picker-button").disabled,
    );
    assert.equal(await page.locator("#model-popover").isVisible(), true);
    assert.equal(await page.locator("#picker-fast").isVisible(), true);
    assert.equal(
      await page.locator("#effort-dots span").count(),
      Number(await page.locator("#effort-slider").getAttribute("max")) + 1,
    );
    await chooseModel(page, "GPT-6 Astra");
    assert.equal(await page.locator("#effort-slider").getAttribute("max"), "5");
    assert.equal(await page.locator("#effort-dots span").count(), 6);
    await page.locator("#effort-slider").fill("3");
    await effortSaved(page, "Extra High");
    // Changing the level keeps the panel open, as in the desktop app.
    assert.equal(await page.locator("#model-popover").isVisible(), true);
    assert.equal(await page.locator("#effort-level").textContent(), "Extra High");
    assert.deepEqual(
      await page
        .locator('#model-options .model-option[aria-pressed="true"]')
        .evaluateAll((options) => options.map((option) => option.textContent)),
      ["GPT-6 Astra✓"],
    );
    await page.screenshot({
      path: path.join(output, "model-picker.png"),
      fullPage: true,
    });
    await page.keyboard.press("Escape");
    assert.equal(await page.locator("#model-popover").isHidden(), true);
    assert.equal(
      await page.locator("#picker-button").getAttribute("aria-expanded"),
      "false",
    );
    assert.equal(await page.locator("#picker-model").textContent(), "GPT-6 Astra");
    assert.equal(await page.locator("#picker-model").isVisible(), true);
    assert.equal(await page.locator("#effort-label").textContent(), "Extra High");
    // On a desktop (1280 px) the panel's right edge is on the chip's right edge, as in the desktop app.
    await page.setViewportSize({ width: 1280, height: 900 });
    await openPicker(page);
    const chip = await page.locator("#picker-button").boundingBox();
    const desktopPanel = await page.locator("#model-popover").boundingBox();
    assert.ok(
      Math.abs(desktopPanel.x + desktopPanel.width - (chip.x + chip.width)) <= 4,
      `the panel's right edge ${desktopPanel.x + desktopPanel.width} is on the chip's right edge ${chip.x + chip.width}`,
    );
    await page.keyboard.press("Escape");
    await page.setViewportSize({ width: 1440, height: 950 });
    // Ctrl+Shift+M opens the panel too; a press outside closes it.
    await page.locator("#message").focus();
    await page.keyboard.press("Control+Shift+M");
    await page.locator("#model-popover").waitFor();
    await page.screenshot({
      path: path.join(output, "reasoning-picker.png"),
      fullPage: true,
    });
    const outside = await page.locator("#messages").boundingBox();
    await page.mouse.click(outside.x + 4, outside.y + outside.height / 2);
    assert.equal(await page.locator("#model-popover").isHidden(), true);
    // One menu at a time: opening the picker, by any route, closes the add menu
    // and the permissions pop-up, and opening one of those closes the picker.
    await page.locator("#attach").click();
    assert.equal(await page.locator("#plus-menu").isVisible(), true);
    await page.keyboard.press("Control+Shift+M");
    await page.locator("#model-popover").waitFor();
    assert.equal(await page.locator("#plus-menu").isHidden(), true, "Ctrl+Shift+M closes the add menu");
    await page.locator("#attach").click();
    assert.equal(await page.locator("#plus-menu").isVisible(), true);
    assert.equal(await page.locator("#model-popover").isHidden(), true, "the add menu closes the picker");
    await page.locator("#picker-button").click();
    await page.locator("#model-popover").waitFor();
    assert.equal(await page.locator("#plus-menu").isHidden(), true, "the chip closes the add menu");
    await page.keyboard.press("Escape");
    await page.locator("#message").fill("");
    await page.locator("#message").pressSequentially("/");
    assert.equal(await page.locator("#slash-popover").isVisible(), true);
    await page.keyboard.press("Control+Shift+M");
    await page.locator("#model-popover").waitFor();
    assert.equal(await page.locator("#slash-popover").isHidden(), true, "Ctrl+Shift+M closes the command list");
    assert.equal(await page.locator("#message").inputValue(), "/");
    await page.keyboard.press("Escape");
    await page.locator("#message").fill("");
    await page.locator("#permission-button").click();
    assert.equal(await page.locator("#permissions-dialog").evaluate((node) => node.open), true);
    await page.keyboard.press("Control+Shift+M");
    await page.locator("#model-popover").waitFor();
    assert.equal(
      await page.locator("#permissions-dialog").evaluate((node) => node.open),
      false,
      "Ctrl+Shift+M closes the permissions pop-up",
    );
    await page.locator("#permission-button").click();
    assert.equal(await page.locator("#permissions-dialog").evaluate((node) => node.open), true);
    assert.equal(await page.locator("#model-popover").isHidden(), true, "the permissions pop-up closes the picker");
    await page.keyboard.press("Escape");
    assert.equal(await page.locator("#permissions-dialog").evaluate((node) => node.open), false);
    await page.locator("#message").fill("Draft that should stay in this chat");
    await page.locator('[data-task-id="preview-01"]').click();
    await page
      .locator("#messages")
      .getByText("The dashboard configuration is valid.", { exact: true })
      .waitFor();
    assert.equal(
      await page.locator("#messages .check.check-valid").textContent(),
      "✓Home Assistant configuration check passed",
    );
    await page.locator('[data-task-id="preview-03"]').click();
    await page.locator("#messages .check.check-invalid").waitFor();
    assert.match(
      await page.locator("#messages .check-invalid .check-detail").textContent(),
      /required key 'trigger'/,
    );
    // The answer gives no verdict on saved copies.
    assert.equal(await page.locator("#messages .backups-saved, #messages .backups-missing").count(), 0);
    await page.screenshot({
      path: path.join(output, "config-check-failed.png"),
      fullPage: true,
    });
    await page.locator('[data-task-id="preview-01"]').click();
    await page.locator('[data-task-id="preview-00"]').click();
    assert.equal(
      await page.locator("#message").inputValue(),
      "Draft that should stay in this chat",
    );
    await page
      .locator("#messages")
      .getByText("Your evening routine looks good.", { exact: false })
      .waitFor();
    await page.locator("#message").fill("Apply the first suggestion.");
    await page
      .getByRole("button", { name: "Send message", exact: true })
      .click();
    // The worker's own first step shows at once, with a pulsing dot and a timer
    // that counts up, long before Codex reports anything.
    await page
      .locator("#activity.running .step-phase.is-running")
      .waitFor({ timeout: 5000, state: "attached" });
    assert.equal(
      await page.locator("#activity .step-phase .step-text").first().textContent(),
      "Starting Codex",
    );
    /** Return the seconds on the step list timer, checking its format. */
    const elapsedSeconds = async () => {
      const text = await page
        .locator("#activity .activity-toggle .elapsed")
        .textContent();
      assert.match(text, /^ · \d+s$/);
      return Number(text.match(/\d+/)[0]);
    };
    await page.waitForFunction(() =>
      /\d+s$/.test(
        document.querySelector("#activity .activity-toggle .elapsed")
          ?.textContent || "",
      ),
    );
    const firstReading = await elapsedSeconds();
    assert.ok(firstReading <= 2, `timer started at ${firstReading}s`);
    assert.deepEqual(
      await page.evaluate(() => {
        // The waiting line is only on screen for a moment, so check its dot on a copy.
        const line = document.createElement("p");
        line.className = "pending";
        document.querySelector("#messages").append(line);
        const names = [
          getComputedStyle(line, "::before").animationName,
          getComputedStyle(
            document.querySelector("#activity .activity-chevron"),
            "::before",
          ).animationName,
        ];
        line.remove();
        return names;
      }),
      ["activity-pulse", "activity-pulse"],
    );
    // Steps appear one by one while the simulated run works, closed under the working line until it is tapped.
    await page
      .locator("#activity.running .step-command.is-running")
      .waitFor({ timeout: 15000, state: "attached" });
    const workingToggle = page.locator("#activity .activity-toggle");
    assert.equal(await workingToggle.getAttribute("aria-expanded"), "false");
    assert.equal(await page.locator("#activity-steps").isVisible(), false);
    assert.match(await workingToggle.textContent(), /^Working on your request/);
    await workingToggle.click();
    assert.equal(await workingToggle.getAttribute("aria-expanded"), "true");
    assert.equal(await page.locator("#activity-steps").isVisible(), true);
    await workingToggle.click();
    assert.equal(await page.locator("#activity-steps").isVisible(), false);
    await workingToggle.click();
    assert.equal(await page.locator("#activity-steps").isVisible(), true);
    assert.ok((await elapsedSeconds()) > firstReading, "timer did not advance");
    assert.deepEqual(
      await page.locator("#activity .step-phase .step-text").allTextContents(),
      [
        "Starting Codex",
        "Codex is thinking",
      ],
    );
    assert.equal(await page.locator("#activity .step-phase.is-running").count(), 0);
    await page.screenshot({
      path: path.join(output, "activity-running.png"),
      fullPage: true,
      animations: "disabled",
    });
    await page
      .locator("#messages")
      .getByText("Preview response: Apply the first suggestion.", {
        exact: true,
      })
      .waitFor();
    // Three steps from Codex and three from the worker (its text messages show outside the list); the timer stops with the run,
    // and the closed line reads the exchange's total time.
    await page.waitForFunction(() =>
      /^Worked for \d+s$/.test(
        document.querySelector("#activity .activity-toggle")?.textContent || "",
      ),
    );
    // The tap held only until the turn ended: the line is closed again under "Worked for".
    assert.equal(await page.locator("#activity .activity-toggle").getAttribute("aria-expanded"), "false");
    assert.equal(await page.locator("#activity-steps").isVisible(), false);
    await page.locator("#activity .activity-toggle").click();
    assert.equal(await page.locator("#activity .step").count(), 6);
    assert.equal(await page.locator(".elapsed").count(), 0);
    assert.equal(await page.locator("#activity").count(), 1);
    assert.equal(await page.locator("#activity .step.is-running").count(), 0);
    assert.equal(await page.locator(".message.user").count(), 2);
    assert.equal(await page.locator(".answer").count(), 2);
    // The text messages Codex wrote along the way ("I'll look for …", "I found …") are blocks of
    // their own, spaced apart from each other and from the answer, and start where it starts. Once the exchange is
    // over they sit inside the open list, between its step groups.
    const narration = await page.evaluate(() => {
      const exchange = [...document.querySelectorAll("#messages .exchange")].at(-1);
      const blocks = [...exchange.querySelectorAll("#activity-steps > .message.interim"), exchange.querySelector(".answer > .message")];
      const firstCharacter = (node) => {
        const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT, {
          acceptNode: (text) => (text.data.trim() ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP),
        });
        const text = walker.nextNode();
        const range = document.createRange();
        const start = text.data.search(/\S/);
        range.setStart(text, start);
        range.setEnd(text, start + 1);
        return range.getBoundingClientRect().left;
      };
      return blocks.map((node) => {
        const rect = node.getBoundingClientRect();
        return { top: rect.top, bottom: rect.bottom, left: firstCharacter(node), margin: parseFloat(getComputedStyle(node).marginBottom) };
      });
    });
    // The upper bound (a review note): step groups sit between these blocks, so the gap itself varies; what
    // is compared with a paragraph gap is the space each narration block leaves below itself. The answer is last.
    const paragraphGap = await require("./browser_reply_layout.cjs").paragraphGap(page);
    assert.ok(paragraphGap > 0, "no paragraph gap to compare with");
    for (const [n, block] of narration.slice(0, -1).entries())
      assert.ok(block.margin <= paragraphGap + 2, `narration block ${n} leaves ${block.margin} px below it; a paragraph leaves ${paragraphGap} px`);
    assert.ok(narration.length >= 3, `${narration.length - 1} narration blocks above the answer`);
    for (let n = 1; n < narration.length; n++) {
      const gap = narration[n].top - narration[n - 1].bottom;
      assert.ok(gap >= 8, `block ${n} is ${gap} px below the one above it`);
      assert.ok(
        Math.abs(narration[n].left - narration[0].left) <= 1,
        `block ${n} starts at ${narration[n].left} px, the first at ${narration[0].left} px`,
      );
    }
    const saved = await page.evaluate(
      async () => (await (await fetch("tasks/preview-00")).json()).task,
    );
    assert.deepEqual(saved.chat_settings, {
      model: "gpt-6-astra",
      reasoning_effort: "xhigh",
      fast: true,
    });
    // The run took the chat's Fast choice with it.
    assert.deepEqual(
      saved.turns.at(-1).execution_settings,
      saved.chat_settings,
    );
    await openPicker(page);
    await page.locator("#effort-slider").press("End");
    await effortSaved(page, "Ultra");
    await chooseModel(page, "GPT-6.1 Terra");
    assert.equal(await page.locator("#effort-label").textContent(), "Ultra");
    // The answer above has only just ended, so the page may hold these choices until it knows that the chat is free.
    await settingsSaved(page, "preview-00", { model: "gpt-6.1-terra", reasoning_effort: "ultra", fast: true });
    // Choosing the model the add-on runs anyway clears the chat's own selection.
    await chooseModel(page, "GPT-6.2 Sol");
    assert.deepEqual(
      await page.evaluate(
        async () =>
          (await (await fetch("tasks/preview-00")).json()).task.chat_settings,
      ),
      { model: null, reasoning_effort: "ultra", fast: true },
    );
    await chooseModel(page, "GPT-6 Luna");
    assert.equal(await page.locator("#effort-label").textContent(), "Medium");
    // The slider follows the model: GPT-6 Luna has five levels, so five stops.
    assert.equal(await page.locator("#effort-slider").getAttribute("max"), "4");
    assert.equal(await page.locator("#effort-dots span").count(), 5);
    await page.locator("#effort-slider").fill("2");
    await effortSaved(page, "High");
    await page
      .getByRole("button", {
        name: "Use the default",
        exact: true,
      })
      .click();
    await effortSaved(page, "Medium");
    // Reset goes back to the default model too, not only its level, and clears the Fast choice the chat made
    // earlier in this flow, so the chat follows the model's own Fast setting again.
    assert.deepEqual(
      await page.evaluate(
        async () =>
          (await (await fetch("tasks/preview-00")).json()).task.chat_settings,
      ),
      { model: null, reasoning_effort: null, fast: null },
    );
    await page.keyboard.press("Escape");
    assert.equal(await page.locator("#model-popover").isHidden(), true);
    const divider = await page.locator("#divider").boundingBox();
    await page.mouse.move(divider.x + 2, 300);
    await page.mouse.down();
    await page.mouse.move(355, 300);
    await page.mouse.up();
    assert.equal(
      await page.locator("#divider").getAttribute("aria-valuenow"),
      "355",
    );
    await page.locator("#divider").focus();
    await page.keyboard.press("ArrowLeft");
    assert.equal(
      await page.locator("#divider").getAttribute("aria-valuenow"),
      "335",
    );
    await page.locator("#message").focus();
    await page.screenshot({
      path: path.join(output, "desktop.png"),
      fullPage: true,
      animations: "disabled",
    });
    await page.getByRole("button", { name: "New chat", exact: false }).click();
    assert.equal(await page.locator(".answer").count(), 0);
    // A chat that holds a model no longer in the list can still open the menu:
    // the button shows the id, no row is marked, and the first row has the focus.
    await page.evaluate(() => {
      state.chatSettings.set(null, { model: "gone", reasoning_effort: null });
      controls();
    });
    assert.equal(await page.locator("#picker-model").textContent(), "gone");
    await openPicker(page);
    assert.equal(
      await page.locator('#model-options [aria-pressed="true"]').count(),
      0,
    );
    assert.equal(
      await page.evaluate(() => document.activeElement.textContent),
      "GPT-6.2 Sol",
    );
    await page.keyboard.press("Escape");
    await page.evaluate(() => {
      state.chatSettings.delete(null);
      controls();
    });
    // A new chat names the model it runs on, and the menu marks that model.
    assert.equal(
      await page.locator("#picker-model").textContent(),
      "GPT-6.2 Sol",
    );
    await openPicker(page);
    assert.deepEqual(
      await page
        .locator("#model-options .model-option")
        .evaluateAll((options) =>
          options
            .filter((option) => option.getAttribute("aria-pressed") === "true")
            .map((option) => option.textContent),
        ),
      ["GPT-6.2 Sol✓"],
    );
    assert.equal(await page.locator("#model-options .model-option").count(), 9);
    await chooseModel(page, "GPT-5.6 Luna");
    await page.locator("#effort-slider").fill("4");
    await effortSaved(page, "Max");
    await page.keyboard.press("Escape");
    const hostile = '<img src=x onerror="window.untrustedRan=true">';
    await page.locator("#message").fill(hostile);
    await page
      .getByRole("button", { name: "Send message", exact: true })
      .click();
    await page
      .locator("#messages")
      .getByText("Preview response: " + hostile, { exact: true })
      .waitFor();
    assert.equal(await page.locator("#messages img").count(), 0);
    assert.equal(await page.evaluate(() => window.untrustedRan), undefined);
    assert.equal(
      await page.locator("#picker-model").textContent(),
      "GPT-5.6 Luna",
    );
    // The chip uses an icon chevron, not a text glyph.
    assert.equal(
      await page.locator("#picker-button svg.picker-chevron").count(),
      1,
    );
};
