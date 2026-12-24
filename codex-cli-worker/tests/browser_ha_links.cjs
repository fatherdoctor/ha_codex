// Check which link targets in a message open a Home Assistant screen, against web_fixture.py.
const assert = require("node:assert/strict");

const WEB = "https://www.home-assistant.io/";
// Each row: the Markdown, then the path and the window of its link, or null when it stays text.
const CASES = [
  ...[
    "/config/integrations/dashboard",
    "/config/integrations/dashboard/add?domain=met_2",
    "/config/devices/dashboard",
    "/config/automation/dashboard",
    "/config/automation/edit/Evening_1700000000",
  ].flatMap((path) => [
    [`[open](${path})`, [path, "_top"]],
    // A picture never links to a screen.
    [`![open](${path})`, null],
  ]),
  ...[
    "/config/../config/devices/dashboard",
    "/config/automation/edit/17/extra",
    "/config/integrations/dashboard/add?domain=met&brand=other",
    "/config/integrations/dashboard/add?domain=Met",
    "//config/devices/dashboard",
    "/local/page.html",
    "javascript:void(0)",
  ].map((target) => [`[open](${target})`, null]),
  [`[open](${WEB})`, [WEB, "_blank"]],
  [`![open](${WEB})`, [WEB, "_blank"]],
];

/** Draw every case with the page's own Markdown function and read the link it made. */
async function testHaLinks(browser, _output, errors) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto("http://127.0.0.1:9137/preview/");
  await page.locator(".chat-row").first().waitFor();
  const table = [
    "| Markdown | Rendered |",
    "| --- | --- |",
    ...CASES.map(([text]) => `| \`${text}\` | ${text} |`),
  ].join("\n");
  const drawn = await page.evaluate((markdown) => {
    const node = renderMarkdown(markdown, "message");
    return Array.from(node.querySelectorAll("tbody tr"), (row) => {
      const [source, result] = row.cells;
      const link = result.querySelector("a");
      return [source.textContent, result.textContent, link && [link.getAttribute("href"), link.getAttribute("target")]];
    });
  }, table);
  assert.deepEqual(drawn, CASES.map(([text, link]) => [text, "open", link]));
  await page.close();
}

module.exports = testHaLinks;
