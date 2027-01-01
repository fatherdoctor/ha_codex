"use strict";
// The chat page frame and startup. Load this script last.

// chat-settings.js reads the list when the oldest working chat ends its answer; this does it for the others.
document.addEventListener("chat-exchange-end", () => {
  if (chatWorks(state.id) && state.active !== state.id) loadList().catch(() => {}); // The refresh reports worker problems.
});
const LAST_CHAT_KEY = "codex-last-chat";
/** Remember the open chat, or forget it for a new chat, so a reload returns to it. */
function rememberChat(id) {
  try {
    if (id) localStorage.setItem(LAST_CHAT_KEY, id);
    else localStorage.removeItem(LAST_CHAT_KEY);
  } catch (_) {
    /* Storage may be disabled. */
  }
}
/** Return the remembered chat id when it looks like a task id, else null. */
function rememberedChat() {
  try {
    const id = localStorage.getItem(LAST_CHAT_KEY);
    return id && /^[A-Za-z0-9_-]{1,80}$/.test(id) ? id : null;
  } catch (_) {
    return null;
  }
}
/**
 * Open the remembered chat at once, before the list loads, so the welcome
 * screen is not shown first. Resolves when the chat is loaded or given up.
 */
function reopenLastChat() {
  const id = rememberedChat();
  return id ? selectChat(id, true) : Promise.resolve();
}
/**
 * Open a chat, or the welcome screen for null, keeping the draft of the one
 * left. A 404 means the chat was deleted from another tab or device: a
 * remembered chat is forgotten without an error, and an unsent text of the
 * chat moves to the new chat.
 */
async function selectChat(id, restoring = false, keepSidebar = false) {
  if (state.busy || state.settingsBusy) return;
  closePicker();
  // The row may already have started since the last poll. A pending save handles its own outcome.
  if (state.edit && !state.edit.saving) recoverQueuedEdit(state.edit);
  state.drafts.set(state.id, $("message").value);
  state.draftFiles.set(state.id, state.files);
  state.id = id;
  rememberChat(id);
  state.files = state.draftFiles.get(id) || [];
  renderPending();
  state.task = null;
  showRetentionWarning(null);
  state.edit = null;
  state.generation++;
  state.signature = "";
  resetActivity(id);
  state.loading = Boolean(id);
  $("message").value = state.drafts.get(id) || "";
  resizeInput();
  showError(null);
  if (!keepSidebar) sidebar(false);
  renderList();
  controls();
  if (!id) {
    $("chat-title").textContent = "New chat";
    $("chat-status").textContent = "Your Home Assistant, with a little help.";
    $("messages").innerHTML = welcome; // Static, application-owned welcome content only.
    document.dispatchEvent(new Event("chat-view"));
    const generation = state.generation;
    if (!(await ensureFreshDefaults()) && state.id === null && state.generation === generation) {
      showError(defaultsRetryMessage);
    }
    return;
  }
  $("chat-title").textContent =
    state.chats.find((chat) => chat.task_id === id)?.title || "Conversation";
  $("chat-status").textContent = "Loading…";
  $("messages").replaceChildren(
    textNode("p", "Loading conversation…", "muted"),
  );
  try {
    await fetchSelected(true);
  } catch (error) {
    if (state.id !== id) return;
    const text = $("message").value;
    if (error.status === 404 && (restoring || text.trim())) {
      // The chat was deleted from another tab or device: carry its draft into the new-chat box.
      leaveGoneChat(id, { keepSidebar });
    } else showError(error);
  }
}
const menu = {
  id: null,
  trigger: null,
  point: null,
  // The pin value the menu offered when it opened, the opposite of the chat's pin at that moment;
  // the click sends this value, so an action the menu offered cannot undo a pin change since.
  pinChoice: null,
  returnId: null,
  // The title row's button that opened the menu, for the focus after a dialog; null for a row's menu.
  returnButton: null,
  longPress: null,
  pressStart: null,
  suppressClick: false,
};
/** Show or clear the error line of the chat list; a lost read has the connection line there, as in showError(). */
function sidebarError(error) {
  if (error?.lostRead) return;
  $("sidebar-error").textContent = error ? String(error.message || error) : "";
  $("sidebar-error").hidden = !error;
}
/** Show or clear the error line inside the named dialog. */
function dialogError(name, error) {
  $(name + "-error").textContent = error ? String(error.message || error) : "";
  $(name + "-error").hidden = !error;
}
/** Return the enabled, visible items of the chat actions menu. */
function menuItems() {
  return [...$("chat-menu").querySelectorAll('[role="menuitem"]')].filter(
    (item) => !item.disabled && item.offsetParent !== null,
  );
}
/** Place the desktop menu at the pointer or under its trigger, inside the viewport. */
function positionChatMenu() {
  const panel = $("chat-menu");
  panel.style.left = panel.style.top = "0px";
  const width = panel.offsetWidth;
  const height = panel.offsetHeight;
  const rect = menu.trigger?.getBoundingClientRect();
  let left = menu.point ? menu.point.x : rect ? rect.right - width : 8;
  let top = menu.point ? menu.point.y : rect ? rect.bottom + 4 : 8;
  if (!menu.point && rect && top + height > innerHeight - 8)
    top = rect.top - height - 4;
  left = Math.max(8, Math.min(left, innerWidth - width - 8));
  top = Math.max(8, Math.min(top, innerHeight - height - 8));
  panel.style.left = `${left}px`;
  panel.style.top = `${top}px`;
}
/** Hide the chat actions menu and optionally return focus to its trigger. */
function closeChatMenu(focus = false) {
  if ($("chat-menu").hidden) return;
  const trigger = menu.trigger;
  $("chat-menu").hidden = true;
  $("menu-scrim").hidden = true;
  menu.id = null;
  menu.trigger = null;
  menu.point = null;
  menu.pinChoice = null;
  for (const button of $("chat-list").querySelectorAll(
    '.row-menu[aria-expanded="true"]',
  ))
    button.setAttribute("aria-expanded", "false");
  for (const row of $("chat-list").querySelectorAll(".chat-row.menu-open"))
    row.classList.remove("menu-open");
  trigger?.setAttribute("aria-expanded", "false");
  if (focus && trigger?.isConnected) trigger.focus();
}
/** Show the actions for one chat, anchored to its button or as a sheet on phones. */
function openChatMenu(id, trigger, point = null) {
  const chat = chatOf(id);
  if (chatBatch.busy || (id && !chat)) return;
  if (id === menu.id && !$("chat-menu").hidden) return;
  closeChatMenu();
  closePicker();
  menu.id = id;
  menu.trigger =
    trigger ||
    $("chat-list").querySelector(`[data-menu-for="${CSS.escape(id || "")}"]`);
  menu.point = point;
  const panel = $("chat-menu");
  $("chat-menu-title").textContent = chat?.title || "New chat";
  menu.pinChoice = !chat?.pinned;
  panel.querySelector('[data-action="pin"]').textContent = chat?.pinned
    ? "Unpin chat"
    : "Pin chat";
  const remove = panel.querySelector('[data-action="delete"]');
  const working =
    ["queued", "running"].includes(chat?.status) || chatWorks(id);
  remove.disabled = working;
  const stopping = chat?.status === "stopping";
  remove.title = working && !stopping ? "Stop this task before deleting it." : "";
  remove.textContent = "Delete";
  // In the menu itself, because a phone shows no tooltip.
  if (stopping)
    remove.append(document.createElement("br"), textNode("small", "Still stopping. Delete it once it has stopped.", "muted"));
  const sheet = matchMedia("(max-width:700px)").matches;
  panel.classList.toggle("sheet", sheet);
  panel.style.left = panel.style.top = "";
  panel.hidden = false;
  $("menu-scrim").hidden = !sheet;
  if (!sheet) positionChatMenu();
  menu.trigger?.setAttribute("aria-expanded", "true");
  menu.trigger?.closest(".chat-row")?.classList.add("menu-open");
  for (const action of ["pin", "rename", "share", "schedule", "select", "delete", "archive"])
    panel.querySelector(`[data-action="${action}"]`)?.toggleAttribute("disabled", !id ||
      (action === "select" && chatBatch.listPending) ||
      (["delete", "archive"].includes(action) && (working || chatQueued(id))));
  panel.querySelector('[data-action="archive"]').textContent = chat?.archived ? "Restore chat" : "Archive";
  menuItems()[0]?.focus();
}
for (const button of titleMenus)
  button.onclick = () =>
    menu.trigger === button ? closeChatMenu(true) : openChatMenu(state.id, button);
/** Stop a pending long-press timer and forget where the press started. */
function cancelLongPress() {
  clearTimeout(menu.longPress);
  menu.longPress = null;
  menu.pressStart = null;
}
// A long press opens the menu, so the click released afterwards must not
// select the row, tap the scrim, or hit whatever ends up under the finger.
document.addEventListener(
  "click",
  (event) => {
    if (!menu.suppressClick) return;
    menu.suppressClick = false;
    event.preventDefault();
    event.stopPropagation();
  },
  true,
);
// Some browsers fire no click after a long press, so every new press starts
// fresh instead of letting a stale flag swallow the next tap on the menu.
document.addEventListener(
  "pointerdown",
  () => {
    menu.suppressClick = false;
  },
  true,
);
$("chat-list").addEventListener("pointerdown", (event) => {
  cancelLongPress();
  const row = event.target.closest(".row-main");
  if (!row || selectingChats() || !event.isPrimary || !["touch", "pen"].includes(event.pointerType))
    return;
  menu.pressStart = { x: event.clientX, y: event.clientY };
  menu.longPress = setTimeout(() => {
    menu.longPress = null;
    menu.suppressClick = true;
    if (navigator.vibrate) navigator.vibrate(10);
    openChatMenu(row.dataset.taskId);
  }, 500);
});
$("chat-list").addEventListener("pointermove", (event) => {
  if (
    menu.pressStart &&
    Math.hypot(
      event.clientX - menu.pressStart.x,
      event.clientY - menu.pressStart.y,
    ) > 10
  )
    cancelLongPress();
});
for (const type of ["pointerup", "pointercancel", "pointerleave"])
  $("chat-list").addEventListener(type, cancelLongPress);
$("chat-list").addEventListener("contextmenu", (event) => {
  const row = event.target.closest(".chat-row");
  if (!row) return;
  event.preventDefault();
  if (selectingChats()) return;
  const id = row.querySelector(".row-main").dataset.taskId;
  // Android raises contextmenu for the same long press; keep one menu and drop the click.
  const touch = Boolean(menu.pressStart);
  if (touch) menu.suppressClick = true;
  cancelLongPress();
  const point =
    !touch && event.clientX && event.clientY
      ? { x: event.clientX, y: event.clientY }
      : null;
  openChatMenu(id, null, point);
});
$("chat-list").addEventListener("keydown", (event) => {
  const row = event.target.closest(".row-main");
  if (
    row &&
    (event.key === "ContextMenu" || (event.shiftKey && event.key === "F10"))
  ) {
    event.preventDefault();
    if (!selectingChats()) openChatMenu(row.dataset.taskId);
  }
});
$("chat-list").addEventListener("scroll", () => {
  // Follow the row while it stays in view; close once it scrolls away.
  if (
    $("chat-menu").hidden ||
    $("chat-menu").classList.contains("sheet") ||
    titleMenus.includes(menu.trigger)
  )
    return;
  const list = $("chat-list").getBoundingClientRect();
  const rect = menu.trigger?.getBoundingClientRect();
  if (!rect || rect.bottom < list.top || rect.top > list.bottom)
    closeChatMenu();
  else positionChatMenu();
});
window.addEventListener("resize", () => closeChatMenu());
$("menu-scrim").onclick = () => closeChatMenu();
document.addEventListener("pointerdown", (event) => {
  if (
    !$("chat-menu").hidden &&
    !$("chat-menu").contains(event.target) &&
    event.target !== menu.trigger
  )
    closeChatMenu();
});
$("chat-menu").addEventListener("keydown", (event) => {
  const items = menuItems();
  const index = items.indexOf(document.activeElement);
  if (event.key === "Escape") {
    event.preventDefault();
    event.stopPropagation();
    closeChatMenu(true);
  } else if (event.key === "Tab") {
    closeChatMenu(true);
  } else if (["ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) {
    event.preventDefault();
    const next =
      event.key === "Home"
        ? 0
        : event.key === "End"
          ? items.length - 1
          : (index + (event.key === "ArrowDown" ? 1 : -1) + items.length) %
            items.length;
    items[next]?.focus();
  }
});
$("chat-menu").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-action]");
  if (!button || button.disabled) return;
  const id = menu.id;
  const action = button.dataset.action;
  const pinChoice = menu.pinChoice; // The choice the menu offered, read before the menu closes.
  menu.returnId = id;
  menu.returnButton = titleMenus.find((item) => item === menu.trigger) || null;
  closeChatMenu(action === "close" || action === "pin");
  if (action === "pin") await togglePin(id, pinChoice);
  else if (action === "rename") openRename(id);
  else if (action === "delete") openDelete(id);
  else if (action === "share") openShare(id);
  else if (action === "select") startSelecting(id);
  else document.dispatchEvent(new CustomEvent("thread-action", {detail: {action, id}}));
});
/** Send the pin value the menu offered for a chat, through the worker API, and re-sort the list. */
async function togglePin(id, choice) {
  const chat = chatOf(id);
  if (!chat) return;
  // The sidebar's error line is out of sight while a phone shows the chat.
  const showFailure = $("sidebar").inert ? showError : sidebarError;
  showFailure(null);
  try {
    const data = await api(`tasks/${encodeURIComponent(id)}/pin`, {
      pinned: choice,
    });
    chat.pinned = data.pinned;
    state.chats.sort(chatOrder);
    renderList();
  } catch (error) {
    showFailure(error);
  }
}
/** Open the rename dialog prefilled with the chat's current title. */
function openRename(id) {
  const chat = chatOf(id);
  if (!chat) return;
  $("rename-dialog").dataset.chatId = id;
  $("rename-input").value = chat.title || "";
  $("rename-save").disabled = false;
  dialogError("rename", null);
  $("rename-dialog").showModal();
  $("rename-input").select();
}
$("rename-cancel").onclick = () => $("rename-dialog").close();
$("rename-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const id = $("rename-dialog").dataset.chatId;
  const title = $("rename-input").value.replace(/\s+/g, " ").trim();
  if (!title) {
    dialogError("rename", "Enter a title for this chat.");
    return;
  }
  await busyAction($("rename-save"), async () => {
    const data = await api(`tasks/${encodeURIComponent(id)}/title`, { title });
    const chat = chatById(id);
    if (chat) chat.title = data.title;
    if (state.task?.task_id === id) state.task.title = data.title;
    if (state.id === id) $("chat-title").textContent = data.title;
    renderList();
    controls(); // A phone's title row takes the new title.
    $("rename-dialog").close();
  }, (error) => dialogError("rename", error));
});
/** Open the Share dialog for a chat: the whole chat, or its last lines. */
function openShare(id) {
  if (!chatById(id) && id !== state.id) return;
  $("share-dialog").dataset.chatId = id;
  $("share-download").disabled = false;
  dialogError("share", null);
  $("share-dialog").showModal();
  $("share-download").focus();
}
$("share-cancel").onclick = () => $("share-dialog").close();
$("share-lines").addEventListener("focus", () => {
  $("share-form").elements["share-range"].value = "last";
});
$("share-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const id = $("share-dialog").dataset.chatId;
  let query = "";
  if ($("share-form").elements["share-range"].value === "last") {
    const lines = Number($("share-lines").value);
    if (!Number.isInteger(lines) || lines < 1 || lines > 100000) {
      dialogError("share", "Enter a number of lines from 1 to 100000.");
      return;
    }
    query = `?lines=${lines}`;
  }
  await busyAction($("share-download"), async () => {
    const response = await pageFetch(`tasks/${encodeURIComponent(id)}/share${query}`, { cache: "no-store" });
    if (!response.ok) throw new Error("The chat could not be downloaded. Try again.");
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = `codex-chat-${id}.md`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    $("share-dialog").close();
  }, (error) => dialogError("share", error));
});
/** The question before the delete of one chat. */
function deleteQuestion(chat) {
  return `“${chat.title || "Untitled chat"}” and its saved history will be removed. This cannot be undone.`;
}
/** Open the delete confirmation dialog for a chat. */
function openDelete(id) {
  const chat = chatOf(id);
  if (!chat || chatBatch.busy) return;
  $("delete-dialog").dataset.chatId = id;
  chatBatch.plan = null;
  showDeleteDialog("Delete chat?", deleteQuestion(chat));
}
/** Take a deleted chat off the page: its row, settings and drafts, and the chat itself when it was open. */
async function forgetChat(id, keepSidebar = false) {
  state.chats = state.chats.filter((chat) => chat.task_id !== id);
  state.chatSettings.delete(id);
  if (state.id === id) await selectChat(null, false, keepSidebar);
  state.drafts.delete(id);
  for (const upload of state.draftFiles.get(id) || []) {
    if (upload.url) URL.revokeObjectURL(upload.url);
  }
  state.draftFiles.delete(id);
  renderList();
}
$("delete-cancel").onclick = () => $("delete-dialog").close();
for (const name of ["rename", "share", "delete"])
  $(name + "-dialog").addEventListener("close", () => {
    // A command in the message box opened the dialog: the browser has already
    // put focus back in the box. This event comes later than the close, so a
    // move of focus here takes it away while the person types.
    if (!menu.returnId) return;
    // The chat menu opened it: return focus to the button that opened the
    // menu, or to New chat when the row is gone.
    const trigger =
      (menu.returnButton?.hidden ? null : menu.returnButton) ||
      $("chat-list").querySelector(
        `[data-menu-for="${CSS.escape(menu.returnId)}"]`,
      );
    menu.returnId = null;
    (trigger || $("new-chat")).focus();
  });
$("delete-confirm").onclick = () => {
  if (chatBatch.plan) return deletePicked();
  if (state.busy || state.settingsBusy) {
    dialogError("delete", "The page is still sending or saving. Try again in a moment.");
    return;
  }
  const id = $("delete-dialog").dataset.chatId;
  return busyAction($("delete-confirm"), async () => {
    deletingHere.add(id);
    controls();
    try {
      await api(`tasks/${encodeURIComponent(id)}`, undefined, "DELETE");
      $("delete-dialog").close();
      await forgetChat(id);
    } finally {
      deletingHere.delete(id);
      controls();
    }
    await loadList();
  }, (error) => dialogError("delete", error));
};
$("new-chat").onclick = () => selectChat(null);
$("menu").onclick = () => sidebar(true);
$("close-sidebar").onclick = $("scrim").onclick = () => {
  if (chatBatch.busy) return;
  sidebar(false);
  $("menu").focus();
};
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !selectEscape()) sidebar(false);
});
matchMedia("(max-width:700px)").addEventListener("change", () =>
  sidebar(false),
);
$("refresh").onclick = async () => {
  polls.usage.run();
  try {
    await loadList();
    await refreshSelected();
    showError(null);
  } catch (error) {
    showError(error);
  }
};
$("load-more").onclick = () => busyAction($("load-more"), () => loadList(true), showError);
/** Put the text of a message that Stop took back before the draft of its chat, which may not be open any more. */
function returnMessage(id, text) {
  const open = state.id === id;
  const draft = (open ? $("message").value : state.drafts.get(id)) || "";
  const joined = draft.trim() ? `${text}\n\n${draft}` : text;
  // Track only text the page itself restored ahead of a pending submission.
  const pending = steerPending.get(id);
  if (pending?.text && pending.expected === draft) {
    pending.expected = joined;
    pending.restored = pending.restored ? `${text}\n\n${pending.restored}` : text;
  }
  if (!open) return state.drafts.set(id, joined);
  $("message").value = joined;
  resizeInput();
}
/** The chat was stopped: its note says so once the worker no longer holds the chat. The next list tells. */
function followStop(note) {
  note.recorded = true;
  stoppingIds.add(note.id);
  Object.defineProperty(note, "text", { get: () => (stoppingIds.has(note.id) ? STOPPING : STOPPED) });
}
// A chat that was still stopping when it was opened, as after a reload, has no press on this page: note it as one.
document.addEventListener("chat-view", () => {
  if (state.task?.status !== "stopping" || stopWords()) return;
  stopNote = { id: state.id, turn: lastTurn() };
  followStop(stopNote);
  controls();
});
/** Send one Stop. An answer that comes after the page gave the button back still counts. */
async function sendStop(note) {
  const data = await api(`tasks/${encodeURIComponent(note.id)}/cancel`, {});
  followStop(note);
  // The worker returns the text, and only the names of the files: the files of the message are gone.
  const removed = data.removed_files || [];
  if (data.returned_message) {
    returnMessage(note.id, data.returned_message);
    if (removed.length && state.id === note.id)
      showError("Your waiting message is back in the message box, without its files. Add the files again.");
  } else if (removed.length)
    // Nothing goes back to the box, so this line is all that tells of the message, also when another chat is open now.
    showError(`Your waiting message was removed. It had only files: ${removed.join(", ")}. Add them again to send them.`);
  // A read already on its way still shows the message as waiting.
  if (data.returned_message || removed.length) state.generation++;
  await fetchSelected();
  await loadList();
}
stopButton.onclick = async () => {
  if (state.busy) return;
  const note = (stopNote = { id: state.id, turn: lastTurn(), text: STOPPING });
  state.busy = true;
  controls();
  showError(null);
  let sending = true;
  let failure = null;
  sendStop(note).catch((error) => { failure = error; }).finally(() => { sending = false; });
  const end = Date.now() + STOP_LIMIT_MS;
  // After a failed request the reads of the steps still tell whether the chat stopped.
  while (Date.now() < end && (sending || (!note.recorded && taskActive())))
    await new Promise((done) => setTimeout(done, 100));
  if (!note.recorded) {
    if (taskActive()) note.text = STOP_FAILED;
    else followStop(note);
  }
  if (failure && note.text === STOP_FAILED) showError(failure);
  state.busy = false;
  controls();
};
const SIDEBAR_MIN = 200;
const SIDEBAR_MAX = 480;
const SIDEBAR_KEY = "codex-sidebar-width";
const bigScreen = matchMedia("(min-width: 1600px)"); // As in chat-accounts.css.
let chosenWidth = null; // The width that the user set by hand, or null for the default of the window.
/**
 * Show the sidebar at the chosen width, or at the default of this window,
 * kept between 200 and 480 pixels and leaving 360 for the chat when the
 * window allows. Returns the width.
 */
function drawWidth() {
  const width = Math.max(
    SIDEBAR_MIN,
    Math.min(SIDEBAR_MAX, chosenWidth || (bigScreen.matches ? 360 : 260), innerWidth - 360),
  );
  document.documentElement.style.setProperty("--sidebar-width", `${width}px`);
  $("divider").setAttribute("aria-valuenow", String(width));
  return width;
}
/** Take a width that the user set by hand and remember it for the next visit; null goes back to the default. */
function setWidth(value) {
  chosenWidth = value;
  const width = drawWidth();
  if (value !== null) chosenWidth = width;
  try {
    if (value === null) localStorage.removeItem(SIDEBAR_KEY);
    else localStorage.setItem(SIDEBAR_KEY, `${width}px`);
  } catch (_) {
    /* Storage may be disabled. */
  }
}
try {
  // Earlier versions saved their default on every visit, as "260" with no unit: nobody chose that one.
  const saved = localStorage.getItem(SIDEBAR_KEY);
  if (saved !== "260") chosenWidth = parseInt(saved, 10) || null;
} catch (_) {
  /* Storage may be disabled. */
}
drawWidth();
$("divider").addEventListener("pointerdown", (event) => {
  if (event.button !== 0) return;
  $("divider").setPointerCapture(event.pointerId);
  document.body.classList.add("resizing");
});
$("divider").addEventListener("pointermove", (event) => {
  if ($("divider").hasPointerCapture(event.pointerId)) setWidth(event.clientX);
});
$("divider").addEventListener("pointerup", (event) => {
  $("divider").releasePointerCapture(event.pointerId);
});
$("divider").addEventListener("lostpointercapture", () =>
  document.body.classList.remove("resizing"),
);
// A double-click gives back the default width of this window.
$("divider").addEventListener("dblclick", () => setWidth(null));
$("divider").addEventListener("keydown", (event) => {
  if (["ArrowLeft", "ArrowRight"].includes(event.key)) {
    event.preventDefault();
    setWidth(
      Number($("divider").getAttribute("aria-valuenow")) +
        (event.key === "ArrowLeft" ? -20 : 20),
    );
  }
});
window.addEventListener("resize", () => {
  if (innerWidth > 700) drawWidth();
});
// A press anywhere outside the message box and the list closes the list.
document.addEventListener("pointerdown", (event) => {
  if (
    !$("slash-popover").hidden &&
    !event.target.closest("#slash-popover, #message")
  ) {
    slash.dismissed = $("message").value;
    renderSlash();
  }
});
let restore = Promise.resolve();
/**
 * Read the list and the open chat; the first pass waits for the restored
 * chat. polls.refresh repeats it: every three seconds while any chat works
 * or the connection is lost, else every 12 seconds. A chat that starts here
 * brings the next pass forward (noteStarted).
 */
async function refresh() {
  if (state.busy) return;
  try {
    if (!state.catalog || connectionLost("options")) {
      const catalog = await watchRead("options", () => api("chat-options")).catch(showError);
      state.catalog ||= catalog || null; // Another read may have brought it first.
      controls();
    }
    await loadList();
    await restore;
    await refreshSelected();
  } catch (error) {
    showError(error);
  }
}
poll("refresh", refresh, () => (state.activeIds.size || connectionLost() ? 3000 : 12000));
sidebar(false);
window.addEventListener("storage", (event) => state.drafts.keepOwn(event));
// The new chat's draft from before a reload; selectChat() puts in that of a remembered chat.
$("message").value = state.drafts.get(null);
resizeInput();
controls();
restore = reopenLastChat();
polls.refresh.run();
polls.usage.run();
polls.login.run().catch(() => {});
polls.github.run().catch(() => {});
setInterval(tickElapsed, 1000);
