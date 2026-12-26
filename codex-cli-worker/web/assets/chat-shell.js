"use strict";
// The chat page frame and startup. Load this script last.

const welcome = $("messages").innerHTML;
/**
 * Open or close the sidebar, which slides over the chat on narrow screens.
 * There, whichever of the two is out of reach is made inert. Closing also
 * closes the chat actions menu; opening moves focus to New chat. While a
 * batch of requests runs, an open sidebar stays open.
 */
function sidebar(open) {
  if (chatBatch.busy) open ||= document.body.classList.contains("sidebar-open");
  if (!open) closeChatMenu();
  document.body.classList.toggle("sidebar-open", open);
  $("scrim").hidden = !open;
  $("menu").setAttribute("aria-expanded", String(open));
  $("sidebar").inert = matchMedia("(max-width:700px)").matches && !open;
  document.querySelector("main").inert =
    matchMedia("(max-width:700px)").matches && open;
  if (open) $("new-chat").focus();
}
/** Fit the height of the message box to its text, up to 180 pixels. */
function resizeInput() {
  $("message").style.height = "auto";
  $("message").style.height = Math.min(180, $("message").scrollHeight) + "px";
}
/** Say when the open chat's waiting message will start. The list shows its place in the queue. */
function queueNote() {
  return heldByQuestion(state.task)
    ? "Waits until you have answered the question."
    : "Starts when a chat finishes.";
}
const STOP_LIMIT_MS = 8000;
const [STOPPING, STOPPED, STOP_FAILED] = ["Stopping…", "Stopped.", "Could not stop. It still works."];
let stopNote = {}; // The last Stop: its chat, the exchange it was for, and what the page says of it.
const lastTurn = () => state.task?.turns?.at(-1)?.turn_id;
/** What the notice says of the last Stop; nothing in another chat, or once a new exchange began. */
function stopWords() {
  if (stopNote.id !== state.id || stopNote.turn !== lastTurn()) return "";
  return stopNote.text === STOP_FAILED && !taskActive() ? "" : stopNote.text;
}
/**
 * Update the controls around the open chat from state: whether Send, Stop,
 * New chat, and Attach can be used, whether sending means queueing, the
 * notice above the composer, and the picker.
 */
function controls() {
  const task = state.task;
  const working = chatWorking();
  // A message that a question holds back does not stop the answer to that question.
  const held = heldByQuestion(task);
  const waiting = Boolean(task?.queued_message) && !held;
  // While this chat works, or no more chats can, a message sent here waits in the queue instead.
  const queueing = working || state.full;
  // An answer waits until the page reads the chat again: the card may be out of date.
  const lost = connectionLost();
  drawConnection();
  // What stops any message to this chat, whether typed or picked from choices.
  const blocked =
    !state.catalog ||
    state.settingsBusy ||
    state.busy ||
    state.loading ||
    waiting ||
    // A running task can take a message before its session is saved.
    (state.id !== null && !taskActive() && !task?.can_continue);
  $("send").disabled =
    blocked || preparingCount(state.files) > 0 || !$("message").value.trim();
  for (const button of document.querySelectorAll("#messages .choice"))
    button.disabled = lost || blocked || working;
  for (const button of document.querySelectorAll("#messages .permission-action"))
    button.disabled = lost || state.busy || button.dataset.canAllow === "false";
  $("send").setAttribute(
    "aria-label",
    queueing ? "Add message to queue" : "Send message",
  );
  $("send").title = working
    ? "Add to the queue. It is sent when the current answer is done."
    : queueing
      ? "Add to the queue. It starts when a chat finishes."
      : "";
  $("send").classList.toggle("queueing", queueing);
  placeStop();
  $("new-chat").disabled = state.busy || state.settingsBusy || chatBatch.busy;
  // A chat that is still waiting for its first message has nothing to pin or rename yet, as in the list.
  for (const button of titleMenus)
    button.hidden = !chatOf(state.id) || task?.status === "in_queue";
  $("message").readOnly = state.busy;
  $("attach").disabled =
    state.busy ||
    state.files.length + preparingCount(state.files) >= UPLOADS_PER_MESSAGE;
  let notice = "";
  if (task?.permission_required)
    notice = `Review the permission request above to continue, or stop the task. ${nextChoiceNote()}`.trim();
  else if (held)
    notice = "Answer the question above first. Your waiting message is sent after that.";
  else if (waiting)
    notice =
      "This chat's message is waiting in the queue and has not been sent yet. You can edit or remove it above.";
  else if (working)
    // The in-chat "Working on your request" line says that the chat works; here only another choice shows.
    notice = nextChoiceNote();
  else if (task && !task.can_continue)
    notice =
      "This chat has no saved session to continue. Start a new chat and include the context you need.";
  else if (queueing && state.activeIds.size > 1)
    notice = "Other chats are working. You can send this message now; it will wait in the queue and start on its own when a chat finishes.";
  else if (queueing)
    notice = `Another chat is working. You can send this message now; it will wait in the queue and start on its own when the running chat ${
      state.queue.length
        ? `and the ${state.queue.length === 1 ? "message" : `${state.queue.length} messages`} already in the queue finish`
        : "finishes"
    }.`;
  const words = stopWords();
  if (words) notice = words === STOPPING ? words : `${words} ${notice}`.trim();
  $("notice").textContent = notice;
  $("notice").hidden = !notice;
  renderPicker();
  renderSelectBar();
  document.dispatchEvent(new Event("chat-view"));
  unlockMode();
}
/** Find a loaded sidebar chat by task id. */
function chatById(id) {
  return state.chats.find((chat) => chat.task_id === id);
}
/** The chat of a menu: from the sidebar, or the open chat itself when the loaded list does not hold it. */
function chatOf(id) {
  return chatById(id) || (id && id === state.id ? state.task : null);
}
/** The buttons with three dots that open the open chat's menu, in the title row and in a phone's title row. */
const titleMenus = [$("title-menu"), $("phone-title-menu")];
/** Sort pinned chats first, then most recently updated, then by id for stability. */
function chatOrder(a, b) {
  return (
    Number(Boolean(b.pinned)) - Number(Boolean(a.pinned)) ||
    (b.updated_at || b.created_at).localeCompare(
      a.updated_at || a.created_at,
    ) ||
    b.task_id.localeCompare(a.task_id)
  );
}
/**
 * Build one sidebar row with its title, summary, status, and actions button.
 * A row for a message waiting in the queue shows that message and its place
 * in line instead of the chat's last answer.
 */
function renderRow(chat, queued = null) {
  const title = chat.title || "Untitled chat";
  const row = textNode("div", "", "chat-row");
  row.classList.toggle("current", chat.task_id === state.id);
  row.classList.toggle("menu-open", chat.task_id === menu.id);
  row.classList.toggle("queued", Boolean(queued));
  row.classList.toggle("unread", Boolean(chat.unread) && !queued);
  const main = textNode("button", "", "row-main");
  main.type = "button";
  main.dataset.taskId = chat.task_id;
  main.setAttribute("aria-current", String(chat.task_id === state.id));
  const heading = textNode("span", "", "row-title");
  if (chat.status === "running" || chatWorks(chat.task_id)) heading.append(spinnerIcon());
  else if (queued) heading.append(queueIcon());
  else if (chat.pinned) heading.append(pinIcon());
  else heading.append(chatIcon());
  heading.append(textNode("span", title));
  if (chat.unread && !queued) {
    // A scheduled run answered here since the owner last opened the chat.
    const dot = textNode("span", "", "unread-dot");
    dot.setAttribute("role", "img");
    dot.setAttribute("aria-label", "New scheduled run");
    heading.append(dot);
  }
  main.append(heading);
  main.append(
    textNode(
      "span",
      queued
        ? markdownPlain(queued.message) || queued.message
        : chat.permission_required ? "Waiting for your permission" : markdownPlain(chat.summary || chat.question) ||
            labels[chat.status] ||
            chat.status,
      "row-preview",
    ),
  );
  const meta = textNode("span", "", "row-meta");
  meta.append(
    textNode(
      "span",
      queued
        ? queued.position === 1
          ? "Next in queue"
          : `In queue · ${queued.position} of ${state.queue.length}`
        : chat.permission_required ? "Permission needed" : labels[chat.status] || chat.status,
      queued || chat.status === "waiting_for_input" || chat.permission_required ? "waiting" : "",
    ),
  );
  meta.append(
    textNode(
      "span",
      dateLabel(queued ? queued.created_at : chat.updated_at || chat.created_at),
    ),
  );
  main.append(meta);
  // One line for each chat: the last answer is the tooltip instead of a second line.
  main.title = `${title} - ${main.querySelector(".row-preview").textContent}`;
  // On a phone the side bar stays open, so the owner can look at several chats; its scrim or the close button shuts it.
  main.onclick = () => selectChat(chat.task_id, false, true);
  row.append(main);
  if (selectingChats()) return pickRow(row, main, title);
  // A chat that is still waiting for its first message has nothing to pin or rename yet.
  if (!chatById(chat.task_id)) return row;
  const actions = textNode("button", "⋯", "row-menu");
  actions.type = "button";
  actions.dataset.menuFor = chat.task_id;
  actions.setAttribute("aria-label", `Chat actions for ${title}`);
  actions.setAttribute("aria-haspopup", "menu");
  actions.setAttribute("aria-expanded", String(chat.task_id === menu.id));
  actions.onclick = () =>
    chat.task_id === menu.id
      ? closeChatMenu(true)
      : openChatMenu(chat.task_id, actions);
  row.append(actions);
  return row;
}
/**
 * Redraw the sidebar chat list, under Pinned and Recent headings when any chat
 * is pinned. Does nothing when the list is unchanged; otherwise keeps the
 * focus and an open chat actions menu on the rows that replace the old ones.
 */
function renderList() {
  syncPicks();
  const signature = JSON.stringify([
    state.chats,
    state.id,
    menu.id,
    state.queue,
    [...state.activeIds],
    pickSignature(),
  ]);
  if (signature === state.listSignature) return;
  state.listSignature = signature;
  const list = $("chat-list");
  const focused = document.activeElement;
  const focusId = focused?.dataset.taskId || focused?.dataset.menuFor;
  const focusMenu = Boolean(focused?.dataset.menuFor);
  list.replaceChildren();
  // Chats with a waiting message are listed once, in the order they will start.
  const waiting = new Set(state.queue.map((entry) => entry.task_id));
  const chats = state.chats.filter((chat) => !waiting.has(chat.task_id));
  const pinned = chats.filter((chat) => chat.pinned);
  if (state.queue.length) list.append(textNode("p", "In queue", "list-group"));
  for (const entry of state.queue)
    list.append(
      renderRow(
        chatById(entry.task_id) || {
          task_id: entry.task_id,
          title: entry.title,
        },
        entry,
      ),
    );
  const groups =
    pinned.length || state.queue.length
      ? [
          ["Pinned", pinned],
          ["Recent", chats.filter((chat) => !chat.pinned)],
        ]
      : [["", chats]];
  for (const [label, rows] of groups) {
    if (label && rows.length) list.append(textNode("p", label, "list-group"));
    for (const chat of rows) list.append(renderRow(chat));
  }
  if (focusId)
    list
      .querySelector(
        focusMenu
          ? `[data-menu-for="${CSS.escape(focusId)}"]`
          : `[data-task-id="${CSS.escape(focusId)}"]`,
      )
      ?.focus();
  if (menu.id && !titleMenus.includes(menu.trigger)) {
    // Keep an open menu attached to the row that replaced its trigger.
    const trigger = list.querySelector(
      `[data-menu-for="${CSS.escape(menu.id)}"]`,
    );
    if (trigger) {
      menu.trigger = trigger;
      if (!$("chat-menu").classList.contains("sheet")) positionChatMenu();
    } else closeChatMenu();
  }
  $("list-empty").hidden = state.chats.length + state.queue.length > 0;
  $("load-more").hidden = state.next === null;
}
/**
 * Fetch the chat list from the worker: a refresh of the chats already loaded,
 * or the next 20 when older is set. Updates state.chats and the chats that work,
 * redraws the list, and opens a new chat when the open one is gone. While a
 * batch runs only its own closing read is sent, and an answer from before a
 * batch or a list switch is dropped; both return null, else the answer.
 */
async function loadList(older = false, closing = false) {
  if (chatBatch.busy && !closing) return null;
  const { mark } = chatBatch;
  const count = older ? 20 : Math.max(20, Math.min(500, state.chats.length));
  const offset = older ? state.chats.length : 0;
  const path = `tasks?summary=true&order=pinned_first&archived=${Boolean(state.archived)}&limit=${count}&offset=${offset}`;
  const data = await watchRead("list", () => api(path));
  if (mark !== chatBatch.mark) return null;
  chatBatch.listPending = false;
  // A full refresh covers every loaded chat, so drop entries the server no
  // longer returns, such as a chat deleted here or in another tab.
  const kept = older || state.chats.length > 500 ? state.chats : [];
  const hadSelected = state.chats.some((chat) => chat.task_id === state.id);
  const merged = new Map(kept.map((chat) => [chat.task_id, chat]));
  for (const chat of data.tasks) merged.set(chat.task_id, chat);
  state.chats = [...merged.values()].sort(chatOrder);
  state.next = state.chats.length < data.total ? state.chats.length : null;
  const worked = chatWorks(state.id);
  noteWorking(data);
  state.queue = Array.isArray(data.queue) ? data.queue : [];
  // The archived view lists other chats, so it leaves the approvals of the main list as they were.
  if (!state.archived)
    noteAttention("approvals", state.chats.filter((chat) => chat.permission_required).map((chat) => chat.task_id));
  if (hadSelected && !merged.has(state.id)) await selectChat(null);
  markRead(state.id);
  renderList();
  if (worked !== chatWorks(state.id) && state.task) renderTask();
  controls();
  return data;
}
/** Take over which chats work from an answer of the list. An older worker names one chat and never says full. */
function noteWorking(data) {
  const one = data.active_task_id ? [data.active_task_id] : [];
  state.activeIds = new Set(Array.isArray(data.active_task_ids) ? data.active_task_ids : one);
  state.full = typeof data.full === "boolean" ? data.full : state.activeIds.size > 0;
  state.active = data.active_task_id; // The oldest one; chat-settings.js reads it.
}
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
 * left. When restoring a remembered chat, a 404 means it was deleted from
 * another tab or device: forget it and start fresh without an error.
 */
async function selectChat(id, restoring = false, keepSidebar = false) {
  if (state.busy || state.settingsBusy) return;
  closePicker();
  state.drafts.set(state.id, $("message").value);
  state.draftFiles.set(state.id, state.files);
  state.id = id;
  rememberChat(id);
  state.files = state.draftFiles.get(id) || [];
  renderPending();
  state.task = null;
  state.edit = null;
  state.generation++;
  state.signature = "";
  resetActivity(id);
  state.loading = Boolean(id);
  $("message").value = state.drafts.get(id) || "";
  resizeInput();
  showError(null);
  if (!keepSidebar) sidebar(false);
  markRead(id);
  renderList();
  controls();
  if (!id) {
    $("chat-title").textContent = "New chat";
    $("chat-status").textContent = "Your Home Assistant, with a little help.";
    $("messages").innerHTML = welcome; // Static, application-owned welcome content only.
    document.dispatchEvent(new Event("chat-view"));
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
    if (restoring && error.status === 404) {
      rememberChat(null);
      await selectChat(null);
    } else showError(error);
  }
}
const menu = {
  id: null,
  trigger: null,
  point: null,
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
  panel.querySelector('[data-action="pin"]').textContent = chat?.pinned
    ? "Unpin chat"
    : "Pin chat";
  const remove = panel.querySelector('[data-action="delete"]');
  const working =
    ["queued", "running"].includes(chat?.status) || chatWorks(id);
  remove.disabled = working;
  remove.title = working ? "Stop this task before deleting it." : "";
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
      (["delete", "archive"].includes(action) && (working || Boolean(state.task?.queued_message))));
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
  menu.returnId = id;
  menu.returnButton = titleMenus.find((item) => item === menu.trigger) || null;
  closeChatMenu(action === "close" || action === "pin");
  if (action === "pin") await togglePin(id);
  else if (action === "rename") openRename(id);
  else if (action === "delete") openDelete(id);
  else if (action === "share") openShare(id);
  else if (action === "select") startSelecting(id);
  else document.dispatchEvent(new CustomEvent("thread-action", {detail: {action, id}}));
});
/**
 * Clear the unread mark a scheduled run left on the open chat, while the page is in view.
 * A failed request leaves nothing to undo: the next list refresh shows the mark again.
 */
function markRead(id) {
  const chat = id && chatById(id);
  if (!chat?.unread || document.hidden) return;
  chat.unread = false;
  api(`tasks/${encodeURIComponent(id)}/read`, {}).catch(() => {});
}
/** Pin or unpin a chat through the worker API and re-sort the list. */
async function togglePin(id) {
  const chat = chatOf(id);
  if (!chat) return;
  // The sidebar's error line is out of sight while a phone shows the chat.
  const showFailure = $("sidebar").inert ? showError : sidebarError;
  showFailure(null);
  try {
    const data = await api(`tasks/${encodeURIComponent(id)}/pin`, {
      pinned: !chat.pinned,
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
  const id = $("delete-dialog").dataset.chatId;
  return busyAction($("delete-confirm"), async () => {
    await api(`tasks/${encodeURIComponent(id)}`, undefined, "DELETE");
    $("delete-dialog").close();
    await forgetChat(id);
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
    await fetchSelected();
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
  if (!open) return state.drafts.set(id, joined);
  $("message").value = joined;
  resizeInput();
}
/** Send one Stop. An answer that comes after the page gave the button back still counts. */
async function sendStop(note) {
  // The worker returns only the text; the files of the message are gone.
  const hadFiles = [state.task?.queued_message, ...state.queue.filter((entry) => entry.task_id === note.id)]
    .some((entry) => entry?.prompt_attachments?.length);
  const data = await api(`tasks/${encodeURIComponent(note.id)}/cancel`, {});
  note.text = STOPPED;
  if (data.returned_message) {
    returnMessage(note.id, data.returned_message);
    if (hadFiles && state.id === note.id)
      showError("Your waiting message is back in the message box, without its files. Add the files again.");
    state.generation++; // A read already on its way still shows the message as waiting.
  }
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
  while (Date.now() < end && (sending || (note.text === STOPPING && taskActive())))
    await new Promise((done) => setTimeout(done, 100));
  if (note.text === STOPPING) note.text = taskActive() ? STOP_FAILED : STOPPED;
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
 * or the connection is lost, else every 12 seconds.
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
    await fetchSelected();
  } catch (error) {
    showError(error);
  }
}
/** Show or hide the blocked-address banner from the worker's /status core_access payload. */
function renderCoreAccess(access) {
  const banner = $("core-access-banner");
  const blocked = Boolean(access && access.state && access.state !== "clear" && access.message);
  const message = blocked ? String(access.message) : "";
  const steps = blocked && access.steps ? String(access.steps) : "";
  // Read every minute: leave unchanged text alone so a screen reader does not repeat the alert.
  const signature = blocked ? `${access.state}\n${message}\n${steps}` : "";
  if (banner.dataset.shown !== signature) {
    banner.dataset.shown = signature;
    $("core-access-message").textContent = message;
    $("core-access-steps").textContent = steps;
  }
  banner.hidden = !blocked;
}
document.addEventListener("worker-status", (event) => renderCoreAccess(event.detail?.core_access));
poll("refresh", refresh, () => (state.activeIds.size || connectionLost() ? 3000 : 12000));
sidebar(false);
controls();
restore = reopenLastChat();
polls.refresh.run();
polls.usage.run();
polls.login.run().catch(() => {});
polls.github.run().catch(() => {});
setInterval(tickElapsed, 1000);
