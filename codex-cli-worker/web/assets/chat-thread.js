"use strict";
// Render one conversation with its answers, approvals, and queue. chat-activity.js follows its work and builds the
// work log of an earlier answer.
// The fields of each tool question that waits, by approval_id: a redraw puts them back with what the user typed.
const questionFields = new Map();

/** Build a button that runs onclick and submits no form. */
function pushButton(text, className, onclick) {
  return Object.assign(textNode("button", text, className), {type: "button", onclick});
}
/** Keep document ids subject to the same validation as image ids. */
function messageAttachments(list) {
  return (Array.isArray(list) ? list : []).filter(item =>
    item && ['image', 'file'].includes(item.kind) && /^[0-9a-f]{32}$/.test(item.attachment_id));
}
/**
 * The chat's permission mode for the next message. A Full access choice reads as Default once the owner's switch is off
 * (full_access.js sets the flag), so the page shows and sends what the worker will run. This holds in a chat that a
 * schedule opened too; the schedule's own runs keep the schedule's mode. A new chat with no pick of its own starts on
 * the mode picked last, which the worker keeps.
 */
function selectedPermissionMode() {
  const saved = state.id ? state.task?.permission_mode : state.catalog?.new_chat_permission_mode;
  const mode = state.permissionModes.get(state.id) || saved || 'default';
  return mode === 'full-access' && document.body.dataset.fullAccess !== 'on' ? 'default' : mode;
}
/** Return the image attachments in a list that carry a well-formed id. */
function imageAttachments(list) {
  return messageAttachments(list).filter(item => item.kind === "image" && typeof item.attachment_id === "string");
}
/** Build a worker-relative attachment URL from ids only, never from server text. */
function attachmentUrl(taskId, attachment, download = false) {
  const id = encodeURIComponent(attachment.attachment_id);
  return `tasks/${encodeURIComponent(taskId)}/attachments/${id}${download ? "?download=1" : ""}`;
}
/** Format a byte count as KB or MB for the attachment caption. */
function sizeLabel(bytes) {
  if (!Number.isFinite(bytes) || bytes <= 0) return "";
  return bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
/**
 * Build the card that downloads one file: the label shown on the card, its size and a download arrow. `label` is
 * what the card reads; a path tells two files with one name apart. `title` keeps the words the link wrote for itself
 * with the card. The saved name is always the file's own, whatever the card shows.
 */
function fileCard(name, size, href, label = name, title = "") {
  const visibleLabel = title && title !== label ? `${title} · ${label}` : label;
  const card = textNode("a", `${visibleLabel} · ${sizeLabel(size)} ↓`, "document-attachment");
  card.href = href;
  card.download = name || "document";
  if (title && title !== label) card.title = title;
  offerAppSave(card, card.download);
  return card;
}
/**
 * Return what turns a link in an answer into a download of a file Codex saved in this chat's files folder, or null when
 * the chat has none. Only files the worker listed are offered, and the worker checks the path again when asked. The
 * words the link wrote for itself come along, so the card keeps them beside the name or path it shows.
 */
function chatFileLinks(task) {
  const listing = task?.chat_files;
  if (!listing?.folder || !listing.files?.length) return null;
  const sizes = new Map(listing.files.map((file) => [file.path, file.size]));
  // How many listed files share each name; a name more than one file has is ambiguous.
  const names = new Map();
  for (const file of listing.files) {
    const name = file.path.split("/").at(-1);
    names.set(name, (names.get(name) || 0) + 1);
  }
  const prefix = `${listing.folder.replace(/\/+$/, "")}/`;
  return (href, label = "") => {
    let path = String(href || "").replace(/^file:\/\//, "");
    // Per part, so that %23 and %3F in a file name become # and ? (decodeURI keeps them encoded).
    try { path = path.split("/").map(decodeURIComponent).join("/"); } catch { return null; }
    const relative = path.startsWith(prefix) ? path.slice(prefix.length) : "";
    if (!sizes.has(relative)) return null;
    const parts = relative.split("/");
    const name = parts.at(-1);
    const url = `tasks/${encodeURIComponent(task.task_id)}/files/${parts.map(encodeURIComponent).join("/")}`;
    // An ambiguous name shows its path in the files folder, so two cards never read alike.
    return fileCard(name, sizes.get(relative), url, names.get(name) > 1 ? relative : name, label);
  };
}
/**
 * The line that says the chat's file list is not complete, or null when every eligible file is listed. The worker's
 * list stops at its cap in sorted order, so a link to a later file stays plain text; the line suggests the way out.
 */
function fileListNote(task) {
  const listing = task?.chat_files;
  if (!listing?.folder || listing.complete !== false) return null;
  return textNode("p", "Some files in this chat are not listed: the page offers only the first of them in order, so " +
    "a link to a later file stays plain text. Ask Codex to copy the report to a name that sorts first in the files " +
    "folder, and link that copy.", "history-note files-incomplete");
}
// How often a picture that failed to load is asked for again before the page stops asking.
const PICTURE_TRIES = 3;
/** Render image attachments with a full-size link and a download button. */
function renderAttachments(taskId, attachments, alt = "Image generated by Codex", className = "attachments") {
  const list = textNode("div", "", className);
  for (const attachment of attachments) {
    if (attachment.kind === 'file') {
      list.append(fileCard(attachment.name, attachment.size, attachmentUrl(taskId, attachment, true)));
      continue;
    }
    const figure = textNode("figure", "", "attachment");
    const link = outsideLink("", attachmentUrl(taskId, attachment));
    link.title = "Open full size";
    const img = document.createElement("img");
    img.className = "attachment-image";
    img.src = link.href;
    img.alt = attachment.revised_prompt || alt;
    img.loading = "lazy";
    img.decoding = "async";
    // How often this picture has been asked for again after a failure; a redraw makes a new one.
    let tries = 0;
    img.onerror = async () => {
      // Two answers of the worker say that the picture is gone: 410 for an upload that its daily cleanup removed, and
      // 404 for a file that is not there.
      let status = 0;
      try { status = (await fetch(link.href)).status; } catch { /* No answer: ask again. */ }
      if (status === 410 || status === 404) {
        const reason = status === 410 ? "Attachment removed after 7 days." : "This image is no longer available.";
        figure.replaceChildren(textNode("p", reason, "attachment-missing"));
        return;
      }
      // A lost connection, a worker that is still starting, a page that was asleep: none of these says the picture is
      // gone, so it is asked for again, at most PICTURE_TRIES times, and one failure does not take it out of the chat.
      tries += 1;
      if (tries > PICTURE_TRIES) return; // It stays in its own place with its own alt text, and is never called gone.
      img.src = `${link.href}?try=${tries}`; // A fresh address, so a failure the browser held back is not asked twice.
    };
    link.append(img);
    const caption = textNode("figcaption", "");
    caption.append(textNode("span", [attachment.name, sizeLabel(attachment.size)].filter(Boolean).join(" · ")));
    const download = textNode("a", "Download");
    download.href = attachmentUrl(taskId, attachment, true);
    download.setAttribute("download", attachment.name || "image");
    offerAppSave(download, attachment.name || "image");
    caption.append(download);
    figure.append(link, caption);
    list.append(figure);
  }
  return list;
}
// Home Assistant's own configuration check runs after YAML changes; say how it went.
const checkLabels = {
  valid: "Home Assistant configuration check passed",
  invalid: "Home Assistant configuration check failed",
  unavailable: "Home Assistant could not check the configuration",
};
/** Build the line on how Home Assistant's configuration check went, with its errors and warnings; null when unknown. */
function renderConfigCheck(check) {
  if (!check || !checkLabels[check.result]) return null;
  const node = textNode("div", "", `check check-${check.result}`);
  node.append(textNode("span", { valid: "✓", invalid: "✕", unavailable: "?" }[check.result], "check-mark"),
    textNode("span", checkLabels[check.result]));
  if (check.result !== "valid" && check.errors) node.append(textNode("pre", check.errors, "check-detail"));
  if (check.warnings) node.append(textNode("pre", `Warnings: ${check.warnings}`, "check-detail"));
  return node;
}
/** Show the running time next to the waiting line and the step list heading. */
function tickElapsed() {
  const activity = state.activity;
  const running = activity && activity.id === state.id && activity.startedAt !== null &&
    (activity.running || taskActive());
  const label = running ? ` · ${elapsedLabel(Date.now() - activity.startedAt)}` : "";
  for (const node of document.querySelectorAll(".elapsed")) {
    if (node.textContent !== label && (textHold.over || !textSelected(node))) node.textContent = label;
  }
  tickHelpers(); // The children's clocks tick beside the parent's, each from its own start.
}
/** Whether the question needs its own line: from 0.3.3 the answer text holds it (ask_owner), an older one does not. */
function showsQuestionApart(turn) {
  return Boolean(turn.question) && !(turn.summary || "").includes(turn.question);
}
/** Say when the open chat will be deleted, in its last days before that; hide the line otherwise. */
function showRetentionWarning(warning) {
  const line = $("retention-warning");
  if (!line) return;
  const when = warning ? dateLabel(warning.deletes_at, true) : "";
  line.hidden = !when;
  line.textContent = when ? `This chat will be deleted on ${when} unless you send a message. Pin it to keep it.` : "";
}
// The phone holds the chat: the ChatGPT app works in this chat's thread, so the worker records this sentence in
// place of the raw "active writer" error, and the note below offers one button that takes the chat back.
const PHONE_HAS_CHAT = "Remote Control has this chat.";
const PHONE_TAKE_BACK_PRICE = "Remote Control is cut off until the host is back, after the answer here.";
/** Whether the worker says the phone holds this chat's thread; the note with the button takes its place. */
function phoneHolds(task) {
  return Boolean(task?.phone_holds_chat) && task.status === "failed";
}
/** Build the note that stands in place of the raw active-writer error: the sentence, the button and the price. */
function renderPhoneHolds(task) {
  const card = textNode("div", "", "phone-holds");
  card.setAttribute("role", "status");
  card.append(textNode("p", task.summary || PHONE_HAS_CHAT, "phone-holds-sentence"));
  const row = textNode("div", "", "phone-holds-actions");
  row.append(pushButton("Take back", "choice", () => takeBackChat(task.task_id)),
    textNode("span", PHONE_TAKE_BACK_PRICE, "phone-holds-price"));
  card.append(row);
  return card;
}
/**
 * Take this chat back from the phone. The worker stops the host, sends the kept message and starts the host again
 * after the answer (take_back_chat in server.py), so closing the page does not leave the phone cut off. When the
 * host does not stop in time, the worker's sentence shows and the message stays. The worker refuses anyone but an
 * administrator on the page, as it does for Turn off.
 */
async function takeBackChat(id) {
  if (state.busy) return;
  let failure = null;
  state.busy = true; // Keeps the button and the message box locked, and this chat open.
  controls();
  showError(null);
  try {
    // The worker waits for the host's stop longer than the default request limit.
    await api(`tasks/${encodeURIComponent(id)}/take-back`, {}, "POST", { limitMs: REMOTE_STOP_TIMEOUT_MS });
    noteStarted(id);
  } catch (error) {
    failure = error;
  } finally {
    state.busy = false;
  }
  await selectChat(id);
  await Promise.allSettled([loadList()]);
  if (failure && state.id === id) showError(failure);
}
let sharedChatRead = false;

function sharedChatDelay() {
  return state.task?.shared_possible || state.task?.shared_live ? 5000 : 60000;
}

async function refreshSharedChat() {
  if (sharedChatRead || document.hidden || !state.id || state.loading || state.busy
      || state.settingsBusy || taskActive()) return;
  sharedChatRead = true;
  try {
    await fetchSelected(false, {shared: true});
  } catch {
    // The next refresh retries while the saved chat stays on screen.
  } finally {
    sharedChatRead = false;
  }
}
poll("sharedChat", refreshSharedChat, sharedChatDelay);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) polls.sharedChat.run();
});

function currentPageTurn() {
  const turns = state.task?.turns || [];
  const current = turns.find(turn => turn.turn_id === state.task.current_turn_id);
  // A number that the list does not hold: the newest exchange of the page is the current one.
  return current ? !current.shared_source && current : turns.findLast(turn => !turn.shared_source);
}

const STEER_STATE_LABELS = {
  reserved: "Delivering to the running turn…",
  "delivered to the running turn": "Delivered to the running turn",
  refused: "Not delivered to the running turn",
  unconfirmed: "Delivery unconfirmed · not sent again",
};
/** Mark a message that corrects an earlier one: an exchange, a text added to a running turn, or a waiting message. */
function markCorrection(node, message) {
  if (message.corrects_turn_id) node.append(textNode("p", "Edited version of your earlier message.", "correction-label"));
}
/** Show texts submitted to a running turn in submission order beneath the original message, with delivery state. */
function renderSteered(exchange, turn) {
  for (const record of Array.isArray(turn.steered) ? turn.steered : []) {
    if (!record || typeof record !== "object") continue;
    const item = textNode("div", "", "steered-entry");
    if (record.submission_id) item.dataset.submissionId = record.submission_id;
    item.dataset.steerState = record.state || "";
    markCorrection(item, record);
    const cls = record.state === "delivered to the running turn" ? "message user steered" : "message user queued steered";
    if (record.text) item.append(renderMarkdown(record.text, cls));
    item.append(textNode("p", STEER_STATE_LABELS[record.state] || String(record.state || ""), "turn-meta steer-state"));
    exchange.append(item);
  }
}
// What the worker saves as the text of a stopped exchange (CANCELLED_TASK_SUMMARY).
const STOPPED_TEXT = "Task cancelled";
/** Draw the open chat: every exchange with its answer, saved copies, and steps. */
function renderTask(force = false) {
  const task = state.task;
  if (!task) return;
  const queued = task.queued_message || null;
  if (state.edit && !state.edit.saving && (state.edit.id !== queued?.queue_id || queued?.steer))
    recoverQueuedEdit(state.edit);
  $("chat-title").textContent = task.title || "Untitled chat";
  showRetentionWarning(task.deletion_warning);
  $("chat-status").textContent = task.status === "in_queue"
    ? "In queue · not sent yet"
    : `${task.permission_required ? "Permission needed" : labels[task.status] || task.status} · ${dateLabel(task.updated_at, true)}${queued ? " · next message in queue" : ""}`;
  const signature = JSON.stringify([
    task.turns, task.task_source, task.history_incomplete, task.shared_history_gap, task.status, task.phone_holds_chat,
    task.chat_files?.complete,
    queued && [queued.queue_id, queued.message, queued.prompt_attachments, queued.revision, queued.steer],
    task.current_turn_id, state.edit?.id, state.catalog?.backup_retention_days, chatWorks(task.task_id),
  ]);
  // Keep the old signature while a selection holds the draw, but refresh controls and polling.
  if (!force && (signature === state.signature || holdDrawing())) {
    const note = queued && !queued.steer && $("queued-note");
    if (note && note.textContent !== queueNote() && !holdDrawing()) note.textContent = queueNote();
    controls();
    ensureActivity();
    return;
  }
  state.signature = signature;
  // This draws all that waited, so the end of the selection does not draw it a second time.
  textHold.waiting = false;
  const area = $("messages");
  const nearBottom = area.scrollHeight - area.scrollTop - area.clientHeight < 100;
  const oldScroll = area.scrollTop;
  const focused = document.activeElement;
  const [stopFocused, typing] = [focused === stopButton, focused?.closest(".question-fields") && focused];
  const helperFocus = captureHelperFocus();
  area.replaceChildren();
  if (task.history_incomplete)
    area.append(textNode("p", "This chat predates conversation history. Available messages and the latest saved " +
      "response are shown; some earlier responses may be missing.", "history-note"));
  if (task.shared_history_gap && task.shared_possible)
    area.append(textNode("p", "Some Remote Control history is still missing.", "history-note"));
  const turns = task.turns || [];
  const current = currentPageTurn()?.turn_id;
  const pageTurns = turns.filter(turn => !turn.shared_source);
  let pageIndex = 0;
  let newCard = null;
  let waitsAboveAnswer = false;
  let hintWaits = false;
  for (const turn of turns) {
    const previous = pageTurns[pageIndex - 1];
    const next = pageTurns[pageIndex + 1];
    if (!turn.shared_source) pageIndex++;
    const latest = turn.turn_id === current && !turn.shared_source;
    const exchange = textNode("section", "", "exchange");
    const source = turn.task_source || (turn === turns[0] ? task.task_source : null);
    // Chats the removed lead channel started keep their limits but show no lead label.
    if (source === "schedule") exchange.append(textNode("p", "Scheduled run", "muted task-source"));
    markCorrection(exchange, turn);
    const sent = messageAttachments(turn.prompt_attachments);
    if (sent.length) exchange.append(
      renderAttachments(task.task_id, sent, "Image attached to your message", "attachments user-attachments"));
    // The closed line of the question above already says which choice was taken.
    if (turn.message && !chosenChoice(previous, turn)) exchange.append(renderMarkdown(turn.message, "message user"));
    // A slash command and an answer to a question cannot be corrected.
    if (turn.message && !turn.shared_source && !turn.command && !(previous && answersQuestion(previous, turn))
        && !slashCommand(turn.message, {includeUnavailable: true})) {
      const edit = pushButton("Edit", "correct-button subtle", () => correctMessage(turn));
      edit.setAttribute("aria-label", "Edit this message");
      exchange.append(edit);
    }
    renderSteered(exchange, turn);
    if (turn.shared_source) exchange.append(textNode("p",
      turn.shared_source === "remote" ? "Remote Control" : "Shared history", "muted task-source"));
    for (const input of turn.shared_inputs || []) exchange.append(renderMarkdown(input.text, "message user"));
    if (!turn.shared_source) {
      exchange.append(helperMount(turn.turn_id));
    }
    if (turn.shared_source) {
      const worked = renderWorked(turn, task.task_id);
      if (worked) exchange.append(worked);
    }
    const active = latest && task.status === "running";
    const attachments = imageAttachments(turn.attachments);
    // A configuration check is an answer of its own, so an exchange that holds one is never drawn empty.
    const configCheck = renderConfigCheck(turn.config_check);
        // The phone holds the chat: for the failed turn the note below stands in place of its answer.
    const heldTurn = phoneHolds(task) && latest;
    const hasAnswer = !heldTurn
      && (turn.summary || turn.details || turn.question || attachments.length || Boolean(configCheck));
    // Waiting or answered, the permission cards stand in one place: below the working lines and above the answer.
    const cards = (turn.approvals || []).map(approval => {
      const card = renderApproval(approval, task.task_id, turn.turn_id, active);
      if (active && approval.status === "pending") {
        hintWaits = true; // The note above the message box stays away while this card waits (studio.js).
        if (hasAnswer || wordsFor(turn)) waitsAboveAnswer = true;
        // Bring each new request into view once, even if the owner scrolled up.
        if (!state.approvalsShown.has(approval.approval_id)) {
          state.approvalsShown.add(approval.approval_id);
          newCard = card;
        }
      }
      return card;
    });
    // The place for the words of an answer that is being written, or that a stop cut off; null for any other.
    const words = heldTurn ? null : wordsBox(turn, latest,
      Boolean(turn.summary || turn.details || turn.question || configCheck));
    if (hasAnswer) {
      // The steps sit closed behind one "Worked for" line above the answer, as in the desktop app.
      if (latest) exchange.append(activityBlock(), activityText());
      else if (!turn.shared_source) {
        const worked = renderWorked(turn, task.task_id);
        if (worked) exchange.append(worked);
      }
      exchange.append(...cards);
      const answer = textNode("div", "", "answer");
      // No visible "Codex" label above the reply; a screen reader still hears whose reply it is.
      answer.setAttribute("role", "group");
      answer.setAttribute("aria-label", "Codex reply");
      // A picture that Codex made before it wrote stands above the text; any other one stays below it.
      const first = attachments.filter(item => item.place === "before_answer");
      const later = attachments.filter(item => item.place !== "before_answer");
      if (first.length) answer.append(renderAttachments(task.task_id, first, undefined, "attachments attachments-first"));
      const fileLinks = chatFileLinks(task);
      const offered = offersChoices(turn);
      const text = offered ? textWithoutQuestion(turn) : turn.summary;
      if (words) answer.append(words);
      // With words above it, the line below them says enough (chat.css).
      if (text) answer.append(renderMarkdown(text, text === STOPPED_TEXT ? "message stopped-text" : "message", fileLinks));
      if (turn.details && turn.details !== turn.summary)
        answer.append(renderMarkdown(turn.details, "message details", fileLinks));
      if (offered) {
        const waits = latest && task.status === "waiting_for_input";
        // A question of Codex waits for its answer too, so the note above the message box stays away while it waits.
        if (waits) hintWaits = true;
        // While an answer waits in the queue, the question is still open but takes no second answer.
        answer.append(renderChoiceCard(turn, next, waits, waits && (!queued || heldByQuestion(task))));
      } else if (showsQuestionApart(turn)) answer.append(renderMarkdown(turn.question, "message question"));
      if (configCheck) answer.append(configCheck);
      if (later.length) answer.append(renderAttachments(task.task_id, later));
      const ended = dateLabel(turn.completed_at || turn.updated_at || turn.created_at, true);
      answer.append(textNode("div", [labels[turn.status], ended].filter(Boolean).join(" · "), "turn-meta"));
      exchange.append(answer);
    } else if (["queued", "running"].includes(turn.status)) {
      const working = turn.shared_source ? "Working…"
        : task.permission_required ? "Waiting for your permission…" : "Working on your request…";
      const pending = textNode("p", turn.status === "queued" ? "Getting started…" : working, "pending");
      if (latest) {
        pending.id = "pending";
        pending.append(textNode("span", "", "elapsed"));
      }
      exchange.append(pending);
      if (latest) exchange.append(activityBlock(), activityText());
    } else if (turn.shared_source) {
      exchange.append(textNode("div", labels[turn.status] || turn.status, "turn-meta"));
    }
    if (!hasAnswer) exchange.append(...cards, ...(words ? [words] : []));
    const stopped = renderStoppedEarly(turn);
    if (stopped) exchange.append(stopped);
    area.append(exchange);
  }
  // The phone holds the chat: the note with the button stands in place of the raw active-writer error.
  if (phoneHolds(task)) area.append(renderPhoneHolds(task));
  // A file list that left an eligible file out of its cap: say so, and how to get the link offered as a download.
  const filesNote = fileListNote(task);
  if (filesNote) area.append(filesNote);
  if (queued) renderQueued(area, task.task_id, queued);
  // The note above the message box takes its turn: it shows once nothing in this chat waits for an answer.
  setAgentsHintWaiting(hintWaits);
  placeStatus();
  renderActivity();
  // Before the scroll: Stop can make its line higher.
  placeStop();
  if (stopFocused && !stopButton.hidden) stopButton.focus({preventScroll: true});
  restoreHelperFocus(helperFocus);
  if (typing?.isConnected) typing.focus({preventScroll: true});
  // The end of the chat shows a waiting card, unless a partial answer follows it: then scroll to the card itself, once.
  const toEnd = force || (!waitsAboveAnswer && (nearBottom || newCard));
  // Before the scroll too: the note above the message box can make the chat area lower.
  controls();
  if (toEnd) showChatEnd();
  else area.scrollTop = oldScroll;
  if (newCard && waitsAboveAnswer) newCard.scrollIntoView({block: "nearest"});
  ensureActivity();
}
// The table of /status under the open chat, or null. It is no message: only this page holds it. `known` has the ids of
// the messages above it, so that the next message removes it.
let statusCard = null;
let statusEpoch = 0;
/** Remove the table of /status. */
function closeStatus() {
  statusEpoch++;
  statusCard?.node.remove();
  statusCard = null;
}
/** Return the ids of a chat's messages, the waiting one included, so that a later message is known as new. */
function messageIds(task) {
  return [...(task?.turns || []).map(turn => turn.turn_id), task?.queued_message?.queue_id].filter(Boolean);
}
/** Put the table of /status below the last message, or remove it when a message came after it. */
function placeStatus() {
  if (!statusCard) return;
  const ids = messageIds(state.task);
  statusCard.known ??= new Set(ids);
  if (ids.every(id => statusCard.known.has(id))) $("messages").append(statusCard.node);
  else closeStatus();
}
/** Say what is left of the plan, as the worker's status card does but in the browser's time; without figures, the reason. */
function planText(usage) {
  const parts = [["five_hour", "5h"], ["weekly", "7d"]].filter(([key]) => usage?.[`${key}_percent`]).map(([key, name]) => {
    const reset = dateLabel(usage[`${key}_reset_at`], true) || usage[`${key}_reset`];
    return `${name} ${usage[`${key}_percent`]}% left${reset ? `, resets ${reset}` : ""}`;
  });
  if (!parts.length) return usage?.error || "Quota is currently unavailable.";
  return `${usage.status === "deferred" ? "Last known: " : ""}${parts.join(" · ")}`;
}
/** Escape a value for a Markdown table cell. Open brackets stay: a backslash before one starts a formula (markdown.js). */
function tableCell(value) {
  return String(value).replace(/\s+/g, " ").replace(/[\\`*_\]<&~|$]/g, "\\$&");
}
/** Build the table of /status with its title and its Close button. */
function statusNode(rows) {
  const card = textNode("section", "", "status-card");
  card.setAttribute("aria-label", "Status");
  const close = pushButton("Close", "subtle", () => {
    closeStatus();
    $("messages").focus({preventScroll: true});
  });
  const head = textNode("div", "", "status-head");
  head.append(textNode("h3", "Status"), close);
  const lines = rows.map(({label, value}) => `| ${tableCell(label)} | ${tableCell(value)} |`);
  card.append(head, renderMarkdown(["| Item | Value |", "|---|---|", ...lines].join("\n"), "message"));
  return card;
}
/** Show what the open chat runs on and how full it is, below its last message; a new chat has only the plan. */
async function showStatus() {
  const {id, generation} = state;
  const epoch = statusEpoch;
  showError(null);
  try {
    // A chat whose first message still waits in the queue is new to the worker too.
    const rows = id && state.task?.status !== "in_queue"
      ? (await api(`tasks/${encodeURIComponent(id)}/status-card`)).rows
      : [{label: "Your plan", value: planText((await api("status")).codex_usage)}];
    if (generation !== state.generation || epoch !== statusEpoch) return;
    closeStatus();
    statusCard = {node: statusNode(rows), known: null};
    // A chat that still loads gets the table when it is drawn (renderTask).
    if (state.loading) return;
    placeStatus();
    $("messages").scrollTop = $("messages").scrollHeight;
  } catch (error) {
    if (generation === state.generation) showError(error);
  }
}
// Kept only while this page is open: the answered cards the owner opened.
const openedCards = new Set();
/** Return the first line of what a permission request asked for, for its closed line. */
function approvalHeadline(approval) {
  const plain = approval.confirmation || {};
  const first = [
    approval.command, approval.action, plain.what, approval.tool, approval.network,
    approval.changes?.[0]?.path, approval.scope,
  ].find(value => typeof value === "string" && value.trim());
  return first ? first.trim().split("\n")[0] : "";
}
/** A card's command, arguments or diff; a phone shows no scroll bar, so a box that scrolls has a line that says so. */
function cardBox(text, className) {
  const box = textNode("pre", text, className), lines = text.split("\n").length;
  const note = textNode("p", lines > 1 ? `${lines} lines, scroll to read all` : "Scroll to read all", "permission-scroll");
  note.hidden = true; // Measured, so that wrapped lines, the text size and a card that is opened later all count.
  new ResizeObserver(() => { note.hidden = box.scrollHeight <= box.clientHeight; }).observe(box);
  return [box, note];
}
/** Build the frame of a request's card: open while it waits, else one closed line with its status and headline. */
function approvalCard(approval, pending, status, headline) {
  if (pending) return textNode("section", "", "permission-card");
  const card = textNode("details", "", "permission-card disclosure is-answered");
  // An answered card keeps the place it was opened to across a redraw.
  card.open = openedCards.has(approval.approval_id);
  card.addEventListener("toggle", () => openedCards[card.open ? "add" : "delete"](approval.approval_id));
  const summary = textNode("summary", "");
  summary.append(textNode("strong", status));
  if (headline) summary.append(textNode("span", `: ${headline}`, "permission-headline"));
  card.append(summary);
  return card;
}
/** Build one field of a tool's question: its label, its description and a control by its type, with its default. */
function questionField({type, label, description, required, options, default: start}) {
  const [tick, choice] = [type === "boolean", type === "choice"];
  const row = textNode("label", "", tick ? "question-field question-tick" : "question-field");
  const input = textNode(choice ? "select" : "input", "", "question-input");
  if (choice) {
    // By place, not by value: an empty text can be one of the choices, and the first line is no answer.
    const lines = options.map((option, index) => new Option(option.label, index, false, option.value === start));
    input.append(new Option("Choose…", ""), ...lines);
  } else {
    input.type = tick ? "checkbox" : type === "text" ? "text" : "number";
    input.autocomplete = "off";
    if (type === "number") input.step = "any";
    if (tick) input.checked = start === true;
    else input.value = start ?? "";
  }
  const words = textNode("span", required ? `${label} (required)` : label, "question-label");
  row.append(...(tick ? [input, words] : [words, input]));
  if (description) words.after(textNode("span", description, "question-description"));
  return row;
}
/** Read the values of a question's form. The worker judges them; JSON leaves out an empty field, which is undefined. */
function questionContent(fields, box) {
  const inputs = box.querySelectorAll(".question-input");
  return Object.fromEntries(fields.map(({name, type, options}, index) => {
    const input = inputs[index];
    if (type === "boolean") return [name, input.checked];
    if (type === "choice") return [name, options[input.value]?.value];
    // A number box hides a text that is no number: null makes the worker refuse it, where "" would leave it out.
    if (input.validity.badInput) return [name, null];
    return [name, input.value === "" ? undefined : type === "text" ? input.value : Number(input.value)];
  }));
}
/** Show a tool's own question as text: with its form or its link while it waits, else as a closed line with the answer. */
function renderQuestion(approval, taskId, turnId, active) {
  const {approval_id: id, question, server, link, fields = [], answer} = approval;
  const answers = approval.status === "allowed" && answer && typeof answer === "object" ? answer : null;
  const pending = active && approval.status === "pending";
  const status = {allowed: "Answered", denied: "Declined"}[approval.status] || "Expired";
  const card = approvalCard(approval, pending, status, question.trim().split("\n")[0]);
  card.classList.add("question-card");
  card.setAttribute("aria-label", "Question from a tool");
  if (pending) card.append(textNode("strong", "A tool asks you a question"));
  if (server) card.append(textNode("p", `Tool: ${server}`, "permission-folder"));
  card.append(textNode("p", question, "question-text"));
  if (link) card.append(textNode("p", `Host: ${link.host}`), ...cardBox(link.address, "permission-command"));
  if (!pending) {
    questionFields.delete(id);
    if (answers) {
      for (const {name, label, options = []} of (fields || []).filter(field => Object.hasOwn(answers, field.name))) {
        const value = typeof answers[name] === "boolean" ? (answers[name] ? "Yes" : "No") : answers[name];
        const chosen = (options || []).find(option => option.value === value);
        card.append(textNode("p", `${label}: ${chosen ? chosen.label : value}`, "question-text"));
      }
    }
    return card;
  }
  const box = questionFields.get(id) || textNode("div", "", "question-fields");
  if (!questionFields.has(id)) box.append(...fields.map(questionField));
  questionFields.set(id, box);
  const send = (decision, content) => sendApproval(taskId, turnId, id, decision, content);
  const decline = pushButton("Decline", "subtle permission-action", () => send("deny"));
  const yes = link ? outsideLink("Open link", link.address, "subtle permission-action question-link")
    : textNode("button", "Send answer", "permission-action");
  yes.disabled = decline.disabled = state.busy;
  // The same press opens the tab, so the link stays a link; a middle press opens one too and sends no click.
  if (link) yes.onclick = yes.onauxclick = event => {
    if (event.button > 1) return;
    if (yes.disabled || state.busy || state.id !== taskId) event.preventDefault();
    else send("answer");
  };
  const form = document.createElement("form");
  form.noValidate = true;
  form.onsubmit = event => { event.preventDefault(); send("answer", questionContent(fields, box)); };
  const actions = textNode("div", "", "choices");
  actions.append(yes, decline);
  form.append(box, textNode("p", approval.scope, "permission-scope"), textNode("p", approval.note, "permission-note"), actions);
  card.append(form);
  return card;
}
// controls() turns the actions of a card off; a link has no such state of its own, so it is told here.
document.addEventListener("chat-view", () => {
  for (const link of document.querySelectorAll(".question-link")) link.setAttribute("aria-disabled", String(link.disabled));
});
/** True when a saved approval was allowed for a chat or a message rather than once. */
function allowedWider(approval, pending) {
  const chosen = typeof approval.allowed_for === "string" ? approval.allowed_for.trim() : "";
  return !pending && approval.status === "allowed" && Boolean(chosen) && chosen !== "Allowed once";
}
/** Prefix a pending choice's text with its button label unless it already starts with it. */
function labelChoice(button, text) {
  const trimmed = typeof text === "string" ? text.trim() : "";
  const label = typeof button === "string" ? button.trim() : "";
  if (!trimmed || !label) return trimmed;
  return trimmed.startsWith(`${label}:`) ? trimmed : `${label}: ${trimmed}`;
}
/** Return the scope line for a card: the pending choice labeled by button, or the saved scope of the choice made. */
function approvalScope(approval, pending) {
  if (allowedWider(approval, pending)) {
    const choice = approval.allowed_for.trim();
    const saved = typeof approval.chat_scope === "string" ? approval.chat_scope.trim() : "";
    if (!saved) return choice;
    // Replace the pending button label ("Allow for this chat:") with the saved decision ("Allowed for this chat:").
    const prefix = (typeof approval.chat_label === "string" && approval.chat_label.trim())
      || (typeof approval.chat_span === "string" && approval.chat_span.trim() ? `Allow for ${approval.chat_span.trim()}` : "");
    if (prefix && saved.startsWith(`${prefix}:`)) return `${choice}:${saved.slice(prefix.length + 1)}`;
    const matched = saved.match(/^Allow for (?:this chat|this message):([\s\S]*)$/);
    if (matched) return `${choice}:${matched[1]}`;
    return saved.startsWith(`${choice}:`) ? saved : `${choice}: ${saved}`;
  }
  const scope = typeof approval.scope === "string" ? approval.scope.trim() : "";
  return pending && approval.can_allow ? labelChoice("Allow once", scope) : scope;
}
// Sentences in a saved note that only describe a one-use decision (approvals_parts.py).
const ONE_USE_NOTE = /\b(?:Allow once|approve (?:future requests|the next call)|runs this call only|asks again)\b/i;
/** Return the card's note, leaving out one-use promises when the saved choice covered a chat or a message. */
function approvalNote(approval, pending) {
  const note = typeof approval.note === "string" ? approval.note.trim() : "";
  if (!note || !allowedWider(approval, pending)) return note;
  const parts = (note.match(/[^.!?]+[.!?]+|[^.!?]+$/g) || [note]).map(part => part.trim()).filter(Boolean);
  return parts.filter(sentence => !ONE_USE_NOTE.test(sentence)).join(" ");
}
/**
 * Show a native permission request as text, with its precise action and scope. While it waits for the owner it is a full
 * card with its answers: Allow once and Deny, and the worker's chat-wide answer when it offers one (its label and meaning
 * come from the worker), with each pending choice labeled by its button. Once answered (or expired) it shrinks to one
 * closed line, such as "Allowed once: ls /homeassistant", that opens to the details of the choice that was made. A tool's
 * own question has a card of its own (renderQuestion).
 */
function renderApproval(approval, taskId, turnId, active) {
  if (approval.kind === "question") return renderQuestion(approval, taskId, turnId, active);
  const pending = active && approval.status === "pending";
  const statuses = { allowed: "Allowed once", denied: "Denied", expired: "Expired", needs_yes: "Needs your yes" };
  // The worker names a chat-wide answer, such as "Allowed for this chat".
  const answered = (approval.status === "allowed" && approval.allowed_for) || statuses[approval.status];
  const status = pending ? "Permission needed" : answered || "Expired";
  const card = approvalCard(approval, pending, status, approvalHeadline(approval));
  card.setAttribute("aria-label", "Permission request");
  card.dataset.approvalId = approval.approval_id; // Names the card apart from its words, which change with the answer.
  // The card holds the waiting answers and the answered details in the same place.
  const body = card;
  if (pending) body.append(textNode("strong", status));
  const plain = approval.confirmation || {};
  for (const [key, label] of [["what", "What changes"], ["where", "Where"], ["effect", "The effect"]]) {
    if (plain[key]) body.append(textNode("p", `${label}: ${plain[key]}`, "permission-plain"));
  }
  if (approval.reason) body.append(textNode("p", `Codex says: ${approval.reason}`));
  body.append(textNode("p", approvalScope(approval, pending), "permission-scope"));
  if (approval.cwd) body.append(textNode("p", `Working folder: ${approval.cwd}`, "permission-folder"));
  if (approval.network) body.append(textNode("p", `Network host: ${approval.network}`));
  if (approval.command) body.append(...cardBox(approval.command, "permission-command"));
  // A tool request: the tool's name and every argument it will send, as the worker recorded them.
  if (approval.tool) body.append(textNode("p", `Tool: ${approval.tool}`, "permission-folder"));
  if (approval.arguments) body.append(...cardBox(approval.arguments, "permission-command"));
  for (const change of approval.changes || []) {
    body.append(textNode("p", `${change.kind}: ${change.path}`, "permission-folder"));
    if (change.move_path) body.append(textNode("p", `Move to: ${change.move_path}`, "permission-folder"));
    body.append(...cardBox(change.diff || "No diff available", "permission-diff"));
  }
  const note = approvalNote(approval, pending);
  if (note) body.append(textNode("p", note, "permission-note"));
  if (pending && approval.can_allow_chat && approval.chat_scope)
    body.append(textNode("p", labelChoice(approval.chat_label, approval.chat_scope), "permission-note"));
  if (pending) {
    const actions = textNode("div", "", "choices");
    actions.setAttribute("role", "group");
    actions.setAttribute("aria-label", "Permission decision");
    const answers = [["allow", "Allow once"], ["deny", "Deny"]];
    if (approval.can_allow_chat && approval.chat_label) answers.push(["allow_chat", approval.chat_label]);
    for (const [decision, label] of answers) {
      const button = pushButton(label, "subtle permission-action",
        () => sendApproval(taskId, turnId, approval.approval_id, decision));
      button.dataset.canAllow = String(decision === "deny" || approval.can_allow);
      button.disabled = state.busy || button.dataset.canAllow === "false";
      actions.append(button);
    }
    card.append(actions);
  }
  return card;
}
/** Reply to the live request, with the values of an answer to a tool's form; true once the worker took it. */
async function sendApproval(taskId, turnId, approvalId, decision, content) {
  if (state.busy || state.id !== taskId) return false;
  let sent = false;
  state.busy = true;
  controls();
  showError(null);
  try {
    await api(`tasks/${encodeURIComponent(taskId)}/approvals/${encodeURIComponent(approvalId)}`, {
      turn_id: turnId, decision, content, // JSON leaves out a content that is undefined.
    });
    sent = true;
  } catch (error) {
    showError(answerError(error));
  } finally {
    // Not forced: a forced redraw scrolls to the end of the chat, away from a card with a partial answer below it.
    await Promise.allSettled([loadList(), fetchSelected()]);
    state.busy = false;
    controls();
  }
  return sent;
}
/** Answer Codex's question with a choice; the turn id lets the worker refuse it when it was answered somewhere else. */
function sendChoice(turnId, index) {
  return sendFromButton({choice: index, turn_id: turnId});
}
/** Send the chat's next message from a button; sent() runs once the worker has it. A draft in the message box stays. */
async function sendFromButton(fields, sent = () => {}) {
  const id = state.id;
  if (!id || state.busy) return;
  state.busy = true;
  controls();
  showError(null);
  try {
    const result = await api(`tasks/${encodeURIComponent(id)}/continue`, {
      // A mode chosen while the chat worked is held on the page only, so the worker does not know it yet.
      permission_mode: selectedPermissionMode(),
      ...fields,
      chat_settings: selectedSettings(),
      // If no chat can start now, the worker holds this message in its queue.
      queue: true,
    });
    sent();
    state.chatSettings.delete(id);
    if (result.status !== "in_queue") noteStarted(result.task_id);
    state.busy = false;
    await selectChat(result.task_id);
    await loadList();
    if (result.status === "in_queue") $("chat-list").scrollTop = 0;
  } catch (error) {
    showError(answerError(error));
    // The question may have been answered elsewhere; show where the chat stands.
    await Promise.allSettled([loadList(), fetchSelected(true)]);
  } finally {
    state.busy = false;
    controls();
  }
}
const LEFT_STEPS_KEY = "codex-left-steps";
const LEFT_STEPS_MAX = 200;
// Also held in memory, for a browser that refuses storage.
let leftSteps = [];
/** Return the ids of the refused steps that this device no longer shows. */
function readLeftSteps() {
  try {
    const saved = JSON.parse(localStorage.getItem(LEFT_STEPS_KEY) || "[]");
    if (Array.isArray(saved)) leftSteps = [...new Set([...saved, ...leftSteps])].slice(-LEFT_STEPS_MAX);
  } catch (_error) { /* Use the ids in memory. */ }
  return leftSteps;
}
/** Stop showing these refused steps on this device, and draw the chat again. */
function leaveSteps(steps) {
  leftSteps = [...new Set([...readLeftSteps(), ...steps.map(step => step.approval_id)])].slice(-LEFT_STEPS_MAX);
  try { localStorage.setItem(LEFT_STEPS_KEY, JSON.stringify(leftSteps)); }
  catch (_error) { /* They return on the next visit. */ }
  state.signature = "";
  renderTask();
}
// The worker cuts a long command, argument or path after 300 characters (STEP_LIMIT in approval_words.py).
const CUT_TEXT = /.{300}…/su;
/** Write the message that asks for a refused step, and say so when the step's words are cut. */
function stepMessage(step) {
  const cut = [step.what, step.where].some(text => CUT_TEXT.test(text || ""));
  return `Do this step now: ${step.what} ${step.where}`
    + (cut ? "\n\nThe text of this step is cut here. The full step is in this chat, in the request that needed a yes." : "");
}
/**
 * Build the card under a scheduled run that ended with steps refused because nobody was there to say yes, or
 * return null. "Do it now" allows nothing: it sends the owner's next message, and that message runs in
 * the mode the chat shows, like any other. "Leave it" hides the card on this device.
 */
function renderStoppedEarly(turn) {
  if (!turn.needs_yes?.length || ["queued", "running"].includes(turn.status)) return null;
  const left = readLeftSteps();
  const steps = turn.needs_yes.filter(step => !left.includes(step.approval_id));
  if (!steps.length) return null;
  const card = textNode("section", "", "permission-card");
  card.setAttribute("aria-label", "This run stopped early");
  card.append(textNode("strong", "This run stopped early"));
  for (const step of steps) {
    card.append(textNode("p", `It wanted this: ${step.what} That needs your yes.`));
    if (step.where) card.append(textNode("p", `Where: ${step.where}`, "permission-plain"));
    if (step.effect) card.append(textNode("p", `The effect: ${step.effect}`, "permission-plain"));
    card.append(textNode("p", "This step was not done."));
    const actions = textNode("div", "", "settings-actions");
    const button = pushButton("Do it now", "choice", () => sendFromButton(
      {message: stepMessage(step), permission_mode: selectedPermissionMode()}, () => leaveSteps([step])));
    button.append(document.createElement("br"), textNode("small", step.what));
    actions.append(button);
    card.append(actions);
  }
  card.append(textNode("p", "The next run still starts on time.", "permission-note"));
  const leave = textNode("div", "", "settings-actions");
  leave.append(pushButton("Leave it", "subtle", () => leaveSteps(steps)));
  card.append(leave);
  return card;
}
/** Show a message that waits in the queue: outlined, so it reads as not sent yet, with controls to edit or remove it. */
function renderQueued(area, taskId, entry) {
  const steerState = entry.steer?.state || "";
  const exchange = textNode("section", "", "exchange queued");
  if (steerState) exchange.dataset.steerState = steerState;
  const label = textNode("p", "", "queued-label");
  const labelText = steerState === "reserved" ? "Delivering to the running turn…"
    : steerState === "unconfirmed" ? "Delivery unconfirmed · held out of auto-send"
      : "In queue · not sent yet";
  label.append(queueIcon(), textNode("span", labelText));
  exchange.append(label);
  markCorrection(exchange, entry);
  const sent = messageAttachments(entry.prompt_attachments);
  if (sent.length) {
    const images = renderAttachments(taskId, sent, "Image attached to your queued message", "attachments user-attachments");
    // A loading image pushes the edit and remove buttons down; keep them in view.
    for (const img of images.querySelectorAll("img"))
      img.addEventListener("load", () => {
        if (area.scrollHeight - area.scrollTop - area.clientHeight < img.height + 100) area.scrollTop = area.scrollHeight;
      });
    exchange.append(images);
  }
  const edit = state.edit?.id === entry.queue_id ? state.edit : null;
  const actions = textNode("div", "", "queued-actions");
  exchange.append(actions);
  area.append(exchange);
  const button = (text, className, onclick) => {
    const node = pushButton(text, className, onclick);
    node.disabled = Boolean(edit?.saving);
    if (edit?.saving) node.title = "Wait for the edit to save.";
    actions.append(node);
    return node;
  };
  if (edit) {
    const input = textNode("textarea", "", "queued-edit");
    Object.assign(input, {id: "queued-edit", rows: 2, value: edit.text, readOnly: Boolean(edit.saving)});
    input.setAttribute("aria-label", "Edit queued message");
    const resize = () => {
      input.style.height = "auto";
      input.style.height = Math.min(320, input.scrollHeight + 2) + "px";
    };
    input.addEventListener("input", () => {
      edit.text = input.value;
      updateSave();
      resize();
    });
    input.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        cancelEdit();
      } else if (enterSends(event)) {
        event.preventDefault();
        saveEdit();
      }
    });
    exchange.insertBefore(input, actions);
    button("Cancel", "subtle", cancelEdit);
    const save = button("Save", "", saveEdit);
    save.id = "queued-save";
    const help = textNode("span", "", "queued-note");
    help.id = "queued-edit-help";
    save.setAttribute("aria-describedby", help.id);
    actions.append(help);
    const updateSave = () => {
      help.textContent = edit.saving ? "Wait for the edit to save." : input.value.trim() ? "" : "Type text to save this edit.";
      save.disabled = Boolean(help.textContent);
      help.hidden = !save.disabled;
    };
    updateSave();
    // Set the caret before the user can select or replace the text.
    resize();
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
  } else {
    // A message with only files has no bubble: its pictures and file names above say what waits.
    if (entry.message) exchange.insertBefore(renderMarkdown(entry.message, "message user queued"), actions);
    const noteText = steerState === "reserved" ? "Waiting for Codex to confirm delivery."
      : steerState === "unconfirmed" ? "Out of auto-send until resolved. Remove it or move it to the message box."
        : queueNote();
    const note = textNode("span", noteText, "queued-note");
    note.id = "queued-note";
    actions.append(note);
    if (steerState === "unconfirmed") {
      button("Move to box", "subtle", () => moveUnconfirmedToBox(entry)).id = "queued-move-box";
      button("Remove", "subtle danger", () => removeQueued(entry)).id = "queued-remove";
    } else if (steerState !== "reserved") {
      if (state.task.status === "running") {
        const send = button("Send now", "subtle", () => steerQueued(taskId, entry));
        send.id = "queued-steer";
        send.dataset.queueId = entry.queue_id;
        send.setAttribute("aria-describedby", "queued-steer-help");
        const help = textNode("span", "", "queued-note");
        help.id = "queued-steer-help";
        actions.append(help);
      }
      button("Edit", "subtle", () => startEdit(entry)).id = "queued-edit-button";
      button("Remove", "subtle danger", () => removeQueued(entry)).id = "queued-remove";
    }
  }
}
async function moveUnconfirmedToBox(entry) {
  if (removing) return;
  const text = String(entry.message || "");
  removing = true;
  showError(null);
  try {
    await api(`queue/${encodeURIComponent(entry.queue_id)}`, undefined, "DELETE");
    if (text) returnMessage(entry.task_id, text);
  } catch (error) {
    showError(error);
  }
  await reloadQueue();
  removing = false;
}
/** Refresh the open chat and the list after the queue changed. */
async function reloadQueue() {
  // The list first: fetchSelected reads state.queue to choose the waiting message it shows.
  await Promise.allSettled([loadList()]);
  await Promise.allSettled([fetchSelected(true)]);
}
let removing = false;
/** Take a waiting message out of the queue; a chat that never started goes with it. */
async function removeQueued(entry) {
  if (removing) return;
  removing = true;
  const id = state.id;
  showError(null);
  try {
    await api(`queue/${encodeURIComponent(entry.queue_id)}`, undefined, "DELETE");
    if (state.id === id && state.task?.status === "in_queue") await selectChat(null);
  } catch (error) {
    showError(error);
  }
  await reloadQueue();
  removing = false;
}
