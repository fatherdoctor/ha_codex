// The draft of each chat is kept past the close of the app: this window's own copy in sessionStorage and a shared
// copy in localStorage, restored once per chat in a new window. A send that the chat no longer matches warns once
// and then sends; a chat deleted elsewhere carries its text into a new chat. Run with tests/web_fixture.py serving
// the page; every text is synthetic. browser_smoke.cjs runs this file; it also runs alone.
const assert = require("node:assert/strict");
const path = require("node:path");

const BASE = "http://127.0.0.1:9137/preview/";
// A chat no other browser file touches, for the rows that only read or type into it.
const CHAT = "preview-14";
const TEXT = "Which invented lights are on the porch?";
const OTHER_TEXT = "A different invented question";
// The format the release branch kept the window's own copy in: plain text under the chat's key.
const LEGACY = "A draft kept before this change";
const WARNED = "Press Send again";
// One row per thing the person does, at a phone and at a desktop.
const VIEWPORTS = [
  ["phone", { width: 390, height: 844 }],
  ["desktop", { width: 1280, height: 900 }],
];

const box = (page) => page.locator("#message");
const slotFor = (id) => `codex-draft:${id || ""}`;
/** Open a chat, or a new one for null, and wait until it is loaded. */
const open = async (page, id) => {
  await page.evaluate((chat) => selectChat(chat), id);
  await page.waitForFunction((chat) => state.id === chat && !state.loading, id);
};
/** Make a finished chat for one row alone and read the list, so the page holds its row whatever ran before. */
const makeChat = async (page) => {
  const id = await page.evaluate(async () =>
    (await api("tasks", { prompt: "List the invented hall lights.", queue: true })).task_id);
  await page.waitForFunction(async (chat) =>
    (await api(`tasks/${encodeURIComponent(chat)}`)).task.status === "completed", id);
  await page.evaluate(() => loadList());
  assert.ok(await page.evaluate((chat) => state.chats.some((entry) => entry.task_id === chat), id),
    "the new chat is in the list");
  return id;
};
/** Delete a chat at the worker only, as another device does. */
const deleteElsewhere = (page, id) =>
  page.evaluate((chat) => api(`tasks/${encodeURIComponent(chat)}`, undefined, "DELETE"), id);
/** The stored draft record of a chat in one storage, or null. */
const stored = (page, which, id) =>
  page.evaluate(([w, key]) => {
    const raw = (w === "local" ? localStorage : sessionStorage).getItem(key);
    return raw === null ? null : JSON.parse(raw);
  }, [which, slotFor(id)]);
/** A new context and page with the page errors collected; routes and an init script are set before the load. */
async function openPage(browser, viewport, errors, { setup, routes } = {}) {
  const context = await browser.newContext({ viewport });
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  if (setup) await page.addInitScript(setup);
  for (const [pattern, handler] of routes || []) await page.route(pattern, handler);
  await page.goto(BASE);
  await page.waitForFunction(() => state.catalog && state.chats.length);
  return { context, page };
}
/** POST bodies whose URL the test accepts, in order. */
function trackPosts(page, test) {
  const posts = [];
  page.on("request", (request) => {
    if (request.method() === "POST" && test(request.url())) posts.push(request.postData() || "");
  });
  return posts;
}
// A new chat is created with a POST whose path is exactly the task collection.
const createsNewChat = (url) => /\/preview\/tasks$/.test(url);
// A send to an open chat goes to its continue endpoint.
const sendsContinue = (url) => url.includes("/continue");
/** Press Send and let the page settle; returns without asserting, so a warning (which sends nothing) is fine. */
const pressSend = async (page) => {
  await page.waitForFunction(() => !document.getElementById("send").disabled);
  await page.locator("#send").click();
  await page.waitForTimeout(250);
};
const shot = async (page, output, name) => {
  try {
    await page.screenshot({ path: path.join(output, name), animations: "disabled" });
  } catch (_) {
    /* A read-only output folder must not fail the row. */
  }
};

const ROWS = [
  {
    name: "a text written, the view closed, the page opened again",
    run: async ({ browser, viewport, output, errors, label }) => {
      const { context, page } = await openPage(browser, viewport, errors);
      await open(page, CHAT);
      await box(page).fill(TEXT);
      await page.close(); // The window's own copy goes with it; the shared copy stays.
      const again = await context.newPage();
      again.on("pageerror", (error) => errors.push(error.message));
      await again.goto(BASE);
      await again.waitForFunction(() => state.catalog && state.chats.length);
      await open(again, CHAT);
      assert.equal(await box(again).inputValue(), TEXT, label);
      await shot(again, output, `draft-keep-${label}-reopen.png`);
      await context.close();
    },
  },
  {
    name: "the text is sent, the box empties and no text of the chat is left",
    run: async ({ browser, viewport, errors, output, label }) => {
      const { context, page } = await openPage(browser, viewport, errors, {
        routes: [[`**/preview/tasks/${CHAT}/continue`, (route) =>
          route.fulfill({ json: { ok: true, task_id: CHAT, status: "in_queue" } })]],
      });
      await open(page, CHAT);
      await box(page).fill(TEXT);
      await page.waitForFunction(() => !document.getElementById("send").disabled);
      await page.locator("#send").click();
      await page.waitForFunction(() => !state.busy);
      assert.equal(await box(page).inputValue(), "", `${label}: the box is empty after the send`);
      assert.equal(await stored(page, "local", CHAT), null, `${label}: no shared text of the chat is left`);
      await shot(page, output, `draft-keep-${label}-sent.png`);
      await context.close();
    },
  },
  {
    name: "the page is reloaded, the text is still there",
    run: async ({ browser, viewport, errors, output, label }) => {
      const { context, page } = await openPage(browser, viewport, errors);
      await open(page, CHAT);
      await box(page).fill(TEXT);
      await page.reload();
      await page.waitForFunction(() => state.catalog && state.chats.length);
      await open(page, CHAT);
      assert.equal(await box(page).inputValue(), TEXT, `${label}: the reload keeps this window's text`);
      await shot(page, output, `draft-keep-${label}-reload.png`);
      await context.close();
    },
  },
  {
    name: "a window reloads and then empties its box, clearing the shared draft it wrote",
    run: async ({ browser, viewport, errors, output, label }) => {
      // This chat belongs to this row alone; no other file reads it.
      const id = label === "phone" ? "preview-17" : "preview-18";
      const { context, page } = await openPage(browser, viewport, errors);
      await open(page, id);
      await box(page).fill(TEXT);
      assert.ok((await stored(page, "local", id))?.write, `${label}: the write is stored with the text`);
      await page.reload();
      await page.waitForFunction(() => state.catalog && state.chats.length);
      // Reopening reads this window's copy and restores the write identifier that went with it.
      await open(page, id);
      await page.waitForFunction((text) => document.getElementById("message").value.includes(text), TEXT);
      assert.equal(await box(page).inputValue(), TEXT, `${label}: the text is still there after the reload`);
      // A later write in another chat must not take away this window's hold on the first chat's shared draft.
      await open(page, CHAT);
      await box(page).fill(OTHER_TEXT);
      await open(page, id);
      await box(page).fill(""); // Emptying the box clears this window's own shared draft.
      assert.equal(await stored(page, "local", id), null, `${label}: this window's own shared draft is cleared`);
      await shot(page, output, `draft-keep-${label}-emptied-after-reload.png`);
      await context.close();
    },
  },
  {
    name: "a draft an earlier version kept as plain text still comes back",
    run: async ({ browser, viewport, errors, output, label }) => {
      // A chat belonging to this row alone. The release branch stored the window's own copy as plain text under
      // the chat's key; seed that format before the page's own scripts run, then open the chat.
      const id = label === "phone" ? "preview-19" : "preview-20";
      const context = await browser.newContext({ viewport });
      const page = await context.newPage();
      page.on("pageerror", (error) => errors.push(error.message));
      await page.addInitScript(
        ([key, text]) => {
          sessionStorage.setItem(key, text);
        },
        [slotFor(id), LEGACY],
      );
      await page.goto(BASE);
      await page.waitForFunction(() => state.catalog && state.chats.length);
      await open(page, id);
      assert.equal(await box(page).inputValue(), LEGACY, `${label}: the plain-text draft of an earlier version is read`);
      assert.equal(await stored(page, "local", id), null, `${label}: reading the old copy writes no shared draft`);
      await shot(page, output, `draft-keep-${label}-legacy.png`);
      await context.close();
    },
  },
  {
    name: "the chat is deleted in this window, no text comes back for it",
    run: async ({ browser, viewport, errors, output, label }) => {
      const { context, page } = await openPage(browser, viewport, errors);
      const id = await makeChat(page);
      await open(page, id);
      await box(page).fill(TEXT);
      await page.evaluate((chat) => openDelete(chat), id);
      await page.locator("#delete-confirm").click();
      await page.waitForFunction(() => state.id === null && !document.getElementById("delete-dialog").open);
      assert.equal(await box(page).inputValue(), "", `${label}: the text does not move to the new chat`);
      assert.equal(await stored(page, "local", id), null, `${label}: the shared draft is gone`);
      assert.equal((await stored(page, "session", id))?.text || "", "", `${label}: the window draft is gone`);
      await shot(page, output, `draft-keep-${label}-deleted.png`);
      await context.close();
    },
  },
  {
    name: "another device deletes the chat, the draft stays and the next Send warns then sends",
    run: async ({ browser, viewport, errors, output, label }) => {
      // A refresh that finds the chat gone before Send.
      {
        const { context, page } = await openPage(browser, viewport, errors);
        const gone = await makeChat(page);
        await open(page, gone);
        await box(page).fill(TEXT);
        // Another device deletes the chat: the worker drops it, then a refresh here finds it gone.
        await deleteElsewhere(page, gone);
        await page.evaluate(() => loadList());
        await page.waitForFunction(() => state.id === null);
        assert.equal(await box(page).inputValue(), TEXT, `${label}: the draft is carried into the new chat`);
        // The text and its warning stay over a reload.
        await page.reload();
        await page.waitForFunction(() => state.catalog && state.chats.length);
        assert.equal(await box(page).inputValue(), TEXT, `${label}: the carried draft stays over a reload`);
        const posts = trackPosts(page, createsNewChat);
        await pressSend(page);
        assert.match(await page.locator("#notice").textContent(), new RegExp(WARNED), `${label}: the first Send warns`);
        assert.equal(await box(page).inputValue(), TEXT, `${label}: the text stays after the warning`);
        assert.equal(posts.length, 0, `${label}: the first Send sends nothing`);
        await shot(page, output, `draft-keep-${label}-carry.png`);
        await pressSend(page); // The next explicit press sends once in a new chat.
        await page.waitForTimeout(250);
        assert.equal(posts.length, 1, `${label}: the next Send sends once`);
        assert.ok(posts[0].includes(TEXT), `${label}: the sent text is the carried text`);
        await context.close();
      }
      // A Send that receives a 404 for the deleted chat before any refresh.
      {
        const { context, page } = await openPage(browser, viewport, errors, {
          routes: [
            [`**/preview/tasks/${CHAT}/continue`, (route) => route.fulfill({ status: 404, json: { error: "gone" } })],
          ],
        });
        await open(page, CHAT);
        await box(page).fill(TEXT);
        const newChats = trackPosts(page, createsNewChat);
        await pressSend(page); // The 404 send is itself the first press.
        await page.waitForFunction(() => state.id === null);
        assert.equal(await box(page).inputValue(), TEXT, `${label}: the 404 carries the draft into the new chat`);
        assert.match(await page.locator("#notice").textContent(), new RegExp(WARNED), `${label}: the 404 press warns`);
        await shot(page, output, `draft-keep-${label}-404.png`);
        await pressSend(page); // The next explicit press sends once in a new chat.
        await page.waitForTimeout(250);
        assert.equal(newChats.length, 1, `${label}: the next Send sends once`);
        assert.ok(newChats[0].includes(TEXT), `${label}: the sent text is the carried text`);
        await context.close();
      }
      // Reopening a remembered chat that another device deleted carries the draft into the new-chat box too, ahead
      // of the text that already waited there.
      {
        const { context, page } = await openPage(browser, viewport, errors);
        const reopened = await makeChat(page);
        await open(page, null);
        await box(page).fill(OTHER_TEXT);
        await open(page, reopened);
        await box(page).fill(TEXT);
        await deleteElsewhere(page, reopened);
        await page.reload();
        await page.waitForFunction(
          (text) => state.id === null && document.getElementById("message").value.includes(text),
          TEXT,
        );
        assert.equal(await box(page).inputValue(), `${TEXT}\n\n${OTHER_TEXT}`,
          `${label}: reopening a deleted chat keeps both texts`);
        await shot(page, output, `draft-keep-${label}-reopened-deleted.png`);
        await context.close();
      }
    },
  },
  {
    name: "the worker rejects a send for another reason, the unsent text stays",
    run: async ({ browser, viewport, errors, output, label }) => {
      const { context, page } = await openPage(browser, viewport, errors, {
        routes: [[`**/preview/tasks/${CHAT}/continue`, (route) => route.fulfill({ status: 500, json: { error: "worker failed" } })]],
      });
      await open(page, CHAT);
      await box(page).fill(TEXT);
      await pressSend(page);
      assert.equal(await box(page).inputValue(), TEXT, `${label}: the rejected send keeps the text in the box`);
      await page.reload();
      await page.waitForFunction(() => state.catalog && state.chats.length);
      await open(page, CHAT);
      assert.equal(await box(page).inputValue(), TEXT, `${label}: the unsent text survives reopening`);
      await shot(page, output, `draft-keep-${label}-rejected.png`);
      await context.close();
    },
  },
  {
    name: "sign out and back in, no text of the old session",
    run: async ({ browser, viewport, errors, output, label }) => {
      const { context, page } = await openPage(browser, viewport, errors, {
        routes: [
          ["**/preview/auth/logout", (route) => route.fulfill({ json: { ok: true } })],
          ["**/preview/auth/status", (route) => route.fulfill({ json: { ok: true, auth: { status: "authenticated", pending: false, codex_login: { status_ok: true, has_auth_file: true, message: "Signed in" } } } })],
        ],
      });
      await open(page, CHAT);
      await box(page).fill(TEXT);
      await page.evaluate(() => document.getElementById("logout").click());
      await page.waitForTimeout(250);
      assert.equal(await stored(page, "local", CHAT), null, `${label}: the shared draft is cleared on sign-out`);
      assert.equal((await stored(page, "session", CHAT))?.text || "", "", `${label}: the window draft is cleared on sign-out`);
      assert.equal(await box(page).inputValue(), "", `${label}: the visible box is cleared on sign-out`);
      await page.reload();
      await page.waitForFunction(() => state.catalog && state.chats.length);
      await open(page, CHAT);
      assert.equal(await box(page).inputValue(), "", `${label}: no text of the old session comes back`);
      await shot(page, output, `draft-keep-${label}-signed-out.png`);
      await context.close();
    },
  },
  {
    name: "two windows on one chat keep their own texts",
    run: async ({ browser, viewport, errors, output, label }) => {
      const context = await browser.newContext({ viewport });
      const listen = (page) => page.on("pageerror", (error) => errors.push(error.message));
      const first = await context.newPage();
      listen(first);
      await first.goto(BASE);
      await first.waitForFunction(() => state.catalog && state.chats.length);
      await open(first, CHAT);
      await box(first).fill(TEXT);
      const second = await context.newPage();
      listen(second);
      await second.goto(BASE);
      await second.waitForFunction(() => state.catalog && state.chats.length);
      await open(second, CHAT);
      await box(second).fill(OTHER_TEXT);
      // A reload of each shows its own text.
      await first.reload();
      await first.waitForFunction(() => state.catalog && state.chats.length);
      await open(first, CHAT);
      assert.equal(await box(first).inputValue(), TEXT, `${label}: the first window reloads its own text`);
      await second.reload();
      await second.waitForFunction(() => state.catalog && state.chats.length);
      await open(second, CHAT);
      assert.equal(await box(second).inputValue(), OTHER_TEXT, `${label}: the second window reloads its own text`);
      // A send in the first leaves the second's text, also after the second window closes.
      await first.route(`**/preview/tasks/${CHAT}/continue`, (route) =>
        route.fulfill({ json: { ok: true, task_id: CHAT, status: "in_queue" } }));
      await box(first).fill(TEXT);
      await first.waitForFunction(() => !document.getElementById("send").disabled);
      await first.locator("#send").click();
      await first.waitForFunction(() => !state.busy);
      await shot(first, output, `draft-keep-${label}-two-windows.png`);
      assert.equal(await box(second).inputValue(), OTHER_TEXT, `${label}: the other window keeps its text`);
      await second.close();
      const third = await context.newPage();
      listen(third);
      await third.goto(BASE);
      await third.waitForFunction(() => state.catalog && state.chats.length);
      await open(third, CHAT);
      assert.equal(await box(third).inputValue(), OTHER_TEXT, `${label}: the shared text of the other window survives its close`);
      await context.close();
      // When both close unsent, the last text written comes back.
      const plain = await browser.newContext({ viewport });
      const a = await plain.newPage();
      listen(a);
      await a.goto(BASE);
      await a.waitForFunction(() => state.catalog && state.chats.length);
      await open(a, CHAT);
      await box(a).fill(TEXT);
      const b = await plain.newPage();
      listen(b);
      await b.goto(BASE);
      await b.waitForFunction(() => state.catalog && state.chats.length);
      await open(b, CHAT);
      await box(b).fill(OTHER_TEXT); // Written last, so it is the one that comes back.
      await a.close();
      await b.close();
      const back = await plain.newPage();
      listen(back);
      await back.goto(BASE);
      await back.waitForFunction(() => state.catalog && state.chats.length);
      await open(back, CHAT);
      assert.equal(await box(back).inputValue(), OTHER_TEXT, `${label}: the last text written comes back`);
      await plain.close();
      // The window that wrote last sends: the other window's text stays, also after that other window closes.
      const last = await openPage(browser, viewport, errors);
      const other = last.page;
      await open(other, CHAT);
      await box(other).fill(TEXT);
      const sender = await last.context.newPage();
      listen(sender);
      await sender.route(`**/preview/tasks/${CHAT}/continue`, (route) =>
        route.fulfill({ json: { ok: true, task_id: CHAT, status: "in_queue" } }));
      await sender.goto(BASE);
      await sender.waitForFunction(() => state.catalog && state.chats.length);
      await open(sender, CHAT);
      await box(sender).fill(OTHER_TEXT);
      await pressSend(sender);
      await sender.waitForFunction(() => !state.busy && !document.getElementById("message").value);
      await other.waitForFunction(([key, text]) => (localStorage.getItem(key) || "").includes(text),
        [slotFor(CHAT), TEXT]);
      await other.close();
      await sender.close();
      const later = await last.context.newPage();
      listen(later);
      await later.goto(BASE);
      await later.waitForFunction(() => state.catalog && state.chats.length);
      await open(later, CHAT);
      assert.equal(await box(later).inputValue(), TEXT, `${label}: the text of the window that did not send survives`);
      await last.context.close();
    },
  },
  {
    name: "another device changes the chat while the text lies in the box, the first press warns",
    run: async ({ browser, viewport, errors, output, label }) => {
      // The table names three ways the chat can change while the text waits: a send from another device (the chat
      // gains a turn), a rename (the title changes), and the open turn ending (its status changes). Each reaches the
      // same revision check, so each is run here; the change is mocked through the task read, never persisted.
      const changes = [
        ["sent", (task) => ({
          ...task,
          turns: [...(task.turns || []),
            { turn_id: "invented-extra-turn", message: "A message from another device", created_at: "2026-09-20T10:00:00+00:00", status: "completed" }],
        })],
        ["renamed", (task) => ({ ...task, title: `${task.title} (renamed)` })],
        ["turn-ended", (task) => {
          const turns = task.turns || [];
          const last = turns.at(-1);
          // The open turn ends: its status becomes a finished one, different from the one it had.
          const status = last && last.status === "completed" ? "failed" : "completed";
          return { ...task, turns: [...turns.slice(0, -1), { ...(last || {}), status }] };
        }],
      ];
      for (const [kind, applyChange] of changes) {
        const { context, page } = await openPage(browser, viewport, errors);
        await open(page, CHAT);
        await box(page).fill(TEXT);
        // The change arrives from another device; a refresh brings the new chat state to this window.
        const task = await page.evaluate((id) => state.task, CHAT);
        await page.route(new RegExp(`/preview/tasks/${CHAT}$`), (route) =>
          route.fulfill({ json: { ok: true, task: applyChange(task) } }));
        await page.evaluate(() => fetchSelected(true));
        await page.waitForTimeout(150);
        const posts = trackPosts(page, sendsContinue);
        if (kind === "renamed") {
          // Enter held down is one press, so its repeats must not confirm the warning.
          await page.waitForFunction(() => !document.getElementById("send").disabled);
          await box(page).focus();
          await page.keyboard.down("Control");
          for (let repeat = 0; repeat < 3; repeat += 1) await page.keyboard.down("Enter");
          await page.keyboard.up("Enter");
          await page.keyboard.up("Control");
          await page.waitForTimeout(250);
        } else await pressSend(page);
        assert.match(await page.locator("#notice").textContent(), new RegExp(WARNED), `${label}/${kind}: the first press keeps the text and warns`);
        assert.equal(await box(page).inputValue(), TEXT, `${label}/${kind}: the text stays after the warning`);
        assert.equal(posts.length, 0, `${label}/${kind}: the first press sends nothing`);
        await shot(page, output, `draft-keep-${label}-${kind}.png`);
        // The next explicit press sends it once.
        await page.route(`**/preview/tasks/${CHAT}/continue`, (route) =>
          route.fulfill({ json: { ok: true, task_id: CHAT, status: "in_queue" } }));
        await pressSend(page);
        await page.waitForTimeout(250);
        assert.equal(posts.length, 1, `${label}/${kind}: the second press sends once`);
        assert.ok(posts[0].includes(TEXT), `${label}/${kind}: the sent text is the kept text`);
        await context.close();
      }
    },
  },
  {
    name: "a chat with no text has an empty box",
    run: async ({ browser, viewport, errors, output, label }) => {
      const { context, page } = await openPage(browser, viewport, errors);
      await open(page, CHAT);
      assert.equal(await box(page).inputValue(), "", `${label}: the box starts empty`);
      await page.reload();
      await page.waitForFunction(() => state.catalog && state.chats.length);
      await open(page, CHAT);
      assert.equal(await box(page).inputValue(), "", `${label}: the box stays empty over a reload`);
      await shot(page, output, `draft-keep-${label}-empty.png`);
      await context.close();
    },
  },
  {
    name: "a chat deleted elsewhere with an empty box does not hold back a brand-new message",
    run: async ({ browser, viewport, errors, output, label }) => {
      const { context, page } = await openPage(browser, viewport, errors);
      const gone = await makeChat(page);
      await open(page, gone);
      assert.equal(await box(page).inputValue(), "", `${label}: the box starts empty`);
      // Another device deletes the chat while this window holds nothing in the box; a refresh finds it gone, so the
      // carry moves no text and must leave the new chat unmarked.
      await deleteElsewhere(page, gone);
      await page.evaluate(() => loadList());
      await page.waitForFunction(() => state.id === null);
      assert.equal(await box(page).inputValue(), "", `${label}: the empty box stays empty after the carry`);
      // A brand-new message for the new chat must send on the first press; nothing was carried, so no warning.
      await box(page).fill("A brand new question for the new chat");
      const creates = trackPosts(page, createsNewChat);
      await page.waitForFunction(() => !document.getElementById("send").disabled);
      await page.locator("#send").click();
      await page.waitForTimeout(300);
      assert.equal(creates.length, 1, `${label}: the new message sends on the first press`);
      assert.doesNotMatch(await page.locator("#notice").textContent(), new RegExp(WARNED),
        `${label}: no warning for a message that never came from the deleted chat`);
      await shot(page, output, `draft-keep-${label}-empty-carry.png`);
      await context.close();
    },
  },
  {
    name: "a stopped chat's returned text, saved while its chat is closed, does not warn when reopened",
    run: async ({ browser, viewport, errors, output, label }) => {
      // The chat sits in the list but is not open, so a draft saved for it sees only the list's summary row, which
      // carries no turns (mirrors what Stop does to a chat the person has left: returnMessage puts the returned
      // text into that chat's draft).
      const { context, page } = await openPage(browser, viewport, errors);
      const id = await makeChat(page);
      await page.evaluate((chat) => returnMessage(chat, "The message Stop handed back"), id);
      // Open the chat and send the returned text; nothing changed in the chat, so the first press must send.
      await page.route(`**/preview/tasks/${id}/continue`, (route) =>
        route.fulfill({ json: { ok: true, task_id: id, status: "in_queue" } }));
      await open(page, id);
      await page.waitForFunction((text) => document.getElementById("message").value.includes(text),
        "The message Stop handed back");
      const posts = trackPosts(page, sendsContinue);
      await page.waitForFunction(() => !document.getElementById("send").disabled);
      await page.locator("#send").click();
      await page.waitForTimeout(300);
      assert.equal(posts.length, 1, `${label}: the reopened chat sends the returned text on the first press`);
      assert.doesNotMatch(await page.locator("#notice").textContent(), new RegExp(WARNED),
        `${label}: no warning although nothing changed in the chat`);
      await shot(page, output, `draft-keep-${label}-returned-text.png`);
      await context.close();
    },
  },
];

async function draftKeep(browser, output, errors) {
  const before = errors.length; // Page errors of earlier suites must not be blamed on these rows.
  for (const [label, viewport] of VIEWPORTS) {
    for (const row of ROWS) await row.run({ browser, output, errors, label, viewport });
  }
  assert.deepEqual(errors.slice(before), [], "the page reports no error");
  console.log("PASS: an unsent text stays when the app closes, a changed chat warns once, and a chat deleted elsewhere carries its text on");
}

module.exports = draftKeep;

if (require.main === module) {
  const { chromium } = require("playwright");
  (async () => {
    const output = process.env.CODEX_CHAT_QA_DIR || require("node:os").tmpdir();
    const browser = await chromium.launch();
    try {
      await draftKeep(browser, output, []);
    } finally {
      await browser.close();
    }
  })().catch((error) => {
    console.error(error);
    process.exit(1);
  });
}