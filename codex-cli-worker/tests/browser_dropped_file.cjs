// What happens to a file that is dropped on the page: the row above the message box, the line for a file that stays
// out, and what the worker takes, with and without a text. One table, at a phone and at a desktop.
// Run with tests/web_fixture.py serving the page; every file and message here is synthetic.
// browser_smoke.cjs runs this file; it also runs alone.
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const zlib = require("node:zlib");

const BASE = "http://127.0.0.1:9137/preview/";
const SIZES = [
  { size: "phone", viewport: { width: 390, height: 844 } },
  { size: "desktop", viewport: { width: 1280, height: 900 } },
];
const PHOTO_EDGE = 2000;
const PHOTO_BYTES = 1024 * 1024;
const TEXT = "Look at these invented files.";

/** Build a wide PNG that says it is animated. */
function movingPng(width, height) {
  const crc = (buf) => {
    let c = 0xffffffff;
    for (const b of buf) {
      c ^= b;
      for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    }
    return (c ^ 0xffffffff) >>> 0;
  };
  const number = (value) => {
    const buf = Buffer.alloc(4);
    buf.writeUInt32BE(value);
    return buf;
  };
  const chunk = (tag, ...data) => {
    const body = Buffer.concat([Buffer.from(tag), ...data]);
    return Buffer.concat([number(body.length - 4), body, number(crc(body))]);
  };
  const row = Buffer.concat([Buffer.from([0]), Buffer.alloc(width * 3, 0x80)]);
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk("IHDR", number(width), number(height), Buffer.from([8, 2, 0, 0, 0])),
    chunk("acTL", number(1), number(0)),
    // The one frame: its number, size and place, a tenth of a second, and no blending.
    chunk("fcTL", number(0), number(width), number(height), number(0), number(0), Buffer.from([0, 1, 0, 10, 0, 0])),
    chunk("IDAT", zlib.deflateSync(Buffer.concat(Array(height).fill(row)))),
    chunk("IEND"),
  ]);
}

/** Draw a noisy JPEG in the page, so that a large one is also heavy. */
async function photo(page, width, height) {
  const data = await page.evaluate(([width, height]) => {
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const pen = canvas.getContext("2d");
    const pixels = pen.createImageData(width, height);
    for (let at = 0; at < pixels.data.length; at++)
      pixels.data[at] = at % 4 === 3 ? 255 : 96 + Math.random() * 64;
    pen.putImageData(pixels, 0, 0);
    return canvas.toDataURL("image/jpeg", 0.92).split(",")[1];
  }, [width, height]);
  return Buffer.from(data, "base64");
}

const NUMBERED = ["one", "two", "three", "four", "five", "six", "seven"].map((name) => `${name}.txt`);
/** The files of the table, by name. Three kilobytes each, so the row shows a known size. */
async function makeFiles(page) {
  const text = (start) => Buffer.from(start.padEnd(3 * 1024, "a"));
  return {
    "notes.txt": text("An invented note. "),
    "lights.yaml": text("alias: "),
    "script.py": text("# "),
    "manual.pdf": text("%PDF-1.7\n"),
    "backup.zip": text("PK"),
    ...Object.fromEntries(NUMBERED.map((name) => [name, text(name)])),
    "large.jpg": await photo(page, 4000, 3000),
    "small.jpg": await photo(page, 640, 480),
    "moving.png": movingPng(2100, 2),
  };
}

// drop: the names dropped at once. type: the type the browser gives, when it is not the one of the name.
// on: where the drop lands, when it is not the message box. goesIn: what the worker then holds: [name, kind].
// said: what the one line names, in any wording: the file that stays out, and the kinds that go in. same: the bytes arrive unchanged.
// text: "" sends without a text, first to start a chat and then to continue it. picture: the name of the screenshot.
const file = (name) => [name, "file"];
const ROWS = [
  { name: "a text file", drop: ["notes.txt"], goesIn: [file("notes.txt")], same: true },
  { name: "a YAML file", drop: ["lights.yaml"], goesIn: [file("lights.yaml")], same: true, picture: "row" },
  { name: "a Python file", drop: ["script.py"], goesIn: [file("script.py")], same: true },
  { name: "a PDF", drop: ["manual.pdf"], goesIn: [file("manual.pdf")], same: true },
  { name: "a file with no type", drop: ["notes.txt"], type: "", goesIn: [file("notes.txt")], same: true },
  {
    name: "a kind the add-on does not take", drop: ["backup.zip"], goesIn: [], picture: "refused",
    said: [/backup\.zip/, /\btext/i, /\bsource/i, /\bconfig/i, /\bpdf/i, /\bpng/i, /\bjpe?g/i, /\bgif/i, /\bwebp/i],
  },
  { name: "a photo of 4000 pixels", drop: ["large.jpg"], goesIn: [["large.jpg", "image"]], picture: "photo" },
  { name: "a photo when conversion fails", drop: ["large.jpg"], goesIn: [["large.jpg", "image"]], same: true, failConversion: true },
  { name: "a small photo", drop: ["small.jpg"], goesIn: [["small.jpg", "image"]], same: true },
  { name: "a small photo with no type", drop: ["small.jpg"], type: "", goesIn: [["small.jpg", "image"]], same: true },
  { name: "a wide moving picture", drop: ["moving.png"], goesIn: [["moving.png", "image"]], same: true },
  { name: "a document without a text", drop: ["manual.pdf"], goesIn: [file("manual.pdf")], same: true, text: "" },
  { name: "a photo without a text", drop: ["small.jpg"], goesIn: [["small.jpg", "image"]], same: true, text: "" },
  {
    name: "two files at once", drop: ["notes.txt", "small.jpg"], same: true,
    goesIn: [file("notes.txt"), ["small.jpg", "image"]],
  },
  {
    name: "seven files at once", drop: NUMBERED, goesIn: NUMBERED.slice(0, 6).map(file), same: true,
    said: [/seven\.txt/], picture: "seven",
  },
  { name: "a drop on the chat list", drop: ["notes.txt"], on: "#chat-list", goesIn: [] },
];

/** Drop files from the disk on one part of the page; returns whether the page took the drop. */
async function drop(page, folder, { drop: names, type, on = "#composer" }) {
  await page.evaluate(() => {
    const input = Object.assign(document.createElement("input"), { type: "file", id: "drop-source", multiple: true });
    input.hidden = true;
    document.body.append(input);
  });
  await page.locator("#drop-source").setInputFiles(names.map((name) => path.join(folder, name)));
  const taken = await page.evaluate(([selector, type]) => {
    const source = document.getElementById("drop-source");
    const data = new DataTransfer();
    for (const item of source.files)
      data.items.add(type === null ? item : new File([item], item.name, { type }));
    source.remove();
    const event = new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: data });
    return !document.querySelector(selector).dispatchEvent(event);
  }, [on, type ?? null]);
  await page.waitForFunction(() => !preparingCount(state.files));
  return taken;
}

/** Check the rows above the message box and the line for what stays out. */
async function checkShown(page, row, files) {
  const shown = await page.locator(".pending-file").evaluateAll((items) =>
    items.map((item) => ({
      name: item.querySelector(".pending-name").textContent,
      size: item.querySelector(".pending-size").textContent,
      pictures: item.querySelectorAll("img").length,
      inside: item.getBoundingClientRect().right <= innerWidth,
    })),
  );
  assert.deepEqual(shown.map(({ name, pictures }) => [name, pictures ? "image" : "file"]), row.goesIn, row.name);
  for (const { name, size, inside } of shown) {
    assert.equal(inside, true, `${row.name}: ${name} runs out of the page`);
    if (files[name].length === 3 * 1024) assert.equal(size, "3 KB", `${row.name}: ${name}`);
    else assert.match(size, /^\d+(\.\d)? (KB|MB)$/, `${row.name}: ${name}`);
  }
  await page.waitForFunction(() =>
    [...document.querySelectorAll(".pending-file img")].every((img) => img.complete && img.naturalWidth > 0));
  const line = page.locator("#error");
  assert.equal(await line.isVisible(), Boolean(row.said), `${row.name}: the line about a file that stays out`);
  const said = await line.textContent();
  for (const named of row.said || []) assert.match(said, named, row.name);
  for (const [name] of row.goesIn) assert.ok(!said.includes(name), `${row.name}: ${name} went in, but "${said}"`);
}

/** Send with the button, and return the chat as the worker holds it, with what arrived of each file. */
async function send(page, text) {
  await page.locator("#message").fill(text);
  await page.waitForFunction(() => !document.getElementById("send").disabled);
  await page.locator("#send").click();
  await page.waitForFunction(() => !state.busy && state.id && state.task && !state.files.length);
  assert.equal(await page.locator("#error").isVisible(), false, await page.locator("#error").textContent());
  return page.evaluate(async () => {
    const { task } = await (await fetch(`tasks/${state.id}`)).json();
    const turn = task.turns.at(-1);
    const arrived = [];
    for (const item of turn.prompt_attachments) {
      const blob = await (await fetch(`tasks/${state.id}/attachments/${item.attachment_id}`)).blob();
      const hash = await crypto.subtle.digest("SHA-256", await blob.arrayBuffer());
      const bitmap = item.kind === "image" ? await createImageBitmap(blob) : null;
      arrived.push({
        name: item.name, kind: item.kind, size: blob.size, edge: bitmap && Math.max(bitmap.width, bitmap.height),
        hash: [...new Uint8Array(hash)].map((byte) => byte.toString(16).padStart(2, "0")).join(""),
      });
    }
    return { title: task.title, turns: task.turns.length, message: turn.message, arrived };
  });
}

const sha256 = (bytes) => crypto.createHash("sha256").update(bytes).digest("hex");

/** Check that the message of the chat holds the text and exactly the files that went in. */
function checkSent(sent, row, files, text, turns) {
  assert.equal(sent.turns, turns, row.name);
  assert.equal(sent.message, text, row.name);
  assert.deepEqual(sent.arrived.map(({ name, kind }) => [name, kind]), row.goesIn, row.name);
  for (const { name, size, edge, hash } of sent.arrived) {
    if (row.same) assert.equal(hash, sha256(files[name]), `${row.name}: ${name} changed on its way`);
    else {
      assert.ok(edge < PHOTO_EDGE, `${row.name}: ${edge} pixels`);
      assert.ok(size < PHOTO_BYTES, `${row.name}: ${size} bytes`);
    }
  }
}

/** A message with only files waits for its chat: it has no empty bubble, and Stop names the files it removes. */
async function checkWaiting(page, folder, output, size) {
  const names = ["notes.txt", "small.jpg"];
  await page.evaluate(() => selectChat(null));
  await send(page, "Take your time with this invented request.");
  await page.waitForFunction(() => taskActive());
  await drop(page, folder, { drop: names });
  await page.waitForFunction(() => !document.getElementById("send").disabled);
  await page.locator("#send").click();
  const waiting = page.locator("#messages .exchange.queued");
  await waiting.waitFor();
  await page.waitForFunction(() => {
    const img = document.querySelector("#messages .exchange.queued img");
    return !state.busy && img?.complete && img.naturalWidth > 0;
  });
  assert.equal(await waiting.locator(".message").count(), 0, `${size}: no empty bubble`);
  const shown = await waiting.textContent();
  for (const name of names) assert.ok(shown.includes(name), `${size}: ${name} waits, but "${shown}"`);
  await page.screenshot({ path: path.join(output, `files-only-waiting-${size}.png`), animations: "disabled" });

  await page.locator("#cancel").click();
  await waiting.waitFor({ state: "detached" });
  await page.waitForFunction(() => !state.busy && !taskActive());
  assert.equal(await page.locator("#error").isVisible(), true, `${size}: Stop says what it removed`);
  const said = await page.locator("#error").textContent();
  for (const name of names) assert.ok(said.includes(name), `${size}: Stop removed ${name}, but "${said}"`);
  assert.equal(await page.locator("#message").inputValue(), "", `${size}: no text comes back`);
  await page.screenshot({ path: path.join(output, `files-only-stopped-${size}.png`), animations: "disabled" });
  // The stand-in run ends only now; the next size needs its place.
  await page.evaluate(() => fetch("fixture/release", { method: "POST" }));
  await page.waitForFunction(async () =>
    !(await (await fetch("tasks?summary=true&limit=1")).json()).active_task_id, null, { polling: 200 });
}

async function testDroppedFile(browser, output, errors) {
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), "codex-dropped-"));
  let files = null;
  try {
    for (const { size, viewport } of SIZES) {
      const context = await browser.newContext({ viewport });
      const page = await context.newPage();
      page.on("pageerror", (error) => errors.push(error.message));
      const posted = [];
      page.on("request", (request) => {
        if (request.method() === "POST" && /\/tasks(\/[^/]+\/continue)?$/.test(request.url())) posted.push(request.url());
      });
      await page.goto(BASE);
      await page.waitForFunction(() => state.catalog && state.chats.length);
      if (!files) {
        files = await makeFiles(page);
        for (const [name, bytes] of Object.entries(files)) fs.writeFileSync(path.join(folder, name), bytes);
        assert.ok(files["large.jpg"].length > PHOTO_BYTES && files["small.jpg"].length < PHOTO_BYTES);
      }
      for (const item of ROWS) {
        const row = { ...item, name: `${item.name} (${size})` };
        await page.evaluate(() => selectChat(null));
        assert.equal(await page.locator("#send").isDisabled(), true, `${row.name}: nothing to send yet`);
        posted.length = 0;
        if (row.failConversion) await page.evaluate(() => {
          window.savedToBlob = HTMLCanvasElement.prototype.toBlob;
          HTMLCanvasElement.prototype.toBlob = () => { throw new Error("Conversion unavailable"); };
        });
        assert.equal(await drop(page, folder, row), !row.on, `${row.name}: the page takes the drop`);
        if (row.failConversion) await page.evaluate(() => { HTMLCanvasElement.prototype.toBlob = window.savedToBlob; });
        await checkShown(page, row, files);
        if (row.picture)
          await page.screenshot({ path: path.join(output, `dropped-${row.picture}-${size}.png`), animations: "disabled" });
        if (!row.goesIn.length) {
          assert.equal(await page.locator("#send").isDisabled(), true, `${row.name}: there is nothing to send`);
          assert.deepEqual(posted, [], `${row.name}: nothing is sent`);
          continue;
        }
        const text = row.text ?? TEXT;
        const started = await send(page, text);
        checkSent(started, row, files, text, 1);
        if (text) continue;
        assert.equal(started.title, row.goesIn[0][0], `${row.name}: the first file names the chat`);
        await drop(page, folder, row);
        await checkShown(page, row, files);
        checkSent(await send(page, text), row, files, text, 2);
        assert.deepEqual(posted.map((url) => url.endsWith("/continue")), [false, true], `${row.name}: both routes`);
      }
      await checkWaiting(page, folder, output, size);
      await context.close();
    }
    for (const [name, bytes] of Object.entries(files))
      assert.ok(fs.readFileSync(path.join(folder, name)).equals(bytes), `${name} changed on the disk`);
    console.log("PASS: dropped files go in as files or pictures, with or without a text, a line names what stays out, and a waiting message with only files shows them and Stop names them");
  } finally {
    fs.rmSync(folder, { recursive: true, force: true });
  }
}

module.exports = testDroppedFile;

if (require.main === module) {
  const { chromium } = require("playwright");
  (async () => {
    const output = process.env.CODEX_CHAT_QA_DIR || path.join(os.tmpdir(), "codex-chat-qa");
    fs.mkdirSync(output, { recursive: true });
    const browser = await chromium.launch();
    const errors = [];
    try {
      await testDroppedFile(browser, output, errors);
      assert.deepEqual(errors, []);
    } finally {
      await browser.close();
    }
  })().catch((error) => {
    console.error(error);
    process.exit(1);
  });
}
