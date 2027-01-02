"use strict";
// Follow the open chat's work: the live steps, the saved work log, the Stop button and the reads of the chat. Its last
// two parts are the cards renderTask adds to a turn that has an answer: a question of Codex with choices inside the
// answer, and the work log of an earlier answer above it.
// Loads right after chat-thread.js, whose functions use the names below only once every script has loaded.

// Steps Codex reports while it works on the latest message: reasoning
// headlines, progress notes, commands, file edits, searches, and tool calls.
const stepIcons = {
  reasoning: "✦",
  message: "❝",
  command: "›",
  file_change: "✎",
  web_search: "⌕",
  tool_call: "⚙",
  plan: "☰",
  error: "!",
  outcome: "■",
  notice: "…",
  // What the worker itself is doing, before and after Codex runs.
  phase: "◦",
  other: "•",
};
/** Return whether the open chat's task is queued or running. */
function taskActive() {
  return Boolean(
    state.task && ["queued", "running"].includes(state.task.status),
  );
}
// The chats that work now, and whether one more would have to wait, as the worker last said (loadList).
state.activeIds = new Set();
state.full = false;
/** Whether the worker says that this chat works. */
function chatWorks(id) {
  return state.activeIds.has(id);
}
/**
 * Count a chat that has just started as working until the next read of the list. That read comes after a second, in
 * place of the one an idle page had planned, so a question Codex asks at once shows at once.
 */
function noteStarted(id) {
  state.activeIds.add(id);
  state.active ||= id;
  polls.refresh.after(1000);
}
/** Whether the open chat works, also in the moment between its end and the worker being free again. */
function chatWorking() {
  return taskActive() || chatWorks(state.id);
}
/**
 * Whether the chat's waiting message is held by a question Codex asked after it was sent. The worker keeps it until
 * the question is answered, so the answer goes ahead of it; once an answer waits too, nothing more can be sent.
 */
function heldByQuestion(task) {
  const queued = task?.queued_message;
  return Boolean(queued?.sent_during_turn_id) && task.status === "waiting_for_input" &&
    !state.queue.some(entry => entry.task_id === task.task_id && entry.queue_id !== queued.queue_id);
}
// The one Stop button. It moves into the line of the running answer, so it is held here and not looked up by its id.
const stopButton = $("cancel");
/**
 * Put Stop at the end of the running answer's line: the step list's heading, or the waiting line before the first
 * step. It moves only when that line changes, so a redraw of the steps does not take a press or the focus away.
 * While the steps run, chat-accounts.css keeps that heading at the top of the chat, so Stop stays in view through
 * a long answer.
 */
function placeStop() {
  const active = taskActive();
  const line = active ? [$("activity"), $("pending")].find(node => node && !node.hidden) : null;
  const target = line || $("stop-home");
  if (stopButton.parentElement !== target) {
    const focused = document.activeElement === stopButton;
    // In the step list it comes right after the heading, before the steps.
    if (target.id === "activity" && target.firstElementChild) target.firstElementChild.after(stopButton);
    else target.append(stopButton);
    if (focused && active) stopButton.focus({preventScroll: true});
  }
  stopButton.hidden = !active;
  stopButton.disabled = state.busy;
}
// A redraw replaces the text of the chat and so ends a selection in it. While text is selected, the redraws that the
// page starts by itself wait, for at most this long after the last change of the selection.
const SELECTION_HOLD_MS = 30000;
// over: this selection holds nothing any more. waiting: a redraw was skipped. pressed: a finger or mouse button is down.
const textHold = { over: false, waiting: false, pressed: false, timer: 0 };
/** Whether a selection that is not empty touches the messages or a particular part of them. */
function textSelected(node = $("messages")) {
  const selection = window.getSelection();
  return Boolean(selection?.rangeCount) && !selection.isCollapsed &&
    selection.getRangeAt(0).intersectsNode(node);
}
/**
 * Whether a redraw must wait for the selected text; a skipped one is noted, so drawHeld() does it later. A chat with
 * no drawing yet (an empty signature) never waits, nor does a permission request that the page has not shown yet.
 */
function holdDrawing() {
  if (textHold.over || !state.signature || !textSelected()) return false;
  const requests = state.task?.status === "running" ? currentPageTurn()?.approvals || [] : [];
  if (requests.some(item => item.status === "pending" && !state.approvalsShown.has(item.approval_id))) return false;
  textHold.waiting = true;
  return true;
}
/** Draw once what waited for the selected text: the whole chat when it changed, else only its steps. */
function drawHeld() {
  if (!textHold.waiting) {
    tickElapsed();
    return;
  }
  textHold.waiting = false;
  const area = $("messages");
  const scrollTop = area.scrollTop;
  const before = state.signature;
  renderTask();
  if (state.signature === before) renderActivity();
  redrawHelpers(); // The holds waited for this: the groups take the latest snapshot now.
  area.scrollTop = scrollTop;
}
/** Stop waiting for this selection, although it is still there; its next change starts a new wait. */
function endHold() {
  clearTimeout(textHold.timer);
  textHold.over = true;
  drawHeld();
}
document.addEventListener("selectionchange", () => {
  clearTimeout(textHold.timer);
  textHold.over = false;
  if (textSelected()) textHold.timer = setTimeout(endHold, SELECTION_HOLD_MS);
  // The press that ends a selection can be on a button of the chat: draw after its click, or the click is lost.
  else if (!textHold.pressed) drawHeld();
});
document.addEventListener("pointerdown", event => { textHold.pressed = event.button === 0; }, true);
for (const type of ["pointerup", "pointercancel"])
  document.addEventListener(type, () => {
    textHold.pressed = false;
    setTimeout(() => { if (!textSelected()) drawHeld(); });
  }, true);
// The browser copies after this event, so the redraw comes a moment later.
document.addEventListener("copy", () => { if (textSelected()) setTimeout(endHold); });
// An answer to a request, Stop, and the Stop of one helper show their result at once, also where such a tap leaves the text selected.
document.addEventListener("click", event => {
  if (event.target.closest?.(".permission-action, #cancel, .helper-stop")) textHold.over = true;
}, true);
/** Replace what the step list block shows, and leave Stop where it is. */
function fillActivity(block, first, ...rest) {
  for (const child of [...block.children]) if (child !== stopButton) child.remove();
  if (first) block.prepend(first);
  block.append(...rest);
}
/** Forget the steps and the /status table of the previous chat, and stop polling for the steps. */
function resetActivity(id) {
  polls.activity.stop();
  forgetChatReads();
  closeStatus();
  forgetHelpers(id); // The helper rows of the chat that opens start from its own task read.
  state.activity = id
    ? {
        id,
        turnId: null,
        seq: 0,
        steps: new Map(),
        partial: "", // The words of the answer that Codex writes, or that a stopped exchange kept.
        running: false,
        startedAt: null,
        loaded: false,
        loading: false,
        expanded: null,
        open: new Set(),
      }
    : null;
}
/** Build the empty, hidden container that renderActivity fills with steps. */
function activityBlock() {
  const block = textNode("div", "", "activity");
  block.id = "activity";
  block.hidden = true;
  return block;
}
/** Build the container for the text messages of the running exchange, shown outside the closed step list. */
function activityText() {
  const box = textNode("div", "", "activity-text");
  box.id = "activity-text";
  return box;
}
/** Whether an exchange ended before its full answer came; the words Codex had written stay above its stop line. */
function endedEarly(turn) {
  return ["stopping", "cancelled", "failed"].includes(turn.status);
}
/** The words of this exchange's answer so far; words of another chat or exchange are never returned. */
function wordsFor(turn) {
  const activity = state.activity;
  if (!turn || !activity || activity.id !== state.id || activity.turnId !== turn.turn_id) return "";
  return activity.partial || "";
}
/**
 * Build the empty, hidden box for the words of an answer that is not complete, or return null when the exchange needs
 * none. drawWords fills the box of the latest exchange; an earlier one reads its saved words from the worker.
 */
function wordsBox(turn, latest, answered) {
  const early = endedEarly(turn);
  const writing = latest && !answered && ["queued", "running"].includes(turn.status);
  if (turn.shared_source || !(early || writing)) return null;
  const box = textNode("div", "", "answer-words");
  box.setAttribute("role", "group");
  box.setAttribute("aria-label", early ? "Codex reply, not complete" : "Codex reply");
  box.hidden = true;
  box.append(textNode("div", "", "message"));
  if (latest) box.id = "answer-words";
  else if (SAVED_TURN_ID.test(turn.turn_id || "")) {
    const entry = earlierSteps(state.id, turn.turn_id);
    const fill = () => fillWords(box, entry.partial);
    if (entry.steps) fill();
    else loadEarlierSteps(state.id, turn, entry, fill);
  }
  return box;
}
/**
 * Put the end of the chat in view and keep the height that it was drawn for. The chat area can grow and then shrink
 * before the observer in chat-unread.js runs, and that one compares only with the height it knows.
 */
function showChatEnd() {
  const area = $("messages");
  area.scrollTop = area.scrollHeight;
  messagesHeight = area.clientHeight;
}
/**
 * Show these words in the box. The blocks that did not change stay as they are, so only the end of a growing answer is
 * drawn again. The chat follows the words when its end was in view; else its scroll position stays.
 */
function fillWords(box, words = "") {
  if ((box.words || "") === words) return;
  box.words = words;
  const area = $("messages");
  const follow = box.isConnected && area.scrollHeight - area.scrollTop - area.clientHeight < 100;
  const node = box.firstElementChild;
  const fresh = renderMarkdown(words, "");
  const [old, next] = [[...node.childNodes], [...fresh.childNodes]];
  let same = 0;
  while (same < old.length && same < next.length && old[same].isEqualNode(next[same])) same++;
  for (const child of old.slice(same)) child.remove();
  node.append(...next.slice(same));
  node.classList.toggle("markdown", fresh.classList.contains("markdown"));
  box.hidden = !words;
  if (follow) showChatEnd();
}
/** Leave out an open bold or code mark in the last block while the answer grows. */
function withoutOpenMark(words) {
  const block = markdownTokens(words)?.at(-1);
  if (!block || block.type === "code" || !words.endsWith(block.raw)) return words;
  // Let the renderer recognize code spans and escapes before looking for unfinished marks.
  let visible = block.raw;
  let offset = 0;
  markdownParser.walkTokens([block], token => {
    if (!["codespan", "escape", "code"].includes(token.type)) return;
    const start = visible.indexOf(token.raw, offset);
    if (start < 0) return;
    offset = start + token.raw.length;
    visible = visible.slice(0, start) + " ".repeat(token.raw.length) + visible.slice(offset);
  });
  let tail = block.raw;
  for (const pattern of [/\*\*/g, /__/g, /(?<!`)`(?!`)/g]) {
    const marks = [...visible.matchAll(pattern)];
    if (marks.length % 2 === 0) continue;
    const {index, 0: mark} = marks.at(-1);
    tail = tail.slice(0, index) + tail.slice(index + mark.length);
    visible = visible.slice(0, index) + visible.slice(index + mark.length);
  }
  if (visible.endsWith("*") && (visible.match(/\*/g) || []).length % 2 === 1) tail = tail.slice(0, -1);
  return words.slice(0, words.length - block.raw.length) + tail;
}
/** Draw the words of the latest exchange, when it has a box for them. */
function drawWords() {
  const box = $("answer-words"), turn = currentPageTurn(), words = wordsFor(turn);
  if (box) fillWords(box, turn && endedEarly(turn) ? words : withoutOpenMark(words));
}
/**
 * Return the words to keep after one reply. The worker withdraws them in two cases: the full answer is ready, and then
 * they stay until the page has it; or their message became a step, which shows them from then on.
 */
function keptWords(activity, data) {
  if (data.partial) return data.partial;
  const nowStep = data.steps.some(step => step.kind === "message" && step.phase !== "commentary");
  return taskActive() && !nowStep ? activity.partial || "" : "";
}
/** Load steps once for an idle chat, and keep loading them while Codex works or after a read of them was lost. */
function ensureActivity() {
  const activity = state.activity;
  if (!activity || activity.id !== state.id || polls.activity.waiting || activity.loading)
    return;
  // A chat that is still waiting in the queue has no steps to load yet.
  if (state.task?.status === "in_queue") return;
  // A helper that still runs or stops keeps the reads going, beside the parent's own flag.
  if (!activity.loaded || activity.running || taskActive() || helperActive() || connectionLost("steps")) polls.activity.run();
}
/** Whether the open chat has a step list that no request is loading now. */
function activityIdle() {
  const activity = state.activity;
  return Boolean(activity && state.id && activity.id === state.id && !activity.loading);
}
/**
 * Fetch the steps added since the last poll. Returns the step list it read
 * and whether to read again from the start; null when there was nothing to
 * read.
 */
async function pollActivity() {
  if (!activityIdle()) return null;
  const activity = state.activity;
  const generation = state.generation;
  const helperRead = nextHelperRead();
  let restart = false;
  activity.loading = true;
  try {
    const path = `tasks/${encodeURIComponent(state.id)}/activity?after=${activity.seq}`;
    const data = await watchRead("steps", () => api(path));
    if (generation === state.generation && state.activity === activity) {
      // The helpers ride along with the steps read: the full snapshot, even when the read brings no new step.
      if (data.helpers) applyHelperSnapshot(activity.id, data.helpers, helperRead);
      restart = mergeActivity(activity, data);
    }
  } catch (error) {
    // The connection line shows a lost read; the steps just pause.
  } finally {
    activity.loading = false;
  }
  return { activity, restart };
}
/**
 * Merge one reply into the step list by position, take over the words of the
 * answer so far, and draw what changed, unless
 * selected text holds the drawing (holdDrawing). Returns true
 * when the reply belongs to a new exchange: the list is then emptied and
 * must be read again from the start.
 */
function mergeActivity(activity, data) {
  if (activity.turnId !== null && data.turn_id !== activity.turnId) {
    // A new exchange started, so its steps count from the beginning again.
    activity.steps.clear();
    activity.open.clear();
    activity.expanded = null;
    activity.seq = 0;
    activity.partial = "";
    activity.turnId = data.turn_id;
    activity.startedAt = null;
    return true;
  }
  const wasRunning = activity.running;
  activity.turnId = data.turn_id;
  for (const step of data.steps) activity.steps.set(step.index, step);
  const words = keptWords(activity, data);
  const newWords = words !== (activity.partial || "");
  activity.partial = words;
  activity.seq = data.seq;
  activity.running = data.running;
  activity.loaded = true;
  if (data.running && typeof data.elapsed_ms === "number") {
    const startedAt = Date.now() - data.elapsed_ms;
    // Keep the first reading unless it is clearly off, so the seconds tick evenly.
    if (
      activity.startedAt === null ||
      Math.abs(startedAt - activity.startedAt) > 1500
    )
      activity.startedAt = startedAt;
  } else activity.startedAt = null;
  const newSteps = data.steps.length || wasRunning !== data.running;
  // New words alone leave the step list as it is, so a press or the focus on it is not lost.
  if ((newSteps || newWords) && !holdDrawing()) (newSteps ? renderActivity : drawWords)();
  tickElapsed();
  if (!data.running && taskActive()) fetchSelected().catch(showError);
  return false;
}
/**
 * When to read the steps next: a second after a read while Codex works, at
 * once after a new exchange started, and a second later while the page is
 * hidden (polled is then undefined). null when the chat changed or is idle.
 */
function activityDelay(polled) {
  if (polled === undefined) return activityIdle() ? 1000 : null;
  if (!polled || state.activity !== polled.activity) return null;
  if (polled.restart) return 0;
  // The reads go on while a helper runs or stops, whatever the parent's flag says; they end when the parent and
  // every child have settled.
  return polled.activity.running || taskActive() || helperActive() ? 1000 : null;
}
poll("activity", pollActivity, activityDelay);
/**
 * Draw the latest exchange's step list. While Codex works, the heading counts
 * the steps and shows the running time, and the list starts closed. A tap on
 * the heading opens it and holds until the turn ends. When the exchange is
 * over, the heading becomes the closed "Worked for" line above the answer, and
 * the list holds the steps with Codex's text messages between them. The words
 * of an answer that is not complete are drawn with it.
 */
function renderActivity() {
  drawWords();
  const block = $("activity");
  const activity = state.activity;
  if (!block || !activity || activity.id !== state.id) return;
  const all = [...activity.steps.values()].sort((a, b) => a.index - b.index);
  const running = activity.running || taskActive();
  const turn = currentPageTurn();
  // While Codex works, its text messages show outside the closed list, so the owner can follow along. Once the
  // exchange is over they move into the list, and the answer starts right under the "Worked for" line.
  const entries = running
    ? all.filter(step => step.kind !== "message")
    : workLogEntries(all, activity.turnId === turn?.turn_id ? turn : null);
  const texts = running ? all.filter(step => step.kind === "message" && step.text) : [];
  const steps = entries.filter(step => step.kind !== "message");
  const textBox = $("activity-text");
  if (textBox)
    textBox.replaceChildren(...texts.map(step => renderMarkdown(step.text, "message interim")));
  const worked = running ? "" : workedLabel(turn);
  block.hidden = !entries.length && !worked;
  block.classList.toggle("running", running);
  block.classList.toggle("worked", !running);
  // The step list takes the place of the waiting line once Codex reports steps.
  const pending = $("pending");
  if (pending) pending.hidden = !block.hidden;
  if (block.hidden) {
    fillActivity(block);
    placeStop();
    return;
  }
  if (!entries.length) {
    // Nothing to open: the total time alone.
    fillActivity(block, textNode("p", worked, "worked-line"));
    placeStop();
    return;
  }
  // While Codex works the steps start closed under the waiting line; a tap holds only until the turn ends.
  if (!running && activity.tappedWhileRunning) {
    activity.expanded = null;
    activity.tappedWhileRunning = false;
  }
  const expanded = activity.expanded ?? false;
  // A running list scrolls on its own (chat-accounts.css) and is built anew here: keep the place of a reader who
  // scrolled up in it, else show its newest step.
  const old = block.querySelector(".activity-steps");
  const kept = old && old.scrollHeight - old.scrollTop - old.clientHeight >= 40 ? old.scrollTop : null;
  const area = $("messages");
  const nearBottom =
    area.scrollHeight - area.scrollTop - area.clientHeight < 100;
  const count = steps.length === 1 ? "1 step" : `${steps.length} steps`;
  const toggle = textNode("button", "", "activity-toggle");
  toggle.type = "button";
  toggle.setAttribute("aria-expanded", String(expanded));
  toggle.setAttribute("aria-controls", "activity-steps");
  const label = textNode(
    "span",
    running
      ? `${state.task?.permission_required ? "Waiting for your permission…" : "Working on your request…"} · ${count}`
      : worked || idleLabel(steps.length, count),
  );
  if (running) label.append(textNode("span", "", "elapsed"));
  toggle.append(textNode("span", "", "activity-chevron"), label);
  toggle.onclick = () => {
    activity.expanded = !expanded;
    activity.tappedWhileRunning = running;
    renderActivity();
  };
  const list = textNode("div", "", "activity-steps");
  list.id = "activity-steps";
  list.hidden = !expanded;
  const nodes = entries.map(entry => workLogNode(entry, activity.open, renderActivity));
  list.append(...groupWorkLog(nodes, activity.open, renderActivity, running));
  const latestReasoning = running
    ? [...steps].reverse().find(step => step.kind === "reasoning" &&
        typeof step.text === "string" && step.text.trim())
    : null;
  const thinking = latestReasoning
    ? textNode("div", `Thinking: ${latestReasoning.text.replace(/\s+/g, " ").trim()}`, "activity-thinking")
    : null;
  // Under the list, so with the list open the newest thought is next to the newest step.
  fillActivity(block, ...[toggle, list, thinking].filter(Boolean));
  list.scrollTop = kept ?? list.scrollHeight;
  placeStop();
  tickElapsed();
  if (nearBottom) showChatEnd();
}
/** Name a finished list that has no "Worked for" time (a chat saved by an older version). */
function idleLabel(stepCount, count) {
  if (stepCount) return `Activity (${count})`;
  // A finished list always holds at least one entry, and its name is the same for every one of them.
  return "Activity";
}
/**
 * Return the work log of a finished exchange in order: its steps and the text
 * messages Codex wrote along the way. Saved steps can still hold a copy of the
 * final answer (`turn.summary`); it is left out, since the answer shows below
 * the log. Pass no turn when the steps belong to another exchange.
 */
function workLogEntries(steps, turn) {
  const entries = [...steps]
    .filter(step => step.kind !== "message" || step.text)
    .sort((a, b) => a.index - b.index);
  const lastText = entries.findLast(step => step.kind === "message");
  // Explicit commentary (a message with a phase) is never the answer, even when the words match.
  if (turn && lastText && !lastText.phase && lastText.text.trim() === turn.summary?.trim())
    entries.splice(entries.indexOf(lastText), 1);
  return entries;
}
/** Build one entry of a work log: a text message as a paragraph block, anything else as a step row. */
function workLogNode(entry, open, redraw) {
  if (entry.kind === "message") return renderMarkdown(entry.text, "message interim");
  return renderStep(entry, open, redraw);
}
/**
 * Put each run of step rows in an indented group, and leave the text messages
 * between the groups, so a message starts where the answer starts, as in the
 * desktop app. A group of two or more rows gets a heading that sums it up
 * ("Ran 3 commands, edited a file"); see stepGroup. Anything that is neither a
 * step row nor inside one (a text message) stands outside the groups.
 */
function groupWorkLog(nodes, open, redraw, running = false) {
  const out = [];
  let rows = [];
  const flush = () => {
    if (rows.length) out.push(stepGroup(rows, open, redraw, running));
    rows = [];
  };
  for (const node of nodes) {
    if (node.classList.contains("step")) {
      rows.push(node);
      continue;
    }
    flush();
    out.push(node);
  }
  flush();
  return out;
}
// What a group heading says for each kind of step, for one and for several.
const STEP_GROUP_WORDS = {
  command: ["ran a command", n => `ran ${n} commands`],
  file_change: ["edited a file", n => `made ${n} file edits`],
  web_search: ["searched the web", n => `searched the web ${n} times`],
  tool_call: ["used a tool", n => `used ${n} tools`],
  reasoning: ["thought", () => "thought"],
  plan: ["updated the plan", () => "updated the plan"],
  error: ["hit an error", n => `hit ${n} errors`],
  phase: ["got ready", () => "got ready"],
};
/** Sum up a group's rows in one line, kinds in the order they first ran, and say how many failed. */
function stepGroupLabel(rows) {
  const counts = new Map();
  for (const row of rows) {
    const kind = STEP_GROUP_WORDS[row.dataset.kind] ? row.dataset.kind : "other";
    counts.set(kind, (counts.get(kind) || 0) + 1);
  }
  const parts = [...counts].map(([kind, n]) => {
    if (kind === "other") return n === 1 ? "1 other step" : `${n} other steps`;
    const [one, many] = STEP_GROUP_WORDS[kind];
    return n === 1 ? one : many(n);
  });
  const text = parts.join(", ");
  const failed = rows.filter(row => row.classList.contains("is-failed")).length;
  return text[0].toUpperCase() + text.slice(1) + (failed ? ` · ${failed} failed` : "");
}
/**
 * Build one group of step rows. One row needs no heading. Several rows get a
 * heading button: the group starts closed once the exchange is over and open
 * while Codex works, so the owner can follow along; a tap is remembered in
 * `open` under the group's first step index ("g+3" open, "g-3" closed), which
 * keeps it through the redraws while Codex works.
 */
function stepGroup(rows, open, redraw, running) {
  const group = textNode("div", "", "step-group");
  if (rows.length < 2) {
    group.append(...rows);
    return group;
  }
  const key = rows[0].dataset.index;
  const shown = open.has(`g+${key}`) || (running && !open.has(`g-${key}`));
  const head = textNode("button", "", "step-group-head");
  head.type = "button";
  head.setAttribute("aria-expanded", String(shown));
  head.append(textNode("span", "", "step-group-chevron"), textNode("span", stepGroupLabel(rows)));
  head.onclick = () => {
    open.delete(`g+${key}`);
    open.delete(`g-${key}`);
    open.add(`g${shown ? "-" : "+"}${key}`);
    redraw();
  };
  for (const row of rows) row.hidden = !shown;
  group.classList.add("has-head");
  group.append(head, ...rows);
  return group;
}
/**
 * Build one row of the step list: icon, text, and a line with a failed
 * command's exit code, the duration, and the running state. A step with
 * output gets a button that shows or hides it; `open` holds the indexes of
 * the steps whose output shows, and `redraw` draws the list again after a tap.
 */
function renderStep(step, open, redraw) {
  const row = textNode("div", "", `step step-${step.kind} is-${step.status}`);
  row.dataset.kind = step.kind;
  row.dataset.index = String(step.index);
  row.append(textNode("span", stepIcons[step.kind] || "•", "step-icon"));
  const body = textNode("div", "", "step-body");
  const text = textNode("div", step.text, "step-text");
  // A command shows on one line (CSS); the whole of it shows on hover and once its output is open.
  if (step.kind === "command") text.title = step.text;
  body.append(text);
  const meta = [];
  if (step.kind === "command" && step.exit_code)
    meta.push(`exit ${step.exit_code}`);
  if (step.duration_ms >= 1000)
    meta.push(
      `${(step.duration_ms / 1000).toFixed(step.duration_ms >= 10000 ? 0 : 1)} s`,
    );
  if (step.status === "running") meta.push("running");
  const footer = textNode("div", "", "step-meta");
  if (meta.length) footer.append(textNode("span", meta.join(" · ")));
  if (step.output) {
    const shown = open.has(step.index);
    const button = textNode(
      "button",
      shown
        ? "Hide output"
        : step.output_truncated
          ? "Show output (first part)"
          : "Show output",
      "step-output-toggle",
    );
    button.type = "button";
    button.onclick = () => {
      if (shown) open.delete(step.index);
      else open.add(step.index);
      redraw();
    };
    footer.append(button);
    if (shown) {
      row.classList.add("output-open");
      body.append(textNode("pre", step.output, "step-output"));
    }
  }
  if (footer.childElementCount) body.insertBefore(footer, body.children[1] || null);
  row.append(body);
  return row;
}
/**
 * Fetch the open chat from the worker into state.task and draw it; force
 * redraws it even when nothing changed. A response that arrives after another
 * chat was opened is dropped.
 */
let selectedRead = 0;
let appliedSelectedRead = 0;
async function fetchSelected(force = false, {shared = false} = {}) {
  const id = state.id;
  const generation = state.generation;
  if (!id) return;
  const read = ++selectedRead;
  const helperRead = nextHelperRead();
  let data;
  try {
    data = await watchRead("chat", () => api(`tasks/${encodeURIComponent(id)}`));
  } catch (error) {
    // A chat that only existed as a queued message is gone once that message
    // is removed, here or in another tab.
    if (
      error.status === 404 &&
      state.task?.status === "in_queue" &&
      generation === state.generation &&
      id === state.id
    )
      return selectChat(null);
    throw error;
  }
  if (generation !== state.generation || id !== state.id || read < appliedSelectedRead
      || (shared && (state.busy || state.settingsBusy || taskActive()))) return;
  appliedSelectedRead = read;
  const before = state.task?.status;
  state.task = data.task;
  if (!shared) polls.sharedChat.after(sharedChatDelay());
  if (data.task?.helpers) applyHelperSnapshot(id, data.task.helpers, helperRead); // Seed the helper group from the task read.
  // An exchange that just ended may have proposed a schedule; the Settings icon reads the schedules at once. A
  // chat opened after its exchange already ended has no earlier status, so any change to a finished status counts.
  if (!["queued", "running"].includes(data.task.status) && before !== data.task.status)
    document.dispatchEvent(new Event("chat-exchange-end"));
  // An answer that waits too goes ahead of the message its question holds, so the answer is the one to show.
  const older = data.task.status === "waiting_for_input" && data.task.queued_message?.sent_during_turn_id
    ? data.task.queued_message
    : null;
  const answer = older && state.queue.find(entry => entry.task_id === id && entry.queue_id !== older.queue_id);
  if (answer) data.task.queued_message = { ...answer, position: answer.position - 1 };
  const queued = data.task.queued_message;
  if (queued) {
    // The locked controls show what is sent next: the waiting message's own choice, or the chat's for the answer to
    // a question that holds the message. The choice stays when the message is stopped or removed.
    const next = heldByQuestion(data.task) ? data.task : queued;
    state.chatSettings.set(id, next.chat_settings || NO_SELECTION);
    if (next.permission_mode) state.permissionModes.set(id, next.permission_mode);
  } else if (!state.chatSettings.has(id))
    state.chatSettings.set(
      id,
      data.task.chat_settings || NO_SELECTION,
    );
  state.loading = false;
  renderTask(force);
}
/** Whether an exchange ended with a question that offers choices; a question without them stays plain text. */
function offersChoices(turn) {
  return Boolean(turn?.question && turn.choices?.length);
}
/**
 * Whether the exchange after a question is its answer. A command such as /compact and a scheduled run are not, and a
 * question whose exchange ended in another way did not wait for one.
 */
function answersQuestion(turn, next) {
  return Boolean(next) && !next.command && !next.task_source && (turn.status || "waiting_for_input") === "waiting_for_input";
}
/** Return the offered choice that the next message sent, or undefined. A button sends its exact text and no files. */
function chosenChoice(turn, next) {
  if (!offersChoices(turn) || !answersQuestion(turn, next) || next.prompt_attachments?.length) return undefined;
  return turn.choices.find(choice => choice === next.message);
}
/** Build a pattern for a text of Codex as it can stand in its answer: any space or line end between the words. */
function loosePattern(text) {
  return text.trim().split(/\s+/)
    .map(word => word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&").replace(/['’]/g, "['’]")).join("\\s+");
}
/** Whether a text holds only these choices, as a list or as "A, or B", with at most a short heading such as "Options:". */
function onlyChoices(text, choices) {
  const sign = "[^\\p{L}\\p{N}]";
  // Before each choice: signs, and a number or a short word such as "or".
  const list = choices.map(choice => `${sign}*(?:[\\p{L}\\p{N}]{1,4}${sign}+)?${loosePattern(choice)}`).join("");
  return new RegExp(`^(?:${sign}*\\p{L}[^\\n:.!?]{0,40}:)?${list}${sign}*$`, "iu").test(text);
}
const LIST_LINE = /^\s*(?:[-*+•]|\d+[.)])\s/;
// A last line with nothing but Markdown signs and one word, such as "**Question:", is what stood before the question.
const QUESTION_HEADING = /(?:^|\n)[ \t#>*_+-]{0,12}(?:\p{L}{1,40}:)?[ \t*_]{0,6}$/u;
const SENTENCE_START = /(?:^|[.!?:…\n])[^\p{L}\p{N}]*$/u;
const SENTENCE_END = /^[ \t*_"'”’)]*(?:[.!?:\n]|$)/;
/** Whether the question found in an answer is a sentence of its own: a part of a longer one is not cut out. */
function standsAlone(text, {0: found, index}) {
  return SENTENCE_START.test(text.slice(Math.max(index - 80, 0), index)) &&
    (/[.!?:][*_]*$/.test(found) || SENTENCE_END.test(text.slice(index + found.length)));
}
/**
 * Return the answer's text without the question and the list of its choices, which the card shows: Codex writes both
 * in its answer too (ask_owner). A line that says more than the choice itself stays.
 */
function textWithoutQuestion({summary, question, choices}) {
  const text = summary || "";
  const words = loosePattern(question);
  const last = [...text.matchAll(new RegExp(`([*_]{1,3})${words}\\1|${words}`, "giu"))].at(-1);
  const found = last && standsAlone(text, last) ? last : null;
  // Without the question in the text, only its last paragraph can be the list of choices.
  const start = found ? found.index : Math.max(text.lastIndexOf("\n\n"), 0);
  const before = text.slice(0, start);
  const after = text.slice(start + (found ? found[0].length : 0));
  const isChoice = line => LIST_LINE.test(line) && choices.some(choice => onlyChoices(line, [choice]));
  const rest = onlyChoices(after, choices) ? "" : after.split("\n").filter(line => !isChoice(line)).join("\n");
  if (!found) return before + rest;
  return [before.trimEnd().replace(QUESTION_HEADING, "").trimEnd(), rest.trim()].filter(Boolean).join("\n\n");
}
/** Build a button for each answer Codex offers. A click sends it as the next message; the message box stays free. */
function renderChoices(turn) {
  const group = textNode("div", "", "choices");
  group.setAttribute("role", "group");
  group.setAttribute("aria-label", "Answers Codex offers");
  turn.choices.forEach((choice, index) => {
    group.append(pushButton(markdownPlain(choice) || choice, "subtle choice", () => sendChoice(turn.turn_id, index)));
  });
  return group;
}
/**
 * Show a question of Codex with choices: a card with the question and its buttons while it waits, else one closed line
 * that says how it ended and opens to the question. `next` is the exchange after it, `open` whether it takes an answer.
 */
function renderChoiceCard(turn, next, waits, open) {
  const chosen = chosenChoice(turn, next);
  const answered = answersQuestion(turn, next) ? "You answered" : "Not answered";
  const card = approvalCard({approval_id: `${state.id}/${turn.turn_id}`}, waits, chosen ? "You chose" : answered,
    chosen && (markdownPlain(chosen) || chosen));
  card.classList.add("choice-card");
  card.setAttribute("aria-label", "Question from Codex");
  card.append(renderMarkdown(turn.question, "message question"));
  if (open) card.append(renderChoices(turn));
  return card;
}
// Only an exchange with a turn id of this form can have saved steps (see TURN_ID_RE in server.py).
const SAVED_TURN_ID = /^[0-9a-f]{32}$/;
/** Return the cache entry for an earlier answer's saved steps, made empty the first time. */
function earlierSteps(taskId, turnId) {
  const key = `${taskId}/${turnId}`;
  const entry = state.earlierSteps.get(key) ||
    {steps: null, loading: false, failed: false, open: new Set(), redraws: new Set()};
  state.earlierSteps.set(key, entry);
  return entry;
}
/**
 * Fetch an earlier answer's saved steps once, then redraw its list. A chat redrawn while the fetch runs adds its own list
 * to the ones redrawn after it. A failed fetch leaves the steps unknown, so the next opening tries again.
 */
async function loadEarlierSteps(taskId, turn, entry, redraw) {
  if (entry.steps) return;
  entry.redraws.add(redraw);
  if (entry.loading) return;
  entry.loading = true;
  try {
    const data = await api(`tasks/${encodeURIComponent(taskId)}/activity?turn=${encodeURIComponent(turn.turn_id)}`);
    entry.steps = workLogEntries(data.steps, turn);
    entry.partial = data.turn_id === turn.turn_id && data.partial || "";
    entry.failed = false;
  } catch (error) {
    entry.failed = true;
  } finally {
    entry.loading = false;
  }
  const redraws = [...entry.redraws];
  entry.redraws.clear();
  for (const draw of redraws) draw();
}
/** Build the work log of an earlier answer, or one line that says why there is none. */
function earlierStepRows(entry, redraw) {
  if (entry.steps === null)
    return [textNode("p", entry.failed ? "Could not load the steps. Close and open this line to try again." : "Loading steps…", "muted")];
  if (!entry.steps.length)
    return [textNode("p", "No steps were saved for this answer.", "muted")];
  return entry.steps.map(step => workLogNode(step, entry.open, redraw));
}
/**
 * Build the "Worked for" line of an earlier answer: closed, like the latest answer's line, and opening the same list of
 * steps. The steps load from the worker the first time the line opens. An answer with no saved steps possible (an old
 * chat) keeps the plain line, and with no times either it is left out.
 */
function renderWorked(turn, taskId) {
  const label = workedLabel(turn) || (turn.shared_steps ? "Steps" : "");
  const saved = SAVED_TURN_ID.test(turn.turn_id || "");
  if (!(saved && label)) return label ? textNode("p", label, "worked-line") : null;
  const block = textNode("div", "", "activity worked");
  const toggle = textNode("button", "", "activity-toggle");
  toggle.type = "button";
  toggle.append(textNode("span", "", "activity-chevron"), textNode("span", label));
  const list = textNode("div", "", "activity-steps");
  let entry = earlierSteps(taskId, turn.turn_id);
  const revision = [turn.shared_steps, turn.shared_steps_version, turn.status].join("/");
  if (turn.shared_source && entry.revision !== revision) {
    state.earlierSteps.delete(`${taskId}/${turn.turn_id}`);
    const open = entry.open;
    entry = earlierSteps(taskId, turn.turn_id);
    Object.assign(entry, {revision, open});
  }
  const fill = () => list.replaceChildren(...groupWorkLog(earlierStepRows(entry, fill), entry.open, fill));
  const show = open => {
    state.workedOpen[open ? "add" : "delete"](turn.turn_id);
    toggle.setAttribute("aria-expanded", String(open));
    list.hidden = !open;
    if (open) loadEarlierSteps(taskId, turn, entry, fill);
  };
  fill();
  show(state.workedOpen.has(turn.turn_id));
  toggle.onclick = () => show(list.hidden);
  block.append(toggle, list);
  return block;
}
