// A new chat starts on the model last chosen in the picker, as in the ChatGPT desktop app, against web_fixture.py.
// 1. A model chosen for a new chat is still chosen after a reload, and on another device.
// 2. The reset button returns new chats to the add-on default.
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
    assert.deepEqual(errors, []);
    console.log("PASS: a new chat starts on the last model chosen (reload, second device), and the reset button clears it.");
  } finally {
    await browser.close();
  }
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
