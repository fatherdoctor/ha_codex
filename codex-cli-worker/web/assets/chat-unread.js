"use strict";
// Which chats have an answer that was not seen on this device. The marks stay in the browser; the worker keeps only
// its own mark of a scheduled run. Loads right before chat-shell.js, which draws the dot in renderRow().

const ANSWERS_STORE = "codex-unread-answers";
const ANSWERS_MAX = 500;
// How far the end of the chat may be below the edge and still be in view: the empty space under the last line.
const END_SLACK_PX = 30;
// A chat that a user stopped has no new answer.
const ANSWERED = new Set(["completed", "failed", "waiting_for_input"]);
/**
 * since: the time of the newest chat at the first visit; an answer up to then never gets a mark. chats: by chat id, the
 * time of the newest answer this device knows and whether it is still unread. Also the memory of a browser that
 * refuses storage.
 */
let answers = { since: null, chats: new Map() };
let answersStored = true;
let lastSeen = ""; // The open chat and its state at the last look, so that a scroll does not read the storage again.

/** Take over what another tab of this device saved. */
function readAnswers() {
  if (!answersStored) return;
  try {
    const saved = JSON.parse(localStorage.getItem(ANSWERS_STORE));
    if (saved && (saved.since === null || Number.isFinite(saved.since)) && Array.isArray(saved.chats))
      answers = { since: saved.since, chats: new Map(saved.chats) };
  } catch (_) {
    /* Storage may be disabled, or hold something else: keep what is in memory. */
  }
}
/**
 * Save the marks, dropping seen answers first. The baseline moves up to the newest dropped answer, so that a dropped one
 * does not come back as new; a kept record does not depend on the baseline.
 */
function saveAnswers() {
  const kept = [...answers.chats].sort(([, a], [, b]) => Number(b.unread) - Number(a.unread) || b.at - a.at);
  const dropped = kept.splice(ANSWERS_MAX);
  for (const [id, { at }] of dropped) {
    answers.chats.delete(id);
    answers.since = Math.max(answers.since ?? 0, at);
  }
  try {
    localStorage.setItem(ANSWERS_STORE, JSON.stringify({ since: answers.since, chats: kept }));
  } catch (_) {
    answersStored = false;
  }
}
/** Whether the row of a chat shows the dot: for a scheduled run (the worker's mark) or any answer not seen here. */
function chatUnread(chat) {
  return Boolean(chat.unread || answers.chats.get(chat.task_id)?.unread);
}
/** Whether a user can see the end of the open chat: it is drawn and in view, the page is in front, nothing covers it. */
function chatEndInView() {
  // textHold: selected text holds back the drawing. main is inert while the side bar covers it on a phone.
  if (document.hidden || !state.task || state.loading || textHold.waiting) return false;
  if (document.querySelector('main[inert], dialog[open], [role="dialog"]:not([hidden])')) return false;
  const area = $("messages");
  // The sign-in page takes the area away; the terminal makes it invisible.
  if (!area.clientHeight || getComputedStyle(area).visibility !== "visible") return false;
  return area.scrollHeight - area.scrollTop - area.clientHeight <= END_SLACK_PX;
}
let messagesHeight = $("messages").clientHeight;
/** Keep the end of the chat in view when the message box below it grows. A user who scrolled up stays where they are. */
new ResizeObserver(() => {
  const area = $("messages");
  const before = messagesHeight;
  messagesHeight = area.clientHeight;
  const wasAtEnd = area.scrollHeight - area.scrollTop - before <= END_SLACK_PX;
  if (messagesHeight && messagesHeight < before && wasAtEnd) area.scrollTop = area.scrollHeight;
}).observe($("messages"));
/** The time of the newest answer in a full chat record, or 0. A running or stopped exchange can follow that answer. */
function answerTime(task) {
  if (ANSWERED.has(task.status)) return Date.parse(task.updated_at) || 0;
  const ended = (task.turns || []).filter((turn) => ANSWERED.has(turn.status));
  return Math.max(0, ...ended.map((turn) => Date.parse(turn.updated_at) || 0));
}
const searched = new Map(); // By chat id, the updated_at for which findAnswer() read the chat.
/**
 * Look in the whole chat for an answer that the list does not show: it ended between two reads of the list, and the
 * next message already works or was stopped. A failed read is tried again at the next read of the list.
 */
async function findAnswer(id, updatedAt) {
  if (searched.get(id) === updatedAt) return;
  searched.set(id, updatedAt);
  try {
    const at = answerTime((await api(`tasks/${encodeURIComponent(id)}`)).task);
    if (id === state.id && chatEndInView()) {
      searched.delete(id); // As in noteAnswers(): the drawing may be older than this read.
      return;
    }
    readAnswers();
    if (!(at > (answers.chats.get(id)?.at ?? answers.since))) return;
    answers.chats.set(id, { at, unread: true });
    saveAnswers();
    renderList();
  } catch (_) {
    searched.delete(id);
  }
}
/** Mark each chat of the list that has a newer answer than this device knows. loadList() calls this. */
function noteAnswers() {
  readAnswers();
  const times = state.chats.map((chat) => Date.parse(chat.updated_at)).filter(Number.isFinite);
  let changed = false;
  if (answers.since === null) {
    if (state.archived) return; // The archived chats do not tell what is new.
    answers.since = Math.max(0, ...times);
    changed = true;
  }
  for (const { task_id: id, status, updated_at } of state.chats) {
    // The open chat is drawn a moment after the list; seeChat() then counts its answer as seen.
    if (id === state.id && chatEndInView()) continue;
    const at = Date.parse(updated_at);
    const known = answers.chats.get(id);
    if (!(at > (known?.at ?? answers.since))) continue;
    if (!ANSWERED.has(status)) {
      if (!known?.unread) findAnswer(id, updated_at);
      continue;
    }
    answers.chats.set(id, { at, unread: true });
    changed = true;
  }
  if (changed) saveAnswers();
}
/**
 * Count the open chat as seen, when its end is in view, and take its dot away. A failed request for the worker's mark
 * leaves nothing to undo: the next list refresh shows that mark again.
 */
function seeChat() {
  if (!chatEndInView()) return;
  const { id, task } = state;
  const chat = chatById(id);
  const look = `${id} ${task.status} ${task.updated_at}`;
  if (look === lastSeen && !(chat && chatUnread(chat)) && !answers.chats.get(id)?.unread) return;
  lastSeen = look;
  if (chat?.unread) {
    chat.unread = false;
    api(`tasks/${encodeURIComponent(id)}/read`, {}).catch(() => {});
  }
  readAnswers();
  const at = answerTime(task);
  // An older drawing does not count for a newer answer.
  if (at && at >= (answers.chats.get(id)?.at ?? 0)) {
    answers.chats.set(id, { at, unread: false });
    saveAnswers();
  }
  renderList();
}
// controls() sends chat-view after each drawing. The others can bring the end of the chat into view: a scroll, a
// dialog, the side bar or the terminal that closes, the page that comes to the front. "close" and "scroll" do not
// bubble, so they are caught on their way down, and seeChat() waits until the page has handled the event: a drawing
// that waited for selected text puts the scroll position back only after its chat-view (drawHeld).
for (const type of ["chat-view", "scroll", "close", "click", "keyup", "visibilitychange"])
  document.addEventListener(type, () => setTimeout(seeChat), true);
window.addEventListener("resize", () => setTimeout(seeChat));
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
/**
 * Move the text of a chat that is gone into the new-chat box, ahead of a draft that was already there so neither is
 * lost. Only when text was actually moved is the new chat marked so its first Send warns; an empty carry leaves the
 * new chat unmarked, so a brand-new message is not held back. The files picked for the gone chat move too. Does
 * nothing while another chat is open: selectChat(null) opens no new chat while the page sends or saves.
 */
function carryIntoBox(id, text) {
  if (state.id !== null) return;
  if (text.trim()) {
    const existing = $("message").value;
    $("message").value = existing.trim() ? `${text}\n\n${existing}` : text;
    state.drafts.carried.add(null);
  }
  const files = state.draftFiles.get(id) || [];
  state.draftFiles.delete(id);
  if (files.length) {
    state.files = [...files, ...state.files];
    renderPending();
  }
  resizeInput();
  controls(); // Saves the text for the new chat before the gone chat's copy goes.
  state.drafts.discardDraft(id);
}
// The chats this window is deleting now. Their text goes with them, also when a refresh finds them gone first.
const deletingHere = new Set();
// The one sentence a press that met a deleted chat shows: the text stays in the box, and the next Send starts a chat.
const DELETED_CHAT_NOTICE =
  "The chat was deleted on another device; your message stays in the box, and Send starts a new chat.";
// True while the box holds text that a press carried out of a chat another device deleted; controls() reads it.
let deletedChatCarried = false;
/**
 * The worker says that the open chat is gone: open a new chat and move the text there. Nothing happens when another
 * chat is open by now, or while this window deletes chats itself, which takes the text away with the chat.
 */
function leaveGoneChat(id, { pressedSend = false, keepSidebar = false } = {}) {
  if (!id || state.id !== id || state.busy || state.settingsBusy || deletingHere.has(id) || chatBatch.busy) return;
  const text = $("message").value;
  // Opening New chat is synchronous. Move the box before any refresh can run.
  selectChat(null, false, keepSidebar);
  carryIntoBox(id, text);
  if (pressedSend && text.trim()) {
    state.drafts.warn(null);
    deletedChatCarried = true; // The notice then says that the chat was deleted, not that it changed.
    controls();
  }
}
/** Refresh the open chat. One that is gone, also one that the loaded list never held, hands its text to a new chat. */
async function refreshSelected() {
  const id = state.id;
  try {
    await fetchSelected();
  } catch (error) {
    if (error.status !== 404) throw error;
    leaveGoneChat(id);
  }
}
/** Say when the open chat's waiting message will start. The list shows its place in the queue. */
function queueNote() {
  if (state.task?.permission_required) return "Waits until you have answered the permission request.";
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
 * notice above the composer, and the picker. Every change of the typed text
 * ends here, so this also keeps the draft.
 */
function controls() {
  state.drafts.set(state.id, $("message").value);
  const task = state.task;
  const working = chatWorking();
  // A message that a question holds back does not stop the answer to that question.
  const held = heldByQuestion(task);
  const waiting = Boolean(task?.queued_message) && !held;
  const delivery = steerPending.get(state.id);
  // While this chat works, or no more chats can, a message sent here waits in the queue instead.
  const queueing = working || state.full;
  // An answer waits until the page reads the chat again: the card may be out of date.
  const lost = connectionLost();
  // The ChatGPT sign-in has ended: nothing can be sent until a new sign-in, and the text in the box stays for it.
  const ended = chatgptAccount.signedIn === false;
  drawConnection();
  // What stops any message to this chat, whether typed or picked from choices.
  const blocked =
    !state.catalog ||
    state.settingsBusy ||
    state.busy ||
    chatBatch.busy ||
    deletingHere.has(state.id) ||
    state.loading ||
    waiting ||
    // A running task can take a message before its session is saved.
    (state.id !== null && !taskActive() && !task?.can_continue);
  // A prepared file goes out without a text too. The browser itself refuses an empty box that is required.
  $("message").required = !state.files.length;
  $("send").disabled =
    blocked || ended || Boolean(delivery) || preparingCount(state.files) > 0 || (!$("message").value.trim() && !state.files.length);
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
  if (titleMenus.includes(menu.trigger)) dismissStalePinMenu();
  // A chat that is still waiting for its first message has nothing to pin or rename yet, as in the list.
  for (const button of titleMenus)
    button.hidden = !chatOf(state.id) || task?.status === "in_queue";
  $("message").readOnly = state.busy || Boolean(delivery?.text);
  $("attach").disabled =
    state.busy ||
    state.files.length + preparingCount(state.files) >= UPLOADS_PER_MESSAGE;
  let notice = "";
  const warned = state.drafts.warned.has(state.id);
  // The sentence of a deleted chat stands only as long as the warning of the text that was carried out of it.
  if (!warned) deletedChatCarried = false;
  if (warned && $("message").value.trim())
    // The chat changed while this text waited in the box; the first Send kept it and warned, the next sends it.
    notice = deletedChatCarried ? DELETED_CHAT_NOTICE : CHANGED_CHAT_NOTICE;
  else if (task?.permission_required)
    notice = `Review the permission request above to continue, or stop the task. ${nextChoiceNote()}`.trim();
  else if (held)
    notice = "Answer the question above first. Your waiting message is sent after that.";
  else if (delivery || task?.queued_message?.steer?.state === "reserved")
    notice = "Wait for the current delivery before queueing another message.";
  else if (task?.queued_message?.steer?.state === "unconfirmed")
    notice = "Resolve the unconfirmed delivery above before queueing another message.";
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
  if (queueing && $("send").disabled) {
    const noSession = Boolean(task && !taskActive() && !task.can_continue);
    const preparing = "Wait for the attachment to finish preparing.";
    const reason = noSession ? notice
      : blocked && !waiting ? "Wait for the current action to finish."
      : preparingCount(state.files) ? preparing
      : (waiting || delivery) ? notice : "Type a message or attach a file to queue it.";
    $("send").title = reason;
    $("send").setAttribute("aria-description", reason);
    // An empty box and a short busy moment stay on the button: a working chat keeps its notice line empty.
    if (reason === preparing) notice = `${notice} Queue: ${reason}`.trim();
  } else $("send").removeAttribute("aria-description");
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
/** A title menu can open before its row loads. Check the offered choice against either source. */
function dismissStalePinMenu() {
  if (!menu.id) return;
  const chat = chatOf(menu.id);
  if (!chat || Boolean(chat.pinned) === menu.pinChoice) closeChatMenu();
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
 * Say what a queued message waits for: the user, when its chat needs a permission or an answer, else its place in line.
 * Only a message sent while the chat worked is held by a question; any other message of that chat is the answer, which
 * goes first.
 */
function queueWords(chat, queued) {
  if (queued.steer?.state === "reserved") return "Delivering…";
  if (queued.steer?.state === "unconfirmed") return "Delivery unconfirmed";
  if (chat.permission_required) return "Permission needed";
  if (queued.sent_during_turn_id && chat.status === "waiting_for_input") {
    const answered = state.queue.some(
      (entry) => entry.task_id === queued.task_id && entry.queue_id !== queued.queue_id,
    );
    return answered ? "Sent after your answer" : labels.waiting_for_input;
  }
  return queued.position === 1 ? "Next in queue" : `In queue · ${queued.position} of ${state.queue.length}`;
}
/**
 * Build one sidebar row with its title, summary, status, and actions button.
 * A row for a message waiting in the queue shows that message and what it
 * waits for instead of the chat's last answer.
 */
function renderRow(chat, queued = null) {
  const title = chat.title || "Untitled chat";
  const row = textNode("div", "", "chat-row");
  row.classList.toggle("current", chat.task_id === state.id);
  row.classList.toggle("menu-open", chat.task_id === menu.id);
  row.classList.toggle("queued", Boolean(queued));
  const unread = chatUnread(chat);
  row.classList.toggle("unread", unread);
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
  if (unread) {
    // An answer came that was not seen (chat-unread.js); the worker marks a scheduled run itself.
    const dot = textNode("span", "", "unread-dot");
    dot.setAttribute("role", "img");
    dot.setAttribute("aria-label", chat.unread ? "New scheduled run" : "New answer");
    heading.append(dot);
  }
  main.append(heading);
  main.append(
    textNode(
      "span",
      queued
        ? markdownPlain(queued.message) || queued.message ||
            (queued.prompt_attachments || []).map((file) => file.name).join(", ")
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
        ? queueWords(chat, queued)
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
  // One line for each chat: the last answer is the tooltip instead of a second line. A queued row also shows its
  // message and what it waits for; its tooltip has the whole text of a line that is cut.
  main.title = [title, queued && queueWords(chat, queued), main.querySelector(".row-preview").textContent]
    .filter((part) => part !== null)
    .join(" - ");
  // On a phone the side bar stays open, so the owner can look at several chats; its scrim or the close button shuts it.
  main.onclick = () => selectChat(chat.task_id, false, true);
  row.append(main);
  if (selectingChats()) return pickRow(row, main, title);
  if (titleMenus.includes(menu.trigger)) dismissStalePinMenu();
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
 * is pinned. Leaves the rows alone when they are unchanged; otherwise keeps the
 * focus and an open chat actions menu on the rows that replace the old ones.
 * The queue stays away until the list that shows now has loaded.
 */
function renderList() {
  dismissStalePinMenu();
  syncPicks();
  const queue = chatBatch.listPending ? [] : state.queue;
  // The number of chats can change while the loaded rows stay the same.
  $("load-more").hidden = state.next === null;
  const signature = JSON.stringify([
    state.chats,
    state.chats.map(chatUnread),
    state.id,
    menu.id,
    queue,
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
  const waiting = new Set(queue.map((entry) => entry.task_id));
  const chats = state.chats.filter((chat) => !waiting.has(chat.task_id));
  const pinned = chats.filter((chat) => chat.pinned);
  if (queue.length) list.append(textNode("p", "In queue", "list-group"));
  for (const entry of queue)
    list.append(
      renderRow(
        chatById(entry.task_id) || {
          task_id: entry.task_id,
          title: entry.title,
          status: entry.status,
          permission_required: entry.permission_required,
        },
        entry,
      ),
    );
  const groups =
    pinned.length || queue.length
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
  $("list-empty").hidden = state.chats.length + queue.length > 0;
}
/**
 * The worker confirmed that one chat was archived or restored: take its row out of the list it left at once, without
 * waiting for a refresh. A list answer asked for before this moment may still hold the chat in its old place, so it is
 * not used. The user can have switched to the other list meanwhile; the chat belongs there, and its row stays.
 */
function dropMovedChat(id, archived) {
  chatBatch.mark += 1;
  if (Boolean(state.archived) === archived) return;
  state.chats = state.chats.filter((chat) => chat.task_id !== id);
  renderList();
}
const LIST_PAGE = 500; // The most chats that the worker gives in one answer.
/**
 * Read `count` chats of the open list from `offset` on, in as many requests as that takes. Returns the newest answer
 * with the chats of all of them, or null when a batch, a confirmed move or a list switch came in between. `moved` tells
 * that the list changed between two requests, so that a chat can be missing here although it still exists.
 */
async function readChats(count, offset) {
  const { mark } = chatBatch;
  const tasks = new Map();
  let data = null;
  let moved = false;
  let boundary = null;
  for (let done = 0; done < count; done += LIST_PAGE) {
    const overlap = done ? 1 : 0;
    const limit = Math.min(LIST_PAGE, count - done + overlap);
    const path = `tasks?summary=true&order=pinned_first&archived=${Boolean(state.archived)}&limit=${limit}&offset=${offset + done - overlap}`;
    const page = await watchRead("list", () => api(path));
    if (mark !== chatBatch.mark) return null;
    if (overlap && page.tasks[0]?.task_id !== boundary) moved = true;
    if (overlap && page.tasks[0]?.task_id === boundary) page.tasks.shift();
    // A chat that changed its place shifts the others, so one comes twice; a new or deleted one changes the total.
    if (data && (page.total !== data.total || page.tasks.some((chat) => tasks.has(chat.task_id)))) moved = true;
    for (const chat of page.tasks) tasks.set(chat.task_id, chat);
    data = page;
    boundary = page.tasks.at(-1)?.task_id;
    if (offset + done - overlap + limit >= page.total) break;
    if (overlap) done -= 1;
  }
  return { ...data, tasks: [...tasks.values()], moved };
}
/**
 * Fetch the chat list from the worker: a refresh of the chats already loaded,
 * or the next 20 when older is set. Updates state.chats and the chats that work,
 * redraws the list, and opens a new chat when the open one is gone. While a
 * batch runs only its own closing read is sent, and an answer from before a
 * batch, a confirmed move or a list switch is dropped; both return null, else
 * the answer.
 */
async function loadList(older = false, closing = false) {
  if (chatBatch.busy && !closing) return null;
  const { mark } = chatBatch;
  const count = older ? 20 : Math.max(20, state.chats.length);
  const data = await readChats(count, older ? state.chats.length : 0);
  if (!data) return null;
  chatBatch.listPending = false;
  // A refresh covers every loaded chat, so drop entries the server no longer
  // returns, such as a chat deleted here or on another device. When the list
  // moved during the read, or older chats were loaded meanwhile, a missing
  // chat may still exist: keep the rows, and the next refresh decides.
  const kept = older || data.moved || state.chats.length > count ? state.chats : [];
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
  // A chat that was only a waiting message is in the queue, not in the list, until it starts or is removed.
  const leftQueue = state.task?.status === "in_queue" && !state.queue.some((entry) => entry.task_id === state.id);
  if ((hadSelected || leftQueue) && !merged.has(state.id)) {
    // The open chat left the list. It may only be archived or past the loaded page, and then its draft stays with
    // it; only a deleted chat hands its text to the new-chat box. Without an answer the chat stays open, and the next
    // refresh of it finds out.
    const left = state.id;
    const status = await api(`tasks/${encodeURIComponent(left)}`).then(() => 200, (error) => error.status);
    if (mark !== chatBatch.mark) return null; // A batch began meanwhile; it settles its own chats.
    if (status === 404) leaveGoneChat(left);
    else if (status === 200 && hadSelected && state.id === left) await selectChat(null);
  }
  noteAnswers();
  seeChat();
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
