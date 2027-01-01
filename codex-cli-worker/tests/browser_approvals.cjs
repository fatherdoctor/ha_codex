// Exercise the chat permission UI against web_fixture.py.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const os = require("node:os");

/** Check an answered approval starts collapsed to its summary and reopens to reveal its details. */
async function checkAnsweredCollapsed(page, status) {
  await page.waitForFunction(() => state.task?.status === "completed" && !state.busy);
  const card = page.locator("details.permission-card.is-answered");
  await card.waitFor();
  assert.equal(await card.evaluate(el => el.open), false, `${status}: answered approval starts collapsed`);
  assert.equal(await card.locator(".permission-command").isVisible(), false, `${status}: collapsed approval hides command`);
  assert.equal(await card.locator(".permission-plain").first().isVisible(), false, `${status}: collapsed approval hides details`);
  assert.ok((await card.locator("summary").textContent()).startsWith(`${status}:`), `${status}: summary names decision and headline`);
  await card.locator("summary").click();
  assert.equal(await card.evaluate(el => el.open), true, `${status}: clicking summary reopens answered approval`);
  assert.equal(await card.locator(".permission-command").isVisible(), true, `${status}: reopened approval reveals command`);
  assert.equal(await card.locator(".permission-scope").isVisible(), true, `${status}: reopened approval reveals scope`);
  assert.equal(await card.locator(".permission-plain").first().isVisible(), true, `${status}: reopened approval reveals details`);
  assert.equal(await card.locator("img").count(), 0, `${status}: reopened approval keeps command as text`);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, `${status}: reopened approval fits screen`);
  await card.locator("summary").click();
  assert.equal(await card.evaluate(el => el.open), false, `${status}: clicking summary collapses answered approval`);
  assert.equal(await card.locator(".permission-command").isVisible(), false, `${status}: re-collapsed approval hides command`);
}

/** Check allow, deny, stale replies, cancellation, safe text, drafts, and narrow screens. */
async function testApprovals(browser, output, errors) {
  // Native permission decisions stay inside the live exchange and preserve drafts.
  const approvalPage = await browser.newPage({viewport: {width: 1440, height: 950}});
  approvalPage.on("pageerror", error => errors.push(error.message));
  await approvalPage.goto("http://127.0.0.1:9137/preview/");
  await approvalPage.locator(".chat-row").first().waitFor();
  await approvalPage.locator("#new-chat").click();
  await approvalPage.locator("#message").fill("Request permission to read sensor history");
  await approvalPage.getByRole("button", {name: "Send message", exact: true}).click();
  await approvalPage.getByRole("button", {name: "Allow once", exact: true}).waitFor();
  // The step list starts closed, and the waiting request stays visible outside it.
  assert.equal(await approvalPage.locator("#activity-steps").isHidden(), true);
  // The waiting request is the last thing in view in the latest exchange, below the working lines. The place for the
  // words of the answer follows it, and stays hidden while there are none.
  assert.equal(await approvalPage.locator(".exchange:last-child > :visible").last().evaluate(el => el.classList.contains("permission-card")), true);
  const pendingBox = await approvalPage.locator(".permission-card").boundingBox();
  const messagesBox = await approvalPage.locator("#messages").boundingBox();
  assert.ok(pendingBox.y + pendingBox.height <= messagesBox.y + messagesBox.height + 1, "pending request is in view");
  assert.equal(await approvalPage.evaluate(() => document.querySelectorAll(".permission-card").length), 1);
  // The chat scrolls to a request once. A later redraw of the same request leaves the owner's place alone.
  await approvalPage.setViewportSize({width: 1440, height: 420});
  const overflow = await approvalPage.evaluate(async () => {
    // The page first brings the end of the chat back into view in the lower window.
    for (let frame = 0; frame < 3; frame += 1) await new Promise(requestAnimationFrame);
    const area = document.getElementById("messages");
    area.scrollTop = 0;
    return area.scrollHeight - area.clientHeight;
  });
  assert.ok(overflow > 150, `the chat must overflow for the scroll check (${overflow})`);
  await approvalPage.evaluate(() => {
    const retention = state.catalog?.backup_retention_days;
    state.catalog = {...state.catalog, backup_retention_days: (retention || 0) + 1};
    renderTask();
  });
  assert.equal(await approvalPage.evaluate(() => document.getElementById("messages").scrollTop), 0, "a redraw must not scroll to a request already shown");
  await approvalPage.setViewportSize({width: 1440, height: 950});
  const plain = approvalPage.locator(".permission-plain");
  assert.equal(await plain.count(), 3);
  assert.match(await plain.nth(0).textContent(), /^What changes:/);
  assert.match(await plain.nth(1).textContent(), /^Where:/);
  assert.match(await plain.nth(2).textContent(), /^The effect:/);
  const permissionTask = await approvalPage.evaluate(() => localStorage.getItem("codex-last-chat"));
  const permissionRecord = (await (await approvalPage.request.get(`http://127.0.0.1:9137/preview/tasks/${permissionTask}`)).json()).task.approvals[0];
  assert.equal(await approvalPage.locator(".permission-card img").count(), 0);
  assert.match(await approvalPage.locator(".permission-command").textContent(), /<img src=x onerror=alert\(1\)>/);
  assert.match(await approvalPage.locator(".permission-scope").textContent(), /^Allow once:.*outside the configured sandbox/);
  // A command offers the chat-wide answer after Allow once and Deny, with what it means. The
  // fixture runs each exchange in its own Codex process, so the worker names it for this message.
  const answers = await approvalPage.locator(".permission-action").allTextContents();
  assert.deepEqual(answers, ["Allow once", "Deny", "Allow for this message"]);
  assert.match(await approvalPage.locator(".permission-card").textContent(), /Allow for this message: Codex runs this same command in this folder without asking again/);
  assert.equal(await approvalPage.locator("#cancel").isVisible(), true);
  await approvalPage.locator("#message").fill("Keep this draft while permission is answered");
  await approvalPage.screenshot({path: path.join(output, "permission-desktop.png"), fullPage: true});
  await approvalPage.getByRole("button", {name: "Allow once", exact: true}).click();
  await approvalPage.locator(".permission-card strong").filter({hasText: "Allowed once"}).waitFor();
  assert.equal(await approvalPage.getByRole("button", {name: "Allow once", exact: true}).count(), 0);
  assert.equal(await approvalPage.locator("#message").inputValue(), "Keep this draft while permission is answered");
  const replayed = await approvalPage.request.post(`http://127.0.0.1:9137/preview/tasks/${permissionTask}/approvals/${permissionRecord.approval_id}`, {
    data: {turn_id: permissionRecord.turn_id, decision: "allow"},
  });
  assert.equal(replayed.status(), 409);
  await checkAnsweredCollapsed(approvalPage, "Allowed once");
  await approvalPage.locator("#new-chat").click();
  await approvalPage.locator("#message").fill("Request permission to test a denial");
  await approvalPage.getByRole("button", {name: "Send message", exact: true}).click();
  await approvalPage.getByRole("button", {name: "Deny", exact: true}).waitFor();
  await approvalPage.setViewportSize({width: 390, height: 844});
  if (await approvalPage.locator("body").evaluate(body => body.classList.contains("sidebar-open")))
    await approvalPage.locator("#close-sidebar").click();
  await approvalPage.waitForFunction(() => document.querySelector("#sidebar").getBoundingClientRect().right <= 0);
  const permissionBounds = await approvalPage.locator(".permission-card").evaluate(element => ({
    right: element.getBoundingClientRect().right, width: innerWidth,
    scroll: element.scrollWidth, client: element.clientWidth,
  }));
  assert.ok(permissionBounds.right <= permissionBounds.width, JSON.stringify(permissionBounds));
  assert.ok(permissionBounds.scroll <= permissionBounds.client, JSON.stringify(permissionBounds));
  await approvalPage.screenshot({path: path.join(output, "permission-mobile.png"), fullPage: true});
  assert.equal(await approvalPage.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await approvalPage.getByRole("button", {name: "Deny", exact: true}).click();
  await approvalPage.locator(".permission-card strong").filter({hasText: /^Denied$/}).waitFor();
  assert.equal(await approvalPage.locator(".permission-action").count(), 0);
  await checkAnsweredCollapsed(approvalPage, "Denied");
  await approvalPage.setViewportSize({width: 1440, height: 950});
  await approvalPage.locator("#new-chat").click();
  await approvalPage.locator("#message").fill("Request permission then cancel");
  await approvalPage.getByRole("button", {name: "Send message", exact: true}).click();
  await approvalPage.getByRole("button", {name: "Allow once", exact: true}).waitFor();
  await approvalPage.locator("#cancel").click();
  await approvalPage.locator(".permission-card strong").filter({hasText: /^Expired$/}).waitFor();
  assert.equal(await approvalPage.locator(".permission-action").count(), 0);
  await approvalPage.locator("#new-chat").click();
  await approvalPage.locator("#message").fill("Request permission with hidden command details");
  await approvalPage.getByRole("button", {name: "Send message", exact: true}).click();
  await approvalPage.getByRole("button", {name: "Deny", exact: true}).waitFor();
  assert.equal(await approvalPage.getByRole("button", {name: "Allow once", exact: true}).isDisabled(), true);
  assert.equal(await approvalPage.getByRole("button", {name: "Allow for this message", exact: true}).count(), 0);
  assert.match(await approvalPage.locator(".permission-note").textContent(), /redacted/);
  assert.doesNotMatch(await approvalPage.locator(".permission-card").textContent(), /private password/);
  await approvalPage.getByRole("button", {name: "Deny", exact: true}).click();
  await approvalPage.locator(".permission-card strong").filter({hasText: /^Denied$/}).waitFor();
  await approvalPage.locator("#new-chat").click();
  await approvalPage.locator("#message").fill("Request permission to rename a file");
  await approvalPage.getByRole("button", {name: "Send message", exact: true}).click();
  await approvalPage.getByRole("button", {name: "Allow once", exact: true}).waitFor();
  assert.match(await approvalPage.locator(".permission-card").textContent(), /update: \/other\/original.yaml/);
  assert.match(await approvalPage.locator(".permission-card").textContent(), /Move to: \/other\/renamed.yaml/);
  // A file change can be allowed for the rest of the exchange; the closed line and opened details say so.
  await approvalPage.getByRole("button", {name: "Allow for this message", exact: true}).click();
  await approvalPage.locator(".permission-card strong").filter({hasText: /^Allowed for this message$/}).waitFor();
  await approvalPage.waitForFunction(() => state.task?.status === "completed" && !state.busy);
  const renamedCard = approvalPage.locator("details.permission-card.is-answered");
  await renamedCard.locator("summary").click();
  assert.match(await renamedCard.locator(".permission-scope").textContent(), /without asking again.*until this message is done/i);
  assert.doesNotMatch(await renamedCard.textContent(), /file changes once|approve future requests/i);
  // Codex's own request before a tool call shows the tool and every argument, as text.
  await approvalPage.locator("#new-chat").click();
  await approvalPage.locator("#message").fill("Request permission to call a tool");
  await approvalPage.getByRole("button", {name: "Send message", exact: true}).click();
  await approvalPage.getByRole("button", {name: "Allow once", exact: true}).waitFor();
  const toolCard = approvalPage.locator(".permission-card");
  assert.match(await toolCard.textContent(), /Tool: home_assistant_mcp\.call_service_tool/);
  assert.match(await toolCard.textContent(), /What changes: Run the Home Assistant action notify\.notify\./);
  const toolArguments = await approvalPage.locator(".permission-command").textContent();
  assert.equal(JSON.parse(toolArguments).data.message, "Dinner is ready.\n<img src=x onerror=alert(1)>");
  assert.equal(await approvalPage.locator(".permission-card img").count(), 0);
  assert.equal(await approvalPage.getByRole("button", {name: "Allow once", exact: true}).isDisabled(), false);
  // A tool request has no chat-wide answer.
  assert.deepEqual(await approvalPage.locator(".permission-action").allTextContents(), ["Allow once", "Deny"]);
  await approvalPage.getByRole("button", {name: "Allow once", exact: true}).click();
  await approvalPage.locator(".permission-card strong").filter({hasText: /^Allowed once$/}).waitFor();
  // A request too long to show in full can only be denied.
  await approvalPage.locator("#new-chat").click();
  await approvalPage.locator("#message").fill("Request permission to call a tool, clipped");
  await approvalPage.getByRole("button", {name: "Send message", exact: true}).click();
  await approvalPage.getByRole("button", {name: "Deny", exact: true}).waitFor();
  assert.equal(await approvalPage.getByRole("button", {name: "Allow once", exact: true}).isDisabled(), true);
  assert.match(await approvalPage.locator(".permission-card").textContent(), /cannot be allowed here/);
  await approvalPage.getByRole("button", {name: "Deny", exact: true}).click();
  await approvalPage.locator(".permission-card strong").filter({hasText: /^Denied$/}).waitFor();
  // A tool of a ChatGPT app gets the same card, on a desktop and on a phone.
  for (const viewport of [{width: 1440, height: 950}, {width: 390, height: 844}]) {
    // The chat starts at desktop width, where the side bar and its New chat button show; then the screen narrows.
    await approvalPage.setViewportSize({width: 1440, height: 950});
    await approvalPage.locator("#new-chat").click();
    await approvalPage.locator("#message").fill("Request permission to use a ChatGPT app");
    await approvalPage.setViewportSize(viewport);
    if (await approvalPage.locator("body").evaluate(body => body.classList.contains("sidebar-open")))
      await approvalPage.locator("#close-sidebar").click();
    await approvalPage.getByRole("button", {name: "Send message", exact: true}).click();
    await approvalPage.getByRole("button", {name: "Allow once", exact: true}).waitFor();
    const appCard = approvalPage.locator(".permission-card");
    assert.match(await appCard.textContent(), /Tool: codex_apps\.create_pull_request/);
    assert.match(await appCard.textContent(), /Let GitHub run its tool create_pull_request/);
    assert.equal(JSON.parse(await approvalPage.locator(".permission-command").textContent()).draft, true);
    const cardBox = await appCard.boundingBox();
    assert.ok(cardBox.x >= 0 && cardBox.x + cardBox.width <= viewport.width + 1, "the card fits the screen");
    await approvalPage.getByRole("button", {name: "Allow once", exact: true}).click();
    await approvalPage.locator(".permission-card strong").filter({hasText: /^Allowed once$/}).waitFor();
  }
  await testSavedChoiceCards(approvalPage, output);
  await testStoppedEarly(approvalPage);
  await approvalPage.close();
}
/** Check saved approval cards after a reload: wider scopes, older records, one-use choices, and no second decision. */
async function testSavedChoiceCards(page, output) {
  await page.setViewportSize({width: 1440, height: 950});
  await page.waitForFunction(() => state.task?.status === "completed" && !state.busy);
  const id = await page.evaluate(() => localStorage.getItem("codex-last-chat"));
  const modeBefore = await page.evaluate(() => selectedPermissionMode());
  const oneUseScope = "Allow this one tool call once. Codex asks again before the next one.";
  const oneUseNote = "Known credentials are hidden. Allow once does not change your sandbox setting or approve future requests.";
  const pushChatScope = "Allow for this chat: Codex pushes any branch to any connected GitHub repository without asking again, " +
    "until the chat is paused or the app restarts. This also holds after a change of mode. Read only still refuses it. Everything else still asks.";
  const writeChatScope = "Allow for this chat: Codex opens and comments on pull requests and issues in any connected GitHub repository without asking again, " +
    "until the chat is paused or the app restarts. This also holds after a change of mode. Read only still refuses it. Everything else still asks.";
  const pushMessageScope = "Allow for this message: Codex pushes any branch to any connected GitHub repository without asking again, " +
    "until this message is done. Read only still refuses it. Everything else still asks.";
  const oneUsePromise = /asks again before the next|one tool call once|runs this call only|approve future requests|approve the next call/i;
  const makePush = (approvalId, branch, extra) => ({
    approval_id: approvalId, kind: "tool", can_allow: true, can_allow_chat: true,
    tool: "codex_github.github_push",
    arguments: JSON.stringify({branch, path: "/share/house", repository: "example-owner/house"}, null, 2),
    scope: oneUseScope, note: oneUseNote,
    confirmation: {
      what: `Push the branch ${branch} to the GitHub repository example-owner/house.`,
      where: "example-owner/house on GitHub.",
      effect: "The commits of that branch in /share/house go to GitHub, after the app's check for secrets. Everyone who can read the repository can then read them.",
    },
    ...extra,
  });
  const cases = [
    {
      name: "push for this chat",
      status: "Allowed for this chat",
      approval: makePush("saved-push-chat", "porch-lights", {
        status: "allowed", allowed_for: "Allowed for this chat", chat_span: "this chat",
        chat_label: "Allow for this chat", chat_scope: pushChatScope,
      }),
      scopeHas: [/pushes any branch.*without asking again/i, /until the chat is paused or the app restarts/i],
      cardLacks: [oneUsePromise],
    },
    {
      name: "issue write for this chat",
      status: "Allowed for this chat",
      approval: {
        approval_id: "saved-issue-chat", kind: "tool", status: "allowed", allowed_for: "Allowed for this chat",
        can_allow: true, can_allow_chat: true, chat_span: "this chat", chat_label: "Allow for this chat",
        tool: "codex_github.github_write",
        arguments: JSON.stringify({operation: "issue_open", repository: "example-owner/house", title: "Check porch sensor", body: "Check battery."}, null, 2),
        scope: oneUseScope, note: oneUseNote, chat_scope: writeChatScope,
        confirmation: {
          what: "Open an issue in the GitHub repository example-owner/house.",
          where: "example-owner/house on GitHub.",
          effect: "Everyone who can read the repository can read the text.",
        },
      },
      scopeHas: [/pull requests and issues.*without asking again/i, /until the chat is paused or the app restarts/i],
      cardLacks: [oneUsePromise],
    },
    {
      name: "push for this message",
      status: "Allowed for this message",
      approval: makePush("saved-push-message", "garden-notes", {
        status: "allowed", allowed_for: "Allowed for this message", chat_span: "this message",
        chat_label: "Allow for this message", chat_scope: pushMessageScope,
      }),
      scopeHas: [/pushes any branch.*without asking again/i, /until this message is done/i],
      cardLacks: [oneUsePromise],
    },
    {
      name: "older record without chat_scope",
      status: "Allowed for this chat",
      approval: makePush("saved-old-chat", "older-branch", {
        status: "allowed", allowed_for: "Allowed for this chat",
        note: "Known credentials are hidden. Allow once runs this call only; it does not change your permission mode or approve the next call.",
      }),
      scopeHas: [/this chat/i],
      cardLacks: [oneUsePromise],
    },
    {
      name: "Allow once",
      status: "Allowed once",
      approval: makePush("saved-allow-once", "once-branch", {
        status: "allowed", chat_span: "this chat", chat_label: "Allow for this chat", chat_scope: pushChatScope,
      }),
      scopeHas: [/once.*asks again/i],
      cardLacks: [/without asking again/i],
    },
    {
      name: "Deny",
      status: "Denied",
      approval: makePush("saved-deny", "denied-branch", {
        status: "denied", chat_span: "this chat", chat_label: "Allow for this chat", chat_scope: pushChatScope,
      }),
      scopeHas: [/once.*asks again/i],
      cardLacks: [/without asking again/i],
    },
  ];
  const taskPattern = `**/preview/tasks/${id}`;
  await page.route(taskPattern, async route => {
    try {
      const response = await route.fetch();
      const body = await response.json();
      if (body.task?.turns?.length) body.task.turns.at(-1).approvals = cases.map(item => item.approval);
      await route.fulfill({response, json: body});
    } catch (error) {
      if (!/disposed|has been closed/.test(error.message)) throw error;
    }
  });
  try {
    await page.reload();
    await page.waitForFunction(count => !state.loading && !state.busy && document.querySelectorAll("details.permission-card.is-answered").length === count, cases.length);
    for (const [index, item] of cases.entries()) {
      const card = page.locator("details.permission-card.is-answered").nth(index);
      assert.equal(await card.evaluate(el => el.open), false, `${item.name}: starts collapsed after reload`);
      assert.ok((await card.locator("summary").textContent()).startsWith(`${item.status}:`), `${item.name}: summary names decision`);
      await card.locator("summary").click();
      assert.equal(await card.evaluate(el => el.open), true, `${item.name}: opens on click`);
      const scope = card.locator(".permission-scope");
      assert.equal(await scope.isVisible(), true, `${item.name}: shows scope`);
      const scopeText = await scope.textContent();
      for (const pattern of item.scopeHas) assert.match(scopeText, pattern, `${item.name}: scope matches ${pattern}`);
      const cardText = await card.textContent();
      for (const pattern of item.cardLacks) assert.doesNotMatch(cardText, pattern, `${item.name}: card omits ${pattern}`);
      assert.equal(await card.locator(".permission-action").count(), 0, `${item.name}: no decision buttons`);
      assert.equal(await card.locator(".choices").count(), 0, `${item.name}: no second decision group`);
    }
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, "saved cards fit desktop");
    const firstCard = page.locator("details.permission-card.is-answered").first();
    await firstCard.scrollIntoViewIfNeeded();
    await page.screenshot({path: path.join(output, "permission-saved-desktop.png")});
    await page.setViewportSize({width: 390, height: 844});
    if (await page.locator("body").evaluate(body => body.classList.contains("sidebar-open")))
      await page.locator("#close-sidebar").click();
    await page.waitForFunction(() => document.querySelector("#sidebar").getBoundingClientRect().right <= 0);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, "saved cards fit mobile");
    await firstCard.scrollIntoViewIfNeeded();
    await page.screenshot({path: path.join(output, "permission-saved-mobile.png")});
    assert.equal(await page.evaluate(() => selectedPermissionMode()), modeBefore, "access mode does not change");
  } finally {
    await page.unroute(taskPattern);
    await page.setViewportSize({width: 1440, height: 950});
  }
}
/** Check the card under a scheduled run whose steps were refused: safe text, the message it sends, and Leave it. */
async function testStoppedEarly(page) {
  await page.setViewportSize({width: 1440, height: 950});
  await page.waitForFunction(() => state.task?.status === "completed" && !state.busy);
  const id = await page.evaluate(() => localStorage.getItem("codex-last-chat"));
  const steps = [
    {approval_id: "invented-1", what: "Lock the back door.", where: "lock.back_door.", effect: "The door locks."},
    {approval_id: "invented-2", what: "Change 1 file.", where: "<img src=x onerror=alert(1)>", effect: "One file changes."},
    {approval_id: "invented-3", what: `Run this command outside the sandbox: \`${"x".repeat(300)}…\`.`, where: "In /homeassistant.", effect: "A command runs."},
  ];
  await page.route(`**/preview/tasks/${id}`, async route => {
    try {
      const response = await route.fetch();
      const body = await response.json();
      if (body.task?.turns?.length) body.task.turns.at(-1).needs_yes = steps;
      await route.fulfill({response, json: body});
    } catch (error) {
      // The page reads its chat every second; a reload or a close can end such a read while it is answered here.
      if (!/disposed|has been closed/.test(error.message)) throw error;
    }
  });
  let sent = null;
  await page.route(`**/preview/tasks/${id}/continue`, async route => {
    sent = route.request().postDataJSON();
    await route.fulfill({json: {ok: true, task_id: id, status: "in_queue"}});
  });
  await page.reload();
  const card = page.locator("section.permission-card").filter({hasText: "This run stopped early"});
  await card.waitFor();
  assert.match(await card.textContent(), /<img src=x onerror=alert\(1\)>/);
  assert.equal(await card.locator("img").count(), 0);
  // Do it now sends the owner's own message, not a decision, and only that step leaves the card.
  await card.getByRole("button", {name: /^Do it now\s*Lock the back door/}).click();
  await page.waitForFunction(() => document.querySelectorAll("section.permission-card .choice").length === 2);
  assert.equal(sent.message, "Do this step now: Lock the back door. lock.back_door.");
  assert.equal("decision" in sent, false);
  // The message for a step whose words are cut says so, and says where the full step is.
  await page.waitForFunction(() => !state.busy);
  await card.getByRole("button", {name: /^Do it now\s*Run this command/}).click();
  await page.waitForFunction(() => document.querySelectorAll("section.permission-card .choice").length === 1);
  assert.ok(sent.message.startsWith(`Do this step now: ${steps[2].what} ${steps[2].where}`));
  assert.match(sent.message, /cut here.*full step is in this chat/);
  await card.getByRole("button", {name: "Leave it", exact: true}).click();
  await card.waitFor({state: "detached"});
  await page.reload();
  await page.locator(".exchange .answer").first().waitFor();
  assert.equal(await card.count(), 0);
}
module.exports = testApprovals;

/** Run these focused checks on their own when diagnosing the approval UI. */
async function main() {
  const output = process.env.CODEX_CHAT_QA_DIR || path.join(os.tmpdir(), "codex-chat-qa");
  fs.mkdirSync(output, {recursive: true});
  const browser = await chromium.launch({headless: true, ...(process.env.CODEX_CHAT_BROWSER ? {channel: process.env.CODEX_CHAT_BROWSER} : {})});
  try {
    const errors = [];
    await testApprovals(browser, output, errors);
    assert.deepEqual(errors, []);
    console.log("PASS: permission UI on desktop and mobile, allow/deny, stale replies, cancellation, drafts, and safe text.");
  } finally {
    await browser.close();
  }
}
if (require.main === module) main().catch(error => { console.error(error); process.exit(1); });
