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
