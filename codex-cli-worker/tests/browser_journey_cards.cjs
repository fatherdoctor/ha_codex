// A request to save an automation, or to name a device, shows as a plain card with Save, Change and Cancel.
// Called from browser_smoke.cjs against web_fixture.py, which holds an allowed save until POST fixture/release.
const assert = require("node:assert/strict");
const path = require("node:path");

const PAGE = "http://127.0.0.1:9137/preview/";
const SIZES = [{ width: 820, height: 1180 }, { width: 390, height: 844 }];
const AUTOMATION = "Request permission to call the automation editor";
const DEVICE = "Request permission to call the device editor";
const PORCH = "Porch light at sunset";
const PLUG = "Reading lamp plug";
const PORCH_CARD = { tool: "automation", shows: [PORCH, "Turns on the porch light when the sun sets.",
                                                 "Does: light.turn_on on light.porch"] };
const PLUG_CARD = { tool: "device", shows: [`Name: ${PLUG}`, "Room: Living room"] };
const NOT_OUTSIDE = /YAML|entity|service|sandbox|tool|MCP/i;
const HINT = "What should be different?";

// `press` is the button, `decision` what the worker gets, `line` the closed line, `then` the line once the call ended.
const CASES = [
  { name: "save", message: AUTOMATION, ...PORCH_CARD, press: "Save", decision: "allow",
    line: `Saving: ${PORCH}`, then: `Saved: ${PORCH}`, picture: true },
  { name: "failed save", message: `${AUTOMATION}, which fails`, ...PORCH_CARD, press: "Save", decision: "allow",
    line: `Saving: ${PORCH}`, then: `Not saved: ${PORCH}` },
  { name: "cancel", message: AUTOMATION, ...PORCH_CARD, press: "Cancel", decision: "deny", line: `Not saved: ${PORCH}` },
  { name: "change", message: AUTOMATION, ...PORCH_CARD, press: "Change", decision: "deny", line: `Changing: ${PORCH}` },
  { name: "name and room", message: DEVICE, ...PLUG_CARD, press: "Save", decision: "allow",
    line: `Saving: ${PLUG}`, then: `Saved: ${PLUG}`, picture: true },
  { name: "long request", message: `${AUTOMATION}, clipped`, today: true, canAllow: false, picture: true },
  { name: "another request", message: "Request permission to call a tool", today: true, canAllow: true },
];

// Invented requests that the fixture does not send: the lines of the save card, or null for today's card.
const DRAWN = [
  { name: "a change", tool: "automation", lines: ["Codex says: Turns on the light.", "Changes an automation you have."],
    args: { operation: "save", title: "Porch", sentence: "Turns on the light.", request: "Light", config: {}, id: "1" } },
  { name: "a change with the worker's line", tool: "automation", confirmation: { does: "Does: lock.unlock on lock.front" },
    lines: ["Codex says: Turns on the light.", "Does: lock.unlock on lock.front", "Changes an automation you have."],
    args: { operation: "save", title: "Porch", sentence: "Turns on the light.", request: "Light", config: {}, id: "1" } },
  { name: "a restore", tool: "automation", lines: ["Puts back the earlier version."],
    args: { operation: "restore", title: "Porch", id: "1" } },
  { name: "only a room", tool: "device", lines: ["Room: Kitchen"],
    args: { operation: "name_room", device_id: "plug", area: "Kitchen" } },
  { name: "a change with the present name", tool: "automation", now: "Hall light",
    lines: ["Now: Hall light", "Codex says: Turns on the light.", "Changes an automation you have."],
    args: { operation: "save", title: "Porch", sentence: "Turns on the light.", request: "Light", config: {}, id: "1" } },
  { name: "a restore with the present name", tool: "automation", now: "Hall light",
    lines: ["Now: Hall light", "Puts back the earlier version."], args: { operation: "restore", title: "Porch", id: "1" } },
  { name: "a device with its present name", tool: "device", now: "Plug 1", lines: ["Now: Plug 1", "Name: Lamp plug"],
    args: { operation: "name_room", device_id: "plug", name: "Lamp plug" } },
  { name: "a missing field", tool: "automation", lines: null, args: { operation: "save", title: "Porch" } },
  { name: "an unknown field", tool: "device", lines: null,
    args: { operation: "name_room", device_id: "plug", name: "Plug", more: "x" } },
];

// How an allowed save ended, whether its message still runs, and the word on its closed line.
const ENDED = [["done", false, "Saved"], ["failed", false, "Not saved"], ["running", true, "Saving"],
  ["unconfirmed", true, "Not confirmed"], ["unconfirmed", false, "Not confirmed"], ["running", false, "Not confirmed"]];

/** The page is not wider than the screen, and the card ends inside it with nothing cut off. */
async function checkWidth(page, label) {
  const fits = await page.evaluate(() => {
    const card = document.querySelector(".permission-card");
    return document.documentElement.scrollWidth <= innerWidth && card.getBoundingClientRect().right <= innerWidth &&
      card.scrollWidth <= card.clientWidth;
  });
  assert.equal(fits, true, `${label}: nothing is wider than the screen`);
}

/** Wait for the text of the closed line. */
async function waitForLine(page, line) {
  await page.waitForFunction(
    text => document.querySelector("details.permission-card > summary")?.textContent === text, line);
}

/** A waiting save card: its words and buttons, and today's card folded below them. */
async function checkSaveCard(page, card, item, size, label) {
  assert.deepEqual(await card.locator(".permission-action").allTextContents(), ["Save", "Change", "Cancel"], label);
  const words = await card.evaluate(node => {
    const copy = node.cloneNode(true);
    copy.querySelector(".save-details").remove();
    // The word check is for the words Codex wrote; the worker's own "Does:" line may name services and entities.
    const codex = copy.cloneNode(true);
    for (const line of codex.querySelectorAll(":scope > p")) if (line.textContent.startsWith("Does: ")) line.remove();
    return { all: copy.textContent, codex: codex.textContent };
  });
  for (const text of item.shows) assert.ok(words.all.includes(text), `${label}: ${text}`);
  assert.doesNotMatch(words.codex, NOT_OUTSIDE, label);
  const least = size.width <= 700 ? 44 : 40;
  for (const button of await card.locator(".permission-action").all())
    assert.ok((await button.boundingBox()).height >= least, `${label}: a button is at least ${least} px high`);

  const details = card.locator(".save-details");
  assert.equal(await details.isVisible(), false, `${label}: the details start closed`);
  await card.getByRole("button", { name: "Show details", exact: true }).click();
  const record = await page.evaluate(() => state.task.turns.at(-1).approvals[0]);
  assert.equal(await details.locator(".permission-command").textContent(), record.arguments, label);
  assert.equal(JSON.parse(record.arguments).operation, item.tool === "device" ? "name_room" : "save", label);
  assert.equal(await details.locator(".permission-plain").count(), 3, label);
  assert.equal(await details.locator(".permission-note").textContent(), record.note, label);
  assert.ok((await details.textContent()).includes(`home_assistant_setup.${item.tool}`), label);
  await checkWidth(page, `${label}, open`);
  await card.getByRole("button", { name: "Hide details", exact: true }).click();
  assert.equal(await details.isVisible(), false, `${label}: the details close again`);
}

/** After Change the message box has the cursor and its question, until the next message is sent. */
async function checkChange(page, usual, label) {
  const box = page.locator("#message");
  assert.equal(await box.evaluate(node => node === document.activeElement), true, `${label}: the cursor`);
  assert.equal(await box.getAttribute("placeholder"), HINT, label);
  await page.waitForFunction(() => state.task?.status === "completed" && !state.busy);
  assert.equal(await box.getAttribute("placeholder"), HINT, `${label}: it stays when the answer ends`);
  await box.fill("Make it half an hour later");
  await page.getByRole("button", { name: "Send message", exact: true }).click();
  await page.waitForFunction(text => document.getElementById("message").placeholder === text, usual);
}

/** Send one message in a new chat, look at its card, answer it and follow its line. */
async function checkCase(page, output, size, item) {
  const label = `${item.name} at ${size.width}px`;
  await page.goto(PAGE);
  await page.locator(".chat-row").first().waitFor({ state: "attached" });
  const usual = await page.locator("#message").getAttribute("placeholder");
  await page.locator("#message").fill(item.message);
  await page.getByRole("button", { name: "Send message", exact: true }).click();
  const card = page.locator("section.permission-card");
  await card.waitFor();
  await checkWidth(page, label);
  if (item.picture)
    await card.screenshot({ path: path.join(output, `journey-${item.name.replaceAll(" ", "-")}-${size.width}.png`) });

  if (item.today) {
    assert.equal(await page.locator(".save-card").count(), 0, `${label}: today's card`);
    assert.equal(await card.locator("strong").textContent(), "Permission needed", label);
    assert.deepEqual(await card.locator(".permission-action").allTextContents(), ["Allow once", "Deny"], label);
    const allow = card.getByRole("button", { name: "Allow once", exact: true });
    assert.equal(await allow.isEnabled(), item.canAllow, `${label}: Allow once`);
    await card.getByRole("button", { name: "Deny", exact: true }).click();
    await page.locator("details.permission-card strong").filter({ hasText: /^Denied$/ }).waitFor();
  } else {
    await checkSaveCard(page, card, item, size, label);
    const sent = page.waitForRequest(request => request.method() === "POST" && request.url().includes("/approvals/"));
    await card.getByRole("button", { name: item.press, exact: true }).click();
    assert.equal((await sent).postDataJSON().decision, item.decision, label);
    await waitForLine(page, item.line);
    await page.waitForFunction(() => !state.busy);
    const words = await page.evaluate(() => $("messages").innerText + $("notice").innerText);
    assert.doesNotMatch(words, /Waiting for your permission|Review the permission request|Allowed once|Denied/, label);
    await checkWidth(page, `${label}, answered`);
    if (item.press === "Change") await checkChange(page, usual, label);
    if (item.then) {
      await page.evaluate(() => fetch("fixture/release", { method: "POST" }));
      await waitForLine(page, item.then);
    }
  }
  // The next case needs a free worker.
  await page.waitForFunction(() => state.task?.status === "completed" && !state.busy);
}

/** Draw the invented requests with the page's own function. */
async function checkDrawn(page) {
  for (const { name, tool, args, lines, now, confirmation } of DRAWN) {
    const drawn = await page.evaluate(({ tool, args, now, confirmation }) => {
      const card = renderApproval({
        approval_id: "invented", status: "pending", can_allow: true, tool: `home_assistant_setup.${tool}`,
        arguments: JSON.stringify(args), present_name: now, confirmation,
      }, "chat", "turn", true);
      return card.matches(".save-card") ? [...card.querySelectorAll(":scope > p")].map(node => node.textContent) : null;
    }, { tool, args, now, confirmation });
    assert.deepEqual(drawn, lines, name);
  }
  for (const [result, active, word] of ENDED) {
    const shown = await page.evaluate(({ result, active }) => renderApproval({
      approval_id: "invented", status: "allowed", can_allow: true, tool: "home_assistant_setup.automation",
      arguments: JSON.stringify({ operation: "restore", title: "Porch", id: "1" }), tool_result: result,
    }, "chat", "turn", active).querySelector("summary > strong").textContent, { result, active });
    assert.equal(shown, word, `${result}, ${active ? "running" : "ended"}`);
  }
}

module.exports = async function checkJourneyCards(browser, output, errors) {
  for (const viewport of SIZES) {
    const page = await browser.newPage({ viewport });
    page.on("pageerror", error => errors.push(error.message));
    // Each case starts in a new chat, not in the one of the case before.
    await page.addInitScript(() => localStorage.removeItem("codex-last-chat"));
    for (const item of CASES) await checkCase(page, output, viewport, item);
    await checkDrawn(page);
    await page.close();
  }
  assert.deepEqual(errors, [], "no page error");
};
