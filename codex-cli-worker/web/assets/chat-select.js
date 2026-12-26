"use strict";
// Select several chats in the side bar and archive, restore or delete them together: the ticks, the bar and the requests.
// Loads right before chat-shell.js, whose functions it uses only once every script has loaded.

// The ticked chats, and the list the mode began in ("recent" or "archived"); null while the mode is off.
state.picked = new Set();
state.pickList = null;
const chatBatch = {
  // The requests run. Nothing else may change the list, leave the side bar or start an action on a chat then.
  busy: false,
  action: "",
  progress: "",
  // The ids named in the open question before a delete, in the order of the list; null when it names one chat of a menu.
  plan: null,
  // Goes up when a batch or a list switch begins, so that a list answer asked for earlier is not used.
  mark: 0,
  // The open list has not loaded yet.
  listPending: true,
};
/** Why a chat cannot be ticked: its tooltip, and its words after "2 are" in the result of a batch. */
const PICK_BLOCKS = {
  working: { tip: "This chat is still working.", words: "still working" },
  queued: { tip: "This chat is waiting in the queue.", words: "waiting in the queue" },
  unstarted: { tip: "This chat is waiting for its first start.", words: "waiting for the first start" },
};
const BATCH_WORDS = {
  archive: { done: "Archived", now: "Archiving" },
  restore: { done: "Restored", now: "Restoring" },
  delete: { done: "Deleted", now: "Deleting" },
};
/** Whether the list shows boxes to tick. */
function selectingChats() {
  return state.pickList !== null;
}
/** Return the key in PICK_BLOCKS of what keeps a chat from being ticked, or "" when it can be. */
function pickBlock(id) {
  const chat = chatById(id);
  // The open chat is read on its own, so it can know of new work before the list does.
  const open = id === state.id ? state.task : null;
  if (open?.queued_message || state.queue.some((entry) => entry.task_id === id)) return "queued";
  if (chatWorks(id) || [chat?.status, open?.status].some((status) => ["queued", "running"].includes(status)))
    return "working";
  return !chat || chat.status === "in_queue" ? "unstarted" : "";
}
/** The ticked chats in the order of the list. */
function pickedInOrder() {
  return state.chats.map((chat) => chat.task_id).filter((id) => state.picked.has(id));
}
/** The loaded chats that can be ticked. */
function pickableChats() {
  return state.chats.map((chat) => chat.task_id).filter((id) => !pickBlock(id));
}
/** What the mode adds to the signature of renderList. */
function pickSignature() {
  return selectingChats() ? [state.pickList, [...state.picked], pickBlock(state.id)] : null;
}
/** Drop the ticks that the list no longer supports, and take back a question that named one of them. */
function syncPicks() {
  if (!selectingChats()) return;
  for (const id of state.picked) if (!chatById(id) || pickBlock(id)) state.picked.delete(id);
  if (!chatBatch.plan || chatBatch.busy) return;
  if (chatBatch.plan.every((id) => state.picked.has(id))) {
    $("delete-text").textContent = batchQuestion(chatBatch.plan); // A pin or a title may have changed.
    return;
  }
  chatBatch.plan = null;
  $("delete-dialog").close();
  sidebarError("The selected chats changed. Choose Delete again to confirm.");
}
/** Turn a row of the list into a checkbox. */
function pickRow(row, main, title) {
  const id = main.dataset.taskId;
  const block = PICK_BLOCKS[pickBlock(id)];
  const picked = state.picked.has(id);
  row.classList.add("pickable");
  row.classList.toggle("picked", picked);
  row.classList.toggle("blocked", Boolean(block));
  main.setAttribute("role", "checkbox");
  main.setAttribute("aria-checked", String(picked));
  main.setAttribute("aria-label", title);
  main.removeAttribute("aria-current");
  if (block) {
    main.setAttribute("aria-disabled", "true");
    main.title = block.tip;
  }
  const box = textNode("span", "", "pick-box");
  box.setAttribute("aria-hidden", "true");
  main.querySelector(".row-title").prepend(box);
  main.onclick = (event) => {
    // The list's own click handlers leave the terminal or the sign-in page for the chat; a tick opens none.
    event.stopPropagation();
    if (chatBatch.busy || pickBlock(id)) return;
    if (!state.picked.delete(id)) state.picked.add(id);
    renderSelectBar();
  };
  return row;
}
/** Update the bar, the rows and the buttons around them. controls() calls this too. */
function renderSelectBar() {
  const on = selectingChats();
  const busy = chatBatch.busy;
  if (on) renderList(); // Does nothing unless a tick, or what can be ticked, changed.
  $("list-heading").hidden = on;
  $("select-bar").hidden = !on;
  $("archive-list").disabled = busy;
  const count = !on ? "" : busy ? chatBatch.progress : `${state.picked.size} selected`;
  // Unchanged text is left alone, so a screen reader does not repeat it.
  if ($("select-count").textContent !== count) $("select-count").textContent = count;
  if (!on) return;
  const pickable = pickableChats();
  const idle = !busy && !state.busy && !state.settingsBusy && state.picked.size > 0;
  const name = state.pickList === "archived" ? "Restore" : "Archive";
  $("select-close").disabled = busy;
  $("select-all").disabled = busy || !pickable.length;
  $("select-all").setAttribute("aria-pressed", String(pickable.length > 0 && pickable.length === state.picked.size));
  $("select-archive").disabled = $("select-delete").disabled = !idle;
  $("select-archive").classList.toggle("restore", name === "Restore");
  $("select-archive").setAttribute("aria-label", name);
  $("select-archive").title = name;
}
/** Start the mode from the menu of a chat, with that chat ticked if it can be. */
function startSelecting(id) {
  if (chatBatch.busy || chatBatch.listPending) return;
  menu.returnId = null; // No dialog follows that would give the focus back to the menu's button.
  sidebarError(null);
  state.pickList ||= state.archived ? "archived" : "recent";
  if (!pickBlock(id)) state.picked.add(id);
  // From the title row of a phone the list is out of sight.
  if ($("sidebar").inert) sidebar(true);
  renderSelectBar();
  ($("chat-list").querySelector(`[data-task-id="${CSS.escape(id)}"]`) || $("select-close")).focus();
}
/** Leave the mode and forget the ticks. */
function endSelecting() {
  if (!selectingChats() || chatBatch.busy) return;
  const lost = $("select-bar").contains(document.activeElement) || document.activeElement === document.body;
  state.pickList = null;
  state.picked.clear();
  sidebarError(null);
  renderSelectBar();
  renderList();
  if (lost) $("refresh").focus(); // It takes the place of the bar.
}
/** Use the Escape key for the mode or the running requests. False when the side bar may have it. */
function selectEscape() {
  if (chatBatch.busy) return true;
  if (!selectingChats()) return false;
  // Escape closes an open window first; the mode stays.
  if (!document.querySelector("dialog[open]")) endSelecting();
  return true;
}
/** The list changes between recent and archived chats: end the mode and use no answer of the old list. */
function markListSwitch() {
  endSelecting();
  sidebarError(null);
  chatBatch.mark += 1;
  chatBatch.listPending = true;
  return chatBatch.mark;
}
/** The question before a delete of the ticked chats. */
function batchQuestion(ids) {
  if (ids.length === 1) return deleteQuestion(chatById(ids[0]));
  const pinned = ids.filter((id) => chatById(id)?.pinned).length;
  return `${ids.length} chats${pinned ? `, ${pinned} of them pinned,` : ""} and their saved history will be permanently deleted.`;
}
/** Open the delete dialog with this text, for one chat or for several. */
function showDeleteDialog(title, text, several = false) {
  $("delete-dialog").classList.toggle("delete-several", several);
  $("delete-title").textContent = title;
  $("delete-text").textContent = text;
  $("delete-text").hidden = false;
  $("delete-progress").hidden = true;
  $("delete-confirm").disabled = $("delete-cancel").disabled = false;
  dialogError("delete", null);
  $("delete-dialog").showModal();
  $("delete-cancel").focus();
}
/** Send the request of one chat and return how it ended: {kind, text}. A chat that works or waits is not sent. */
async function sendBatchItem(action, id) {
  // A message or a setting that is on its way for the open chat decides first whether the chat works.
  await openChatSettled(id);
  const block = pickBlock(id);
  if (block) return { kind: block };
  const path = `tasks/${encodeURIComponent(id)}`;
  try {
    if (action === "delete") await api(path, undefined, "DELETE");
    else await api(`${path}/archive`, { archived: action === "archive" });
  } catch (error) {
    // No complete answer came, so the worker may have done it or not.
    if (!(error.status >= 400)) return { kind: "lost" };
    if (action !== "delete" || error.status !== 404) {
      return error.status === 409 ? { kind: "working" } : { kind: "failed", text: error.message };
    }
  }
  await openChatSettled(id);
  if (action === "delete") await forgetChat(id, true);
  else {
    state.chats = state.chats.filter((chat) => chat.task_id !== id);
    if (state.id === id) await selectChat(null, false, true);
    renderList();
  }
  return { kind: "done" };
}
/** Wait while the page sends a message or saves settings in this chat; selectChat does nothing during that. */
async function openChatSettled(id) {
  while (id === state.id && (state.busy || state.settingsBusy))
    await new Promise((done) => setTimeout(done, 50));
}
/** Read the list once, and settle a chat without an answer where the fresh rows can. */
async function settleBatch(ids, outcome) {
  const data = await loadList(false, true).catch(() => null); // The result stays in view without the new list.
  const lost = ids.find((id) => outcome.get(id)?.kind === "lost");
  if (!data || !lost) return;
  if (data.tasks.some((chat) => chat.task_id === lost)) outcome.set(lost, { kind: "kept" });
  // A list that was read only in part says nothing about a chat that it does not show.
  else if (data.tasks.length >= data.total) outcome.set(lost, { kind: "done" });
}
/** Say what a batch did, how many chats it did not do, and the first reason. */
function batchResult(action, ids, outcome, titles) {
  const { done } = BATCH_WORDS[action];
  const past = done.toLowerCase();
  const kinds = ids.map((id) => outcome.get(id)?.kind || "untried");
  const text = [`${done} ${kinds.filter((kind) => kind === "done").length} of ${ids.length} ${ids.length === 1 ? "chat" : "chats"}.`];
  const refused = kinds.filter((kind) => !["done", "lost", "kept", "untried"].includes(kind));
  if (refused.length) {
    const many = refused.length > 1;
    const words = PICK_BLOCKS[refused[0]]?.words;
    if (words && refused.every((kind) => kind === refused[0]))
      text.push(`${refused.length} ${many ? "are" : "is"} ${words}. Try again when ${many ? "they are" : "it is"} done.`);
    else {
      text.push(`${refused.length} ${many ? "were" : "was"} not ${past}.`);
      text.push(words ? `The first one is ${words}. Try again when it is done.` : outcome.get(ids[kinds.indexOf(refused[0])]).text);
    }
  }
  const unsure = kinds.findIndex((kind) => ["lost", "kept"].includes(kind));
  if (unsure >= 0) {
    const title = `“${titles.get(ids[unsure])}”`;
    text.push(kinds[unsure] === "kept"
      ? `The connection was lost, and ${title} was not ${past}.`
      : `The connection was lost. It is not confirmed whether ${title} was ${past}.`);
  }
  const untried = kinds.filter((kind) => kind === "untried").length;
  if (untried) text.push(`${untried} ${untried === 1 ? "was" : "were"} not tried.`);
  return text.join(" ");
}
/** Say which chat of how many the requests have reached, in the bar and in the delete dialog. */
function showBatchProgress(text) {
  chatBatch.progress = text;
  $("delete-text").hidden = chatBatch.action === "delete";
  $("delete-progress").hidden = chatBatch.action !== "delete";
  $("delete-progress").textContent = text;
  renderSelectBar();
}
/** Run one action on the named chats, one after the other; a refusal does not stop the rest, a lost connection does. */
async function runBatch(action, ids) {
  const titles = new Map(ids.map((id) => [id, chatById(id)?.title || "Untitled chat"]));
  const outcome = new Map();
  Object.assign(chatBatch, { busy: true, action, plan: null, mark: chatBatch.mark + 1 });
  sidebarError(null);
  try {
    controls();
    for (const [index, id] of ids.entries()) {
      showBatchProgress(`${BATCH_WORDS[action].now} ${index + 1} of ${ids.length}…`);
      outcome.set(id, await sendBatchItem(action, id));
      if (outcome.get(id).kind === "lost") break;
    }
    await settleBatch(ids, outcome);
  } finally {
    chatBatch.busy = false;
    $("delete-dialog").close();
    if (ids.every((id) => outcome.get(id)?.kind === "done")) endSelecting();
    else sidebarError(batchResult(action, ids, outcome, titles));
    controls();
    // The pressed button was off meanwhile, so the focus may have nowhere to be.
    if (selectingChats() && document.activeElement === document.body) $("select-close").focus();
  }
}
/** The confirm button of the delete dialog, for the ticked chats that the question names. */
async function deletePicked() {
  if (chatBatch.busy) return;
  if (state.busy || state.settingsBusy) {
    dialogError("delete", "The page is still sending or saving. Try again in a moment.");
    return;
  }
  dialogError("delete", null);
  $("delete-confirm").disabled = $("delete-cancel").disabled = true;
  await runBatch("delete", chatBatch.plan);
}
$("select-close").onclick = () => endSelecting();
$("select-all").onclick = () => {
  if (chatBatch.busy) return;
  const pickable = pickableChats();
  state.picked = new Set(pickable.length === state.picked.size ? [] : pickable);
  renderSelectBar();
};
$("select-archive").onclick = async () => {
  if (chatBatch.busy || state.busy || state.settingsBusy) return;
  renderSelectBar(); // Drops a tick that no longer holds.
  const ids = pickedInOrder();
  if (ids.length) await runBatch(state.pickList === "archived" ? "restore" : "archive", ids);
};
$("select-delete").onclick = () => {
  if (chatBatch.busy || state.busy || state.settingsBusy) return;
  renderSelectBar();
  const ids = pickedInOrder();
  if (!ids.length) return;
  menu.returnId = null;
  chatBatch.plan = ids;
  showDeleteDialog(ids.length > 1 ? `Delete ${ids.length} chats?` : "Delete chat?", batchQuestion(ids), ids.length > 1);
};
// Nothing closes the dialog while it shows the progress: not a press outside it (studio.js sends "cancel" for that),
// not Escape, and where a browser closes it all the same (a second Escape, the Back button of a phone) it opens again.
$("delete-dialog").addEventListener("cancel", (event) => {
  if (chatBatch.busy) event.preventDefault();
});
document.addEventListener("keydown", (event) => {
  if (chatBatch.busy && event.key === "Escape") event.preventDefault();
}, true);
$("delete-dialog").addEventListener("close", () => {
  if (chatBatch.busy && chatBatch.action === "delete") $("delete-dialog").showModal();
  else if (!$("delete-dialog").open) chatBatch.plan = null;
});
