// The popups and buttons have the shapes of Home Assistant, and the chat list is wider on a big screen.
// Called from browser_smoke.cjs against web_fixture.py. Every chat and request is synthetic.
// 1. Each screen: the width of the list, the corners of every dialog, the two questions, the chat menu, and the
//    permission card, on which no button is filled.
// 2. The width of the list: a width set by hand stays, and a double click returns to the default of the window.
const assert = require("node:assert/strict");
const path = require("node:path");

const PAGE = "http://127.0.0.1:9137/preview/";
const CLEAR = "rgba(0, 0, 0, 0)";
const PILL = 40;
// `list` is the width of the chat list, `tap` the height that takes a press; the pill in it is always 40 px high.
const SCREENS = [
  { width: 2560, height: 1440, list: 360, tap: 40, picture: true },
  { width: 1280, height: 800, list: 260, tap: 40 },
  { width: 820, height: 1180, list: 260, tap: 44, touch: true },
  { width: 390, height: 844, list: 320, tap: 44, phone: true },
  { width: 360, height: 780, list: 310, tap: 44, phone: true, touch: true, picture: true },
];
const QUESTIONS = [
  { id: "delete-dialog", main: "delete-confirm", fill: "var(--error)" },
  { id: "full-access-dialog", main: "full-access-confirm", fill: "var(--ha-color-fill-primary-loud-resting, var(--accent))" },
];

/** In the page: the size, the pill inside the borders, the corners and the fill of each button. */
function buttonShapes(buttons) {
  return buttons.map((button) => {
    const style = getComputedStyle(button);
    return {
      name: button.textContent.trim(), height: button.getBoundingClientRect().height, pill: button.clientHeight,
      round: parseFloat(style.borderTopLeftRadius) >= button.clientHeight / 2, weight: style.fontWeight,
      fill: style.backgroundColor,
    };
  });
}

/** Every button is a pill of 40 px with weight 500, in an area of the height that this screen needs. */
function checkPills(shapes, screen, label) {
  for (const { name, height, pill, round, weight } of shapes)
    assert.deepEqual({ height, pill, round, weight }, { height: screen.tap, pill: PILL, round: true, weight: "500" },
      `${label}: ${name}`);
}

/** The rounded width of the chat list; on a phone it is the drawer. */
const listWidth = (page) =>
  page.locator("#sidebar").evaluate((list) => Math.round(list.getBoundingClientRect().width));

/** Wait until the chat list has this width. */
const waitForWidth = (page, width) => page.waitForFunction((expected) =>
  Math.round(document.getElementById("sidebar").getBoundingClientRect().width) === expected, width);

/** The delete question and the Full access question: 320 px, 24 px corners, no X, the main action filled at the right. */
async function checkQuestion(page, screen, question, label) {
  await page.evaluate((id) => {
    if (id === "delete-dialog") openDelete(state.chats[0].task_id);
    else document.getElementById(id).showModal();
  }, question.id);
  const dialog = page.locator(`#${question.id}`);
  await dialog.waitFor();
  const shape = await dialog.evaluate((node, { main, fill }) => {
    const probe = document.createElement("span");
    probe.style.backgroundColor = fill;
    node.append(probe);
    const wanted = getComputedStyle(probe).backgroundColor;
    probe.remove();
    const box = node.getBoundingClientRect();
    const last = document.getElementById(main).getBoundingClientRect();
    return {
      width: box.width, icons: node.querySelectorAll(".icon").length, wanted,
      gaps: [box.right - last.right, box.bottom - last.bottom],
    };
  }, question);
  assert.deepEqual([shape.width, shape.icons], [320, 0], `${label}: 320 px and no X`);
  assert.ok(shape.gaps.every((gap) => gap >= 0 && gap <= 24), `${label}: the actions are at the bottom right: ${shape.gaps}`);
  const buttons = await dialog.locator("button").evaluateAll(buttonShapes);
  checkPills(buttons, screen, label);
  assert.deepEqual(buttons.map((button) => button.fill), [CLEAR, shape.wanted], `${label}: only the main action is filled`);
}

/** The rows of the chat menu: 40 px, or 44 px and more for a finger; on a wide page with the corners of a dropdown. */
async function checkMenu(page, screen, label) {
  await page.evaluate(() => openChatMenu(state.chats[0].task_id));
  const menu = page.locator("#chat-menu");
  await menu.waitFor();
  const heights = await menu.locator('[role="menuitem"]:visible').evaluateAll((rows) =>
    rows.map((row) => row.getBoundingClientRect().height));
  assert.ok(heights.length > 5, `${label}: the menu has its rows`);
  if (screen.phone) assert.ok(heights.every((height) => height >= 44), `${label}: menu rows ${heights}`);
  else {
    assert.ok(heights.every((height) => height === screen.tap), `${label}: menu rows ${heights}`);
    assert.equal(await menu.evaluate((node) => getComputedStyle(node).borderTopLeftRadius), "8px", `${label}: menu corners`);
  }
}

/** A waiting permission request: three plain buttons, none of them filled. It is denied at the end. */
async function checkPermissionCard(page, screen, label, picture) {
  await page.locator("#message").fill("Request permission to read sensor history");
  await page.getByRole("button", { name: "Send message", exact: true }).click();
  const actions = page.locator(".permission-card .permission-action");
  await actions.first().waitFor();
  const buttons = await actions.evaluateAll(buttonShapes);
  assert.deepEqual(buttons.map(({ name, fill }) => [name, fill]),
    [["Allow once", CLEAR], ["Deny", CLEAR], ["Allow for this message", CLEAR]], `${label}: three plain buttons`);
  checkPills(buttons, screen, label);
  await picture("permission");
  await page.getByRole("button", { name: "Deny", exact: true }).click();
  // The next screen needs a free worker.
  await page.waitForFunction(() => state.task?.status === "completed" && !state.busy);
}

/** All shapes on one screen. */
async function checkScreen(browser, output, errors, screen) {
  const { width, height, touch = false, phone = false } = screen;
  const label = `${width}x${height}`;
  const context = await browser.newContext({ viewport: { width, height }, hasTouch: touch, isMobile: touch && phone });
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto(PAGE);
  await page.locator(".chat-row").first().waitFor({ state: "attached" });
  const picture = async (name) => {
    if (screen.picture)
      await page.screenshot({ path: path.join(output, `ha-shapes-${name}-${label}.png`), animations: "disabled" });
  };

  assert.equal(await listWidth(page), screen.list, `${label}: the width of the chat list`);
  const corners = await page.locator("dialog").evaluateAll((dialogs) =>
    dialogs.filter((dialog) => getComputedStyle(dialog).borderTopLeftRadius !== "24px").map((dialog) => dialog.id));
  assert.deepEqual(corners, [], `${label}: every dialog has corners of 24 px`);
  for (const question of QUESTIONS) {
    await checkQuestion(page, screen, question, `${label} ${question.id}`);
    await picture(question.id);
    await page.evaluate((id) => document.getElementById(id).close(), question.id);
  }
  await checkMenu(page, screen, label);
  await picture("menu");
  await page.evaluate(() => closeChatMenu());
  await checkPermissionCard(page, screen, `${label} permission card`, picture);
  await context.close();
}

/** The default follows the window; a width set by hand stays, also one that is the default of another window. */
async function checkListWidth(browser, errors) {
  const big = { width: 2560, height: 1440 };
  const small = { width: 1280, height: 800 };
  const context = await browser.newContext({ viewport: big });
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  const reload = async () => {
    await page.reload();
    await page.locator(".chat-row").first().waitFor();
  };
  await page.goto(PAGE);
  // Earlier versions saved their default on every visit, without a choice of the user.
  await page.evaluate(() => localStorage.setItem("codex-sidebar-width", "260"));
  await reload();
  assert.equal(await listWidth(page), 360, "a default that an earlier version saved is not a choice");
  await page.setViewportSize(small);
  await waitForWidth(page, 260);
  await page.setViewportSize(big);
  await waitForWidth(page, 360);

  for (let press = 0; press < 5; press++) await page.locator("#divider").press("ArrowLeft");
  await reload();
  assert.equal(await listWidth(page), 260, "260 px set by hand stays on a big screen");
  await page.locator("#divider").press("ArrowRight");
  await page.setViewportSize(small);
  await reload();
  assert.equal(await listWidth(page), 280, "a width set by hand stays in a smaller window");

  await page.locator("#divider").dblclick();
  await waitForWidth(page, 260);
  await page.setViewportSize(big);
  await waitForWidth(page, 360);
  await context.close();
}

module.exports = async function checkHaShapes(browser, output, errors) {
  for (const screen of SCREENS) await checkScreen(browser, output, errors, screen);
  await checkListWidth(browser, errors);
  assert.deepEqual(errors, [], "no page error");
};
