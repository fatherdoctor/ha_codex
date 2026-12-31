// Where the pictures of an answer stand: above its text when Codex made them first, below it in every other case.
// Called from browser_smoke.cjs against web_fixture.py; the exchanges and their pictures are invented.
// Each case, on a phone and wide: the order of the parts, the space around them, and nothing wider than the answer.
const assert = require("node:assert/strict");
const path = require("node:path");

const PAGE = "http://127.0.0.1:9137/preview/";
const CHAT = "preview-00";
const SIZES = [{ width: 390, height: 844 }, { width: 1280, height: 900 }];
const FIRST = "before_answer";
const TEXT = "Here is your sheep.";
// A gap may differ from the style's 14 px by this much (rounding of the layout).
const GAP = 14;
const GAP_TOLERANCE = 2;
const SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="320" height="200"><rect width="320" height="200" fill="green"/></svg>';

/** One invented picture; its number names it in the measured order. Without a place, the record has no such field. */
function picture(number, place, missing = false) {
  return {
    attachment_id: (missing ? "f" : "a").repeat(31) + number, kind: "image", name: `picture-${number}.png`, size: 2048,
    ...(place === undefined ? {} : { place }),
  };
}

// The worker's note about pictures left out of a reply (left_out_note in uploads.py) comes as the reply's details.
const LEFT_OUT = "3 pictures were left out of this reply: 1 is larger than 25 MB and 2 are over the limit of 12 for one " +
  "reply. Ask for a smaller picture, or ask for the rest in a separate request.";

const CASES = [
  { name: "no picture", pictures: [], order: ["text", "end"] },
  { name: "no place", pictures: [picture(1)], order: ["text", "1", "end"] },
  { name: "before", pictures: [picture(1, FIRST)], order: ["1", "text", "end"], capture: "picture-place" },
  { name: "one of each", pictures: [picture(1), picture(2, FIRST)], order: ["2", "text", "1", "end"] },
  { name: "two of each", pictures: [picture(1, FIRST), picture(2), picture(3, FIRST), picture(4)],
    order: ["1", "3", "text", "2", "4", "end"] },
  { name: "unknown value", pictures: [picture(1, "somewhere")], order: ["text", "1", "end"] },
  { name: "before, missing file", pictures: [picture(1, FIRST, true)], order: ["missing", "text", "end"] },
  { name: "no place, missing file", pictures: [picture(1, undefined, true)], order: ["text", "missing", "end"] },
  { name: "before, no text", pictures: [picture(1, FIRST)], summary: "", order: ["1", "end"] },
  // The same reply without and with the note: the before and after pictures of the change that added it.
  { name: "left out, no note", pictures: [picture(1, FIRST), picture(2)], order: ["1", "text", "2", "end"],
    capture: "picture-left-out-before" },
  { name: "left out, with the note", pictures: [picture(1, FIRST), picture(2)], details: LEFT_OUT,
    order: ["1", "text", "note", "2", "end"], capture: "picture-left-out-after" },
];

/** Open the chat, and stop the reads that would put the fixture's own chat back over an invented one. */
async function openChat(browser, size, errors) {
  const page = await browser.newPage({ viewport: size });
  page.on("pageerror", (error) => errors.push(error.message));
  await page.route(/\/attachments\/a{31}\d$/, (route) => route.fulfill({ contentType: "image/svg+xml", body: SVG }));
  await page.route(/\/attachments\/f{31}\d$/, (route) => route.fulfill({ status: 404, body: "" }));
  await page.addInitScript((id) => localStorage.setItem("codex-last-chat", id), CHAT);
  await page.goto(PAGE);
  await page.waitForFunction((id) => state.id === id && state.task && !state.loading && polls.refresh.waiting, CHAT);
  await page.evaluate(() => {
    polls.refresh.stop();
    polls.activity.stop();
    state.generation++;
  });
  return page;
}

/** Draw one finished exchange, and wait until each picture is loaded or known as missing. */
async function draw(page, { pictures, summary = TEXT, details = "" }) {
  await page.evaluate(({ pictures, summary, details }) => {
    const time = "2026-01-01T10:00:00+00:00";
    const turn = {
      turn_id: "picture-place", message: "Draw a sheep", status: "completed", summary, details, attachments: pictures,
      created_at: time, started_at: time, completed_at: time,
    };
    state.task = { ...state.task, title: "Invented chat", status: "completed", turns: [turn], queued_message: null };
    // "loading" keeps the page from asking the worker for the steps of this invented exchange.
    state.activity = {
      id: state.id, turnId: turn.turn_id, seq: 0, steps: new Map(), running: false,
      startedAt: null, loaded: true, loading: true, expanded: null, open: new Set(),
    };
    renderTask(true);
    // A picture outside the view would wait for a scroll.
    for (const img of document.querySelectorAll("#messages .answer img")) img.loading = "eager";
  }, { pictures, summary, details });
  await page.waitForFunction(() => [...document.querySelectorAll("#messages .answer .attachment")].every((node) =>
    node.querySelector(".attachment-missing") || node.querySelector("img")?.naturalWidth > 0));
}

/** In the page: the parts of the answer in reading order, the space around its groups, and what is too wide. */
function measure(answer) {
  const bounds = answer.getBoundingClientRect();
  const name = (node) => {
    if (node.matches(".message")) return node.matches(".details") ? "note" : "text";
    if (node.matches(".turn-meta")) return "end";
    return node.querySelector("img")?.getAttribute("src").at(-1) || "missing";
  };
  const boxes = [...answer.children].map((node) => node.getBoundingClientRect());
  return {
    order: [...answer.querySelectorAll(".message, .attachment, .turn-meta")].map(name),
    groups: answer.querySelectorAll(".attachments").length,
    above: boxes[0].top - bounds.top + parseFloat(getComputedStyle(answer.firstElementChild).marginTop),
    gaps: boxes.slice(1).map((box, i) => box.top - boxes[i].bottom),
    wide: [...answer.querySelectorAll("*")].filter((node) => {
      const box = node.getBoundingClientRect();
      return box.left < bounds.left - 1 || box.right > bounds.right + 1;
    }).map((node) => node.className || node.tagName),
  };
}

module.exports = async function checkPicturePlace(browser, output, errors) {
  for (const size of SIZES) {
    const page = await openChat(browser, size, errors);
    for (const item of CASES) {
      const label = `${item.name} at ${size.width}px`;
      await draw(page, item);
      const answer = page.locator("#messages .answer");
      const measured = await answer.evaluate(measure);
      assert.deepEqual(measured.order, item.order, label);
      // A group without pictures draws nothing, so it leaves no empty space either.
      assert.equal(measured.groups, new Set(item.pictures.map(({ place }) => place === FIRST)).size, `${label}: groups`);
      assert.equal(measured.above, 0, `${label}: no space above the first part`);
      for (const gap of measured.gaps)
        assert.ok(Math.abs(gap - GAP) <= GAP_TOLERANCE, `${label}: uneven space ${measured.gaps}`);
      assert.deepEqual(measured.wide, [], `${label}: wider than the answer`);
      if (item.details)
        assert.ok((await answer.innerText()).includes(item.details), `${label}: the whole note shows`);
      if (item.capture)
        await answer.screenshot({ path: path.join(output, `${item.capture}-${size.width}.png`), animations: "disabled" });
    }
    await page.close();
  }
  assert.deepEqual(errors, [], "no page error");
};
