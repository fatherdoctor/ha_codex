// The third part of the chat page's browser check: Markdown typed into a message, the images a chat attaches,
// and the messages that wait in a queue. Called from browser_smoke.cjs against web_fixture.py, on the page that
// file has already opened; it gives back the picture it builds, which the last part sends again.
// 1. Markdown typed into a message is formatted, and adds no markup, no image and no link but a web or a mail
//    address.
// 2. An attached image shows in the pending strip, can be removed and re-added, and is sent with the message.
// 3. Once the daily cleanup has removed the upload, a fresh browser context says so.
// 4. A batch of images stays with the chat it was picked in, and Send waits for the decodes still running.
// 5. A file with no MIME type is accepted and the worker checks its bytes; a file the picker cannot deliver is
//    reported instead of vanishing.
// 6. While one chat works, messages sent elsewhere wait in line: they can be edited or removed, and they start
//    in order once the working chat is released.
const assert = require("node:assert/strict");
const path = require("node:path");

/** Run these cases on the page browser_smoke.cjs opened, and give back the picture the last part reuses. */
module.exports = async function checkUploadsAndQueue(browser, output, errors, page, {
  pngBuffer,
  requested,
}) {
    // Markdown typed into a message is formatted, but cannot add markup, load
    // an image, or open anything other than a web or mail address.
    await page.getByRole("button", { name: "New chat", exact: false }).click();
    const typed = [
      "First line",
      "second line with `inline code`",
      "",
      "```",
      "<i>code</i> **stays** as typed",
      "```",
      "",
      "[script](javascript:window.untrustedRan=true) [file](/homeassistant/automations.yaml)",
      "![remote image](https://example.invalid/pixel.png)",
      "<b>raw</b> <script>window.untrustedRan=true</script>",
      "[site](https://www.home-assistant.io/)",
    ].join("\n");
    await page.locator("#message").fill(typed);
    await page
      .getByRole("button", { name: "Send message", exact: true })
      .click();
    await page.locator("#messages .answer pre").waitFor();
    const typedMessage = page.locator("#messages .message.user");
    // A single Enter is still a line break.
    assert.equal(await typedMessage.locator("p").first().locator("br").count(), 1);
    assert.equal(
      await typedMessage.locator("p code").textContent(),
      "inline code",
    );
    assert.equal(
      await typedMessage.locator("pre code").textContent(),
      "<i>code</i> **stays** as typed",
    );
    assert.match(
      await typedMessage.textContent(),
      /<b>raw<\/b> <script>window\.untrustedRan=true<\/script>/,
    );
    assert.equal(
      await page.locator("#messages").locator("img, b, i, script").count(),
      0,
    );
    // The same text is in the sent message and in the echoed answer.
    assert.deepEqual(
      await page
        .locator("#messages a:not(.interim a)")
        .evaluateAll((links) =>
          links.map((link) => [link.textContent, link.href, link.target, link.rel]),
        ),
      Array(2)
        .fill([
          [
            "remote image",
            "https://example.invalid/pixel.png",
            "_blank",
            "noreferrer noopener",
          ],
          [
            "site",
            "https://www.home-assistant.io/",
            "_blank",
            "noreferrer noopener",
          ],
        ])
        .flat(),
    );
    assert.equal(await page.evaluate(() => window.untrustedRan), undefined);
    assert.deepEqual(
      requested.filter((url) => url.includes("example.invalid")),
      [],
    );
    // Codex receives the message exactly as it was typed.
    assert.equal(
      await page.evaluate(
        async () =>
          (await (await fetch("tasks/" + state.id)).json()).task.turns.at(-1)
            .message,
      ),
      typed,
    );
    // Attach an image to a new chat: pending strip, remove, re-add, send.
    await page.getByRole("button", { name: "New chat", exact: false }).click();
    const shot = pngBuffer();
    await page.locator("#file-input").setInputFiles([
      { name: "dashboard shot.png", mimeType: "image/png", buffer: shot },
      {
        name: "notes.txt",
        mimeType: "text/plain",
        buffer: Buffer.from("not an image"),
      },
    ]);
    await page.locator(".pending-file").waitFor();
    assert.equal(await page.locator(".pending-file").count(), 1);
    // The accepted image appears before the rest of the batch finishes validation.
    await page.locator("#error").filter({hasText: /notes\.txt is not a PNG/}).waitFor();
    assert.match(
      await page.locator("#error").textContent(),
      /notes\.txt is not a PNG/,
    );
    await page
      .getByRole("button", { name: "Remove dashboard shot.png" })
      .click();
    assert.equal(await page.locator(".pending-file").count(), 0);
    assert.equal(await page.locator("#pending-files").isHidden(), true);
    await page.locator("#file-input").setInputFiles({
      name: "dashboard shot.png",
      mimeType: "image/png",
      buffer: shot,
    });
    await page.locator(".pending-file").waitFor();
    await page.locator("#message").fill("Why does this card look wrong?");
    await page.locator("#composer").screenshot({
      path: path.join(output, "attach-pending.png"),
      animations: "disabled",
    });
    await page
      .getByRole("button", { name: "Send message", exact: true })
      .click();
    await page
      .locator("#messages")
      .getByText("Preview response: Why does this card look wrong?", {
        exact: true,
      })
      .waitFor();
    const sentImage = page.locator(
      "#messages .user-attachments img.attachment-image",
    );
    await sentImage.waitFor();
    assert.equal(await sentImage.count(), 1);
    assert.equal(await page.locator(".pending-file").count(), 0);
    assert.match(
      await page
        .locator("#messages .user-attachments figcaption")
        .textContent(),
      /dashboard shot\.png/,
    );
    assert.deepEqual(
      await page.evaluate(async () => {
        const src = document.querySelector(
          "#messages .user-attachments img",
        ).src;
        const response = await fetch(src);
        return [response.status, response.headers.get("content-type")];
      }),
      [200, "image/png"],
    );
    // Once the daily cleanup has removed the upload, the chat says so. A new
    // browser context has no cached copy of the image.
    const sentChat = await page.evaluate(
      () => document.querySelector("#messages .user-attachments img").src,
    );
    const sentChatId = sentChat.match(/tasks\/([^/]+)\/attachments/)[1];
    assert.equal(
      await page.evaluate(
        async () => (await fetch("fixture/remove-uploads", { method: "POST" })).status,
      ),
      200,
    );
    const fresh = await browser.newContext();
    try {
      const freshPage = await fresh.newPage();
      await freshPage.goto("http://127.0.0.1:9137/preview/");
      await freshPage.locator(`[data-task-id="${sentChatId}"]`).click();
      await freshPage
        .locator("#messages p.attachment-missing", {
          hasText: "Attachment removed after 7 days.",
        })
        .waitFor();
    } finally {
      await fresh.close();
    }
    // Timing regressions, made deterministic by gating image decoding: a
    // batch stays with the chat it was picked in, and Send waits for images
    // that are still being prepared.
    await page.evaluate(() => {
      const original = window.createImageBitmap.bind(window);
      window.__bitmapGates = [];
      window.__restoreBitmap = () => {
        window.createImageBitmap = original;
      };
      /** Hold each decode back until the test releases it. */
      window.createImageBitmap = (...args) =>
        new Promise((resolve) => {
          window.__bitmapGates.push(() => resolve(original(...args)));
        });
    });
    /** Wait for a held-back image decode and let it go ahead. */
    const releaseDecode = async () => {
      await page.waitForFunction(() => window.__bitmapGates.length > 0);
      await page.evaluate(() => window.__bitmapGates.shift()());
    };
    await page.getByRole("button", { name: "New chat", exact: false }).click();
    await page.locator("#file-input").setInputFiles([
      { name: "first.png", mimeType: "image/png", buffer: shot },
      { name: "second.png", mimeType: "image/png", buffer: shot },
    ]);
    await page.waitForFunction(() => window.__bitmapGates.length === 1);
    assert.equal(await page.locator(".pending-file.preparing").count(), 1);
    // Switch chats while the first image is still decoding.
    await page.locator('[data-task-id="preview-00"]').click();
    await page
      .locator("#messages")
      .getByText("Your evening routine looks good.", { exact: false })
      .first()
      .waitFor();
    assert.equal(await page.locator(".pending-file").count(), 0);
    await releaseDecode();
    await releaseDecode();
    assert.equal(await page.locator(".pending-file").count(), 0);
    await page.getByRole("button", { name: "New chat", exact: false }).click();
    await page.waitForFunction(
      () =>
        document.querySelectorAll(".pending-file:not(.preparing)").length ===
          2 &&
        document.querySelectorAll(".pending-file.preparing").length === 0,
    );
    // Send stays disabled until the third image is ready, then sends all three.
    await page.locator("#message").fill("Compare these three.");
    await page.locator("#file-input").setInputFiles({
      name: "third.png",
      mimeType: "image/png",
      buffer: shot,
    });
    await page.waitForFunction(() => window.__bitmapGates.length === 1);
    assert.equal(await page.locator(".pending-file.preparing").count(), 1);
    assert.equal(await page.locator("#send").isDisabled(), true);
    await page.locator("#message").press("Enter");
    assert.equal(await page.locator(".answer").count(), 0);
    await releaseDecode();
    await page.waitForFunction(
      () =>
        document.querySelectorAll(".pending-file:not(.preparing)").length ===
        3,
    );
    assert.equal(await page.locator("#send").isDisabled(), false);
    await page
      .getByRole("button", { name: "Send message", exact: true })
      .click();
    await page
      .locator("#messages")
      .getByText("Preview response: Compare these three.", { exact: true })
      .waitFor();
    assert.equal(
      await page.locator("#messages .user-attachments img").count(),
      3,
    );
    assert.equal(await page.locator(".pending-file").count(), 0);
    await page.evaluate(() => window.__restoreBitmap());
    // An image without a MIME type, as some drop and clipboard sources
    // deliver, is accepted; the worker checks the bytes.
    await page.evaluate(async (bytes) => {
      await addUploads([
        new File([new Uint8Array(bytes)], "untyped-shot", { type: "" }),
      ]);
    }, [...shot]);
    assert.equal(await page.locator(".pending-file").count(), 1);
    assert.equal(
      await page.locator(".pending-name").textContent(),
      "untyped-shot",
    );
    await page.getByRole("button", { name: "Remove untyped-shot" }).click();
    // A file the picker cannot deliver is reported instead of vanishing.
    await page.evaluate(async () => {
      await acceptFiles([new File([], "cloud-photo.jpg", { type: "image/jpeg" })]);
    });
    assert.equal(await page.locator(".pending-file").count(), 0);
    assert.match(
      await page.locator("#error").textContent(),
      /cloud-photo\.jpg is empty or could not be read/,
    );
    // Pasting into the message box attaches images only when the clipboard holds no text.
    const pasteCases = [
      {
        name: "image only",
        text: null,
        files: [{ name: "pasted.png", type: "image/png", bytes: [...shot] }],
        attached: "pasted.png",
      },
      {
        name: "empty text with image",
        text: "",
        files: [{ name: "pasted-empty-text.png", type: "image/png", bytes: [...shot] }],
        attached: "pasted-empty-text.png",
      },
      {
        name: "untyped image",
        text: null,
        files: [{ name: "pasted-untyped", type: "", bytes: [...shot] }],
        attached: "pasted-untyped",
      },
      {
        name: "text with image",
        text: "Keep this text",
        files: [{ name: "ignored.png", type: "image/png", bytes: [...shot] }],
        attached: null,
      },
      {
        name: "non-image file",
        text: null,
        files: [{ name: "notes.txt", type: "text/plain", bytes: [...Buffer.from("plain")] }],
        attached: null,
      },
    ];
    for (const item of pasteCases) {
      const prevented = await page.evaluate(({ text, files }) => {
        const data = new DataTransfer();
        if (text !== null) data.setData("text/plain", text);
        for (const file of files)
          data.items.add(
            new File([new Uint8Array(file.bytes)], file.name, { type: file.type }),
          );
        const event = new ClipboardEvent("paste", {
          bubbles: true,
          cancelable: true,
          clipboardData: data,
        });
        return !document.getElementById("message").dispatchEvent(event);
      }, item);
      assert.equal(prevented, Boolean(item.attached), `paste ${item.name}`);
      if (item.attached) {
        await page.waitForFunction(
          () =>
            document.querySelectorAll(".pending-file:not(.preparing)").length === 1 &&
            document.querySelectorAll(".pending-file.preparing").length === 0,
        );
        assert.equal(
          await page.locator(".pending-name").textContent(),
          item.attached,
          `paste ${item.name}`,
        );
        await page.getByRole("button", { name: `Remove ${item.attached}` }).click();
        assert.equal(
          await page.locator(".pending-file").count(),
          0,
          `paste ${item.name} removed`,
        );
      } else {
        assert.equal(
          await page.locator(".pending-file").count(),
          0,
          `paste ${item.name}`,
        );
      }
    }
    // Queue: while one chat works, messages sent elsewhere wait in line. The
    // fixture keeps a chat whose message starts with "Take your time" working until
    // it is released.
    const queueButton = page.getByRole("button", {
      name: "Add message to queue",
      exact: true,
    });
    await page.getByRole("button", { name: "New chat", exact: false }).click();
    await page
      .locator("#message")
      .fill(
        "Take your time and review every automation that uses the porch motion sensor.",
      );
    await page
      .getByRole("button", { name: "Send message", exact: true })
      .click();
    await page.getByRole("button", { name: "Stop task" }).waitFor();
    await page.getByRole("button", { name: "New chat", exact: false }).click();
    await page
      .locator("#notice")
      .filter({ hasText: /Another chat is working\. You can send this message now/ })
      .waitFor();
    assert.match(
      await page.locator("#notice").textContent(),
      /wait in the queue and start on its own when the running chat finishes\.$/,
    );
    const typo = "Add a sunset ofset to the evening lights.";
    const corrected = "Add a 20-minute sunset offset to the evening lights.";
    await page.locator("#message").fill(typo);
    await queueButton.click();
    const queuedBubble = page.locator("#messages .message.user.queued");
    await queuedBubble.waitFor();
    assert.equal(await queuedBubble.textContent(), typo);
    assert.equal(
      await page.locator("#chat-status").textContent(),
      "In queue · not sent yet",
    );
    assert.equal(await page.locator("#messages .answer").count(), 0);
    assert.match(
      await page.locator("#queued-note").textContent(),
      /^Starts when a chat finishes\.$/,
    );
    assert.match(
      await page.locator("#notice").textContent(),
      /waiting in the queue and has not been sent yet/,
    );
    assert.equal(await page.locator("#send").isDisabled(), true);
    assert.equal(await page.locator("#picker-button").isDisabled(), true);
    await page.locator(".chat-row.queued").waitFor();
    assert.equal(
      await page.locator("#chat-list .list-group").first().textContent(),
      "In queue",
    );
    assert.equal(
      await page.locator(".chat-row.queued .row-meta span").first().textContent(),
      "Next in queue",
    );
    // Edit the waiting message; Escape cancels, Enter saves.
    await page.getByRole("button", { name: "Edit", exact: true }).click();
    await page.locator("#queued-edit").fill("Discarded edit");
    await page.locator("#queued-edit").press("Escape");
    assert.equal(await queuedBubble.textContent(), typo);
    // Select the text before the first frame, as fill can do when the editor opens.
    await page
      .getByRole("button", { name: "Edit", exact: true })
      .evaluate(async (button) => {
        button.click();
        document.querySelector("#queued-edit").select();
        await new Promise((resolve) => requestAnimationFrame(resolve));
      });
    await page.keyboard.insertText(corrected);
    assert.equal(await page.locator("#queued-edit").inputValue(), corrected);
    await page.locator("#queued-edit").press("Enter");
    await page.waitForFunction(
      (text) =>
        document.querySelector("#messages .message.user.queued")
          ?.textContent === text &&
        document.querySelector(".chat-row.queued .row-title")?.textContent ===
          text,
      corrected,
    );
    assert.equal(await page.locator("#chat-title").textContent(), corrected);
    // The chat that only exists in the queue survives a reload of the panel.
    await page.reload();
    await queuedBubble.waitFor();
    assert.equal(await queuedBubble.textContent(), corrected);
    // A follow-up in a saved chat waits too, with its image, below the history.
    await page.locator('[data-task-id="preview-02"]').click();
    await page
      .locator("#messages")
      .getByText("Here is a cartoon sheep", { exact: false })
      .waitFor();
    await page.locator("#file-input").setInputFiles({
      name: "scarf.png",
      mimeType: "image/png",
      buffer: shot,
    });
    await page.locator(".pending-file").waitFor();
    const followUp = "Give the sheep a scarf for the winter dashboard.";
    await page.locator("#message").fill(followUp);
    assert.match(
      await page.locator("#notice").textContent(),
      /and the message already in the queue finish\.$/,
    );
    await queueButton.click();
    await queuedBubble.waitFor();
    assert.equal(await page.locator("#messages .answer").count(), 1);
    assert.match(
      await page.locator("#chat-status").textContent(),
      /^Completed · .* · next message in queue$/,
    );
    await page.waitForFunction(() => {
      const img = document.querySelector(
        "#messages .exchange.queued .user-attachments img",
      );
      return img && img.complete && img.naturalWidth > 0;
    });
    // The loaded image must not push the edit and remove buttons out of view.
    await page.waitForFunction(
      () =>
        document.querySelector("#queued-remove").getBoundingClientRect()
          .bottom <=
        document.querySelector("#messages").getBoundingClientRect().bottom,
    );
    await page.waitForFunction(
      () => document.querySelectorAll(".chat-row.queued").length === 2,
    );
    assert.equal(await page.locator('[data-task-id="preview-02"]').count(), 1);
    assert.equal(
      await page
        .locator('.chat-row.queued:has([data-task-id="preview-02"]) .row-meta span')
        .first()
        .textContent(),
      "In queue · 2 of 2",
    );
    assert.match(
      await page.locator("#queued-note").textContent(),
      /^Starts when a chat finishes\.$/,
    );
    // A third message is removed again, which also drops its unsent chat.
    await page.getByRole("button", { name: "New chat", exact: false }).click();
    await page.locator("#message").fill("Changed my mind");
    await queueButton.click();
    await queuedBubble.waitFor();
    await page.waitForFunction(
      () => document.querySelectorAll(".chat-row.queued").length === 3,
    );
    await page.getByRole("button", { name: "Remove", exact: true }).click();
    await page.waitForFunction(
      () =>
        document.querySelectorAll(".chat-row.queued").length === 2 &&
        document.querySelector("#chat-title").textContent === "New chat",
    );
    assert.equal(await page.locator("#error").isHidden(), true);
    const waiting = await page.evaluate(async () => {
      const listing = await (await fetch("tasks?summary=true&limit=1")).json();
      return {
        active: listing.active_task_id,
        queue: listing.queue.map((entry) => [
          entry.message,
          entry.new_chat,
          entry.position,
        ]),
      };
    });
    assert.notEqual(waiting.active, null);
    assert.deepEqual(waiting.queue, [
      [corrected, true, 1],
      [followUp, false, 2],
    ]);
    // Releasing the working chat starts the queued messages in order.
    await page.locator(".chat-row.queued .row-main").first().click();
    await queuedBubble.waitFor();
    await page.locator("#message").focus();
    await page.screenshot({
      path: path.join(output, "queue.png"),
      fullPage: true,
      animations: "disabled",
    });
    await page.evaluate(() => fetch("fixture/release", { method: "POST" }));
    await page
      .locator("#messages")
      .getByText("Preview response: " + corrected, { exact: true })
      .waitFor({ timeout: 15000 });
    assert.equal(await queuedBubble.count(), 0);
    assert.equal(await page.locator("#messages .message.user").count(), 1);
    await page.waitForFunction(
      () =>
        document.querySelectorAll(".chat-row.queued").length === 0 &&
        document.querySelector("#send").getAttribute("aria-label") ===
          "Send message",
    );
    await page.locator('[data-task-id="preview-02"]').click();
    await page
      .locator("#messages")
      .getByText("Preview response: " + followUp, { exact: true })
      .waitFor();
    assert.equal(await queuedBubble.count(), 0);
    assert.equal(
      await page.locator("#messages .user-attachments img").count(),
      1,
    );
    assert.equal(await page.locator("#notice").isHidden(), true);
    // The last part sends the same picture again in an Android WebView.
    return { shot };
};
