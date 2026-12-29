// Uploading documents and pictures works when crypto.randomUUID is absent, as on plain http pages.
// Run with tests/web_fixture.py serving the page; every file and message here is synthetic.
// browser_smoke.cjs runs this file; it also runs alone.
const assert = require("node:assert/strict");
const zlib = require("node:zlib");

const BASE = "http://127.0.0.1:9137/preview/";

/** Build a tiny valid PNG so the upload check needs no binary fixture. */
function pngBuffer(width = 8, height = 6) {
  const table = [...Array(256)].map((_, n) => {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    return c >>> 0;
  });
  const crc = (buf) => {
    let c = 0xffffffff;
    for (const b of buf) c = table[(c ^ b) & 0xff] ^ (c >>> 8);
    return (c ^ 0xffffffff) >>> 0;
  };
  const chunk = (tag, data) => {
    const len = Buffer.alloc(4);
    len.writeUInt32BE(data.length);
    const body = Buffer.concat([Buffer.from(tag), data]);
    const sum = Buffer.alloc(4);
    sum.writeUInt32BE(crc(body));
    return Buffer.concat([len, body, sum]);
  };
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0);
  header.writeUInt32BE(height, 4);
  header[8] = 8;
  header[9] = 2;
  const row = Buffer.concat([Buffer.from([0]), Buffer.alloc(width * 3, 0x80)]);
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk("IHDR", header),
    chunk("IDAT", zlib.deflateSync(Buffer.concat(Array(height).fill(row)))),
    chunk("IEND", Buffer.alloc(0)),
  ]);
}

const UPLOADS = [
  {
    name: "notes.txt",
    input: "#document-input",
    mimeType: "text/plain",
    buffer: Buffer.from("synthetic note\n"),
  },
  {
    name: "manual.pdf",
    input: "#document-input",
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.7\nsynthetic\n"),
  },
  {
    name: "photo.png",
    input: "#file-input",
    mimeType: "image/png",
    buffer: pngBuffer(),
  },
];

/** Attach one file through its input and wait until the page finishes preparing it. */
async function attachFile(page, item) {
  await page.locator(item.input).setInputFiles({
    name: item.name,
    mimeType: item.mimeType,
    buffer: item.buffer,
  });
  await page.waitForFunction(
    (selector) =>
      document.querySelector(selector).files.length === 0 &&
      !document.querySelector(".pending-file.preparing"),
    item.input,
  );
  assert.equal(
    await page.locator("#error").isHidden(),
    true,
    `${item.name}: ${await page.locator("#error").textContent()}`,
  );
}

async function testHttpUpload(browser, errors) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  await page.addInitScript(() => {
    delete Crypto.prototype.randomUUID;
    if ("randomUUID" in crypto) {
      Object.defineProperty(crypto, "randomUUID", { value: undefined, configurable: true });
    }
  });
  try {
    await page.goto(BASE);
    await page.locator(".chat-row").first().waitFor({ state: "attached" });
    await page.waitForFunction(() => !document.querySelector("#picker-button").disabled);
    assert.equal(
      await page.evaluate(() => typeof globalThis.crypto?.randomUUID),
      "undefined",
      "crypto.randomUUID must be absent for this check",
    );

    const attached = [];
    for (const item of UPLOADS) {
      await attachFile(page, item);
      attached.push(item.name);
      assert.deepEqual(await page.locator(".pending-name").allTextContents(), attached, item.name);
    }

    // Removing one pending file leaves the others, proving fallback ids do not collide.
    const second = UPLOADS[1];
    await page.getByRole("button", { name: `Remove ${second.name}` }).click();
    assert.deepEqual(
      await page.locator(".pending-name").allTextContents(),
      [UPLOADS[0].name, UPLOADS[2].name],
      "removing one pending upload leaves the others",
    );
    await attachFile(page, second);
    assert.deepEqual(
      await page.locator(".pending-name").allTextContents(),
      [UPLOADS[0].name, UPLOADS[2].name, second.name],
    );

    const prompt = "Check these uploads over plain http.";
    await page.locator("#message").fill(prompt);
    await page.waitForFunction(() => !document.querySelector("#send").disabled);
    await page.locator("#send").click();
    await page
      .locator("#messages")
      .getByText(`Preview response: ${prompt}`, { exact: true })
      .waitFor();
    assert.equal(await page.locator("#error").isHidden(), true);
    assert.equal(await page.locator(".pending-file").count(), 0);
    assert.equal(await page.locator("#messages .user-attachments a.document-attachment").count(), 2);
    assert.equal(await page.locator("#messages .user-attachments img.attachment-image").count(), 1);

    const links = await page.evaluate(() => [
      ...[...document.querySelectorAll("#messages .user-attachments a.document-attachment")].map((node) => ({
        name: node.getAttribute("download"),
        url: node.href,
      })),
      ...[...document.querySelectorAll("#messages .user-attachments figure.attachment")].map((figure) => ({
        name: figure.querySelector("figcaption a")?.getAttribute("download"),
        url: figure.querySelector("img.attachment-image")?.src,
      })),
    ]);
    const byName = new Map(links.map((entry) => [entry.name, entry.url]));
    for (const item of UPLOADS) {
      const url = byName.get(item.name);
      assert.ok(url, `${item.name} is missing from the sent message`);
      const fetched = await page.evaluate(async (target) => {
        const response = await fetch(target);
        return {
          status: response.status,
          bytes: [...new Uint8Array(await response.arrayBuffer())],
        };
      }, url);
      assert.equal(fetched.status, 200, item.name);
      assert.deepEqual(Buffer.from(fetched.bytes), item.buffer, item.name);
    }
    console.log("PASS: documents and pictures upload without crypto.randomUUID");
  } finally {
    await context.close();
  }
}

module.exports = testHttpUpload;

if (require.main === module) {
  const { chromium } = require("playwright");
  (async () => {
    const browser = await chromium.launch();
    const errors = [];
    try {
      await testHttpUpload(browser, errors);
      assert.deepEqual(errors, []);
    } finally {
      await browser.close();
    }
  })().catch((error) => {
    console.error(error);
    process.exit(1);
  });
}
