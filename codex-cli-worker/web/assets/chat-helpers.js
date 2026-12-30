"use strict";
// The Helpers group of the chat page: one group per exchange above its activity or "Worked for" line, with one row
// per helper (a Codex sub-agent) that the exchange started. chat-activity.js is the lifecycle: it seeds the group
// from the task read, merges the full snapshot of each activity read, keeps polling while a child runs or stops,
// and calls redrawHelpers() when a held selection ends. This file holds the rows, the fold, the clocks and the
// Stop of one child. renderTask's signature tracks the saved turns and holds no runtime snapshot, so the helper-only
// changes are applied inside the mounted groups by redrawHelpers(), not by a redraw of the chat.

// The statuses that keep a child (and its group) running; the others count as finished.
const HELPER_ACTIVE = new Set(["Running", "Stopping"]);
// Rising number of the page for ordering reads that can carry helpers (task GET, activity GET, helper Stop).
let helperReadSeq = 0;
// The page's own rows, by chat. The worker's snapshot is the full set each read carries; nothing else is kept.
state.helperSnapshots = new Map(); // chat id -> the full snapshot last applied
state.helperApplied = new Map(); // chat id -> page counter when the last applied snapshot came in
state.helperClocks = new Map(); // "<chat>/<turn>/<child>" -> {startedAt} for a running child, {frozen} for an ended one
state.helperPending = new Map(); // "<chat>/<turn>/<child>" -> {revision, read} for the request being stopped
state.helperFailures = new Map(); // "<chat>/<turn>/<child>" -> {revision, text, retryable} of a stop that did not go through
state.helperFolds = new Map(); // "<chat>/<turn>" -> the owner's open choice, kept across the redraws in between
state.helperActive = new Map(); // "<chat>/<turn>" -> whether a child ran at the last fill, for the reopen

/** Take the next rising number of the page before a read that can carry helpers goes out. */
function nextHelperRead() {
  return ++helperReadSeq;
}

/** Return the helper snapshot of one payload: its revision and its rows keyed by originating turn id. */
function helperSnapshotOf(data) {
  const turns = data && typeof data === "object" && data.turns && typeof data.turns === "object" ? data.turns : {};
  return {revision: typeof data?.revision === "number" ? data.revision : 0, turns};
}
/** Return the rows of one originating turn of one chat's last snapshot, or an empty list. */
function helperRows(id, turnId) {
  const rows = state.helperSnapshots.get(id)?.turns[turnId];
  return Array.isArray(rows) ? rows : [];
}
/** Whether any helper of the open chat runs or stops now, so the activity reads go on beside the parent's flag. */
function helperActive() {
  const chat = state.helperSnapshots.get(state.id);
  return Boolean(chat && Object.entries(chat.turns).some(([turnId, rows]) =>
    rows.some(row => HELPER_ACTIVE.has(helperStatus(row, helperRowKey(state.id, turnId, row))))));
}
function helperRowKey(id, turnId, row) {
  return JSON.stringify([id, turnId, row.child_id]);
}
function helperStatus(row, key) {
  const pending = state.helperPending.get(key);
  return HELPER_ACTIVE.has(row.status) && pending !== undefined && pending.revision === row.revision
    ? "Stopping" : row.status;
}
/**
 * Merge one full snapshot into the page's rows for one chat, under the chat-switch generation the caller already
 * checked. Each caller passes the rising page number taken before its request went out (nextHelperRead). A snapshot
 * older than the last one applied is left out, except an empty snapshot of revision 0 whose request went out after
 * the currently applied answer came in (a worker restart); an earlier empty read is a late answer and is left out.
 * A change with zero new steps still lands, because the snapshot is the whole set. The clock of a running child
 * starts from the snapshot's elapsed time, kept unless it is clearly off, and an ended child keeps its final time.
 * The draw waits for a held selection (holdDrawing); drawHeld() applies the latest snapshot when the hold ends.
 */
function applyHelperSnapshot(id, data, read) {
  if (!id) return false;
  const snapshot = helperSnapshotOf(data);
  const seen = state.helperSnapshots.get(id)?.revision ?? -1;
  const applied = state.helperApplied.get(id) ?? 0;
  const afterApplied = typeof read === "number" && read > applied;
  // Revision 0 with no rows is a restarted worker only if its request went out after the answer applied now came in;
  // an earlier request is a late answer and is left out.
  const reset = snapshot.revision === 0 && !Object.keys(snapshot.turns).length && afterApplied;
  if (snapshot.revision < seen && !reset) return false;
  if (snapshot.revision === seen && typeof read === "number" && !afterApplied) return false;
  state.helperSnapshots.set(id, snapshot);
  state.helperApplied.set(id, nextHelperRead());
  if (reset) {
    for (const map of [state.helperClocks, state.helperFailures, state.helperPending])
      for (const key of map.keys()) if (JSON.parse(key)[0] === id) map.delete(key);
  }
  for (const [turnId, rows] of Object.entries(snapshot.turns)) {
    for (const row of Array.isArray(rows) ? rows : []) {
      const key = helperRowKey(id, turnId, row);
      let clock = state.helperClocks.get(key);
      if (!clock || clock.revision !== row.revision) clock = {revision: row.revision};
      // A concurrent interrupt can fail between polls, without this page ever seeing Stopping.
      if (row.status === "Stopping" || (row.stop_error && !state.helperFailures.get(key)?.hadError))
        state.helperFailures.delete(key);
      if (HELPER_ACTIVE.has(row.status)) {
        const startedAt = Date.now() - (Number(row.elapsed_ms) || 0);
        if (clock.frozen !== undefined || clock.startedAt === undefined || Math.abs(startedAt - clock.startedAt) > 1500)
          clock.startedAt = startedAt;
        delete clock.frozen;
      } else {
        clock.frozen = Number(row.elapsed_ms) || 0; // The final duration of the run that ended.
      }
      state.helperClocks.set(key, clock);
    }
  }
  if (!holdDrawing()) redrawHelpers();
  return true;
}
/** Reset runtime reads when opening a chat, preserving the owner's fold choices. */
function forgetHelpers(id) {
  state.helperSnapshots.delete(id);
  state.helperApplied.delete(id);
  for (const map of [state.helperClocks, state.helperFailures, state.helperPending])
    for (const key of map.keys()) if (JSON.parse(key)[0] === id) map.delete(key);
}
/** The state words of one row: its status, and how long it has run or ran, from the row's own clock. */
function helperStateText(id, turnId, row, status) {
  const clock = state.helperClocks.get(helperRowKey(id, turnId, row));
  let duration = "";
  if (typeof clock?.frozen === "number") duration = elapsedLabel(clock.frozen);
  else if (clock?.startedAt !== undefined) duration = elapsedLabel(Date.now() - clock.startedAt);
  return duration ? `${status} · ${duration}` : status;
}
/** Update the running children's clocks each second, on their own and beside the parent's; a held selection waits. */
function tickHelpers() {
  const id = state.id;
  if (!id || !state.helperSnapshots.has(id) || holdDrawing()) return;
  for (const mount of document.querySelectorAll(".helper-mount")) {
    for (const row of helperRows(id, mount.dataset.turn)) {
      if (!HELPER_ACTIVE.has(row.status)) continue;
      const node = mount.querySelector(`[data-child="${CSS.escape(row.child_id)}"] .helper-state`);
      if (!node) continue;
      const text = helperStateText(id, mount.dataset.turn, row, helperStatus(row, helperRowKey(id, mount.dataset.turn, row)));
      if (node.textContent !== text) node.textContent = text;
    }
  }
}
/**
 * Stop one running helper. While the request is under way the row shows Stopping with the action disabled, and a
 * second press adds nothing. The full snapshot of the reply is merged. A failure shows under the row; the press may
 * be made again only when the worker says a retry may work. A chat that was left while the request ran drops it.
 */
async function stopHelper(id, turnId, row) {
  const key = helperRowKey(id, turnId, row);
  if (helperStatus(row, key) !== "Running" || !row.addressable) return;
  const helperRead = nextHelperRead();
  state.helperPending.set(key, {revision: row.revision, read: helperRead});
  state.helperFailures.delete(key);
  redrawHelpers();
  ensureActivity();
  let failure, snapshot;
  try {
    const response = await pageFetch(`tasks/${encodeURIComponent(id)}/helpers/${encodeURIComponent(row.child_id)}/stop`, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({revision: row.revision}),
    });
    const data = await response.json().catch(() => null);
    snapshot = data?.helpers;
    if (!response.ok || !data?.ok)
      // A reply with no JSON is not the worker's word (a proxy's error page): a retry is safe, as after a lost request.
      failure = {text: data?.error || `The worker returned HTTP ${response.status}.`, retryable: data ? Boolean(data.retryable) : true};
  } catch (error) {
    failure = {text: String(error?.message || error), retryable: true};
  }
  // A chat that was left drops the reply, and one opened again has forgotten the press (forgetHelpers). A message
  // queued in the open chat raises state.generation too, so that number alone must not leave the row at Stopping.
  if (id !== state.id || state.helperPending.get(key)?.read !== helperRead) return;
  state.helperPending.delete(key);
  if (failure) state.helperFailures.set(key, {...failure, revision: row.revision, hadError: Boolean(row.stop_error)});
  if (!snapshot || !applyHelperSnapshot(id, snapshot, helperRead)) {
    if (!holdDrawing()) redrawHelpers();
  }
  ensureActivity();
}
/** Build one helper row: the task as text, its state and duration, and Stop while its turn runs. */
function helperRow(id, turnId, row) {
  const line = textNode("div", "", "helper-row");
  line.dataset.child = row.child_id;
  const key = helperRowKey(id, turnId, row);
  const status = helperStatus(row, key);
  const localFailure = state.helperFailures.get(key);
  const failure = status === "Running" && (localFailure?.revision === row.revision && (!row.stop_error || localFailure.hadError)
    ? localFailure : row.stop_error && {text: row.stop_error.error, retryable: row.stop_error.retryable});
  line.append(textNode("span", row.label || row.child_id, "helper-task"));
  line.append(textNode("span", helperStateText(id, turnId, row, status), "helper-state"));
  if (row.addressable && HELPER_ACTIVE.has(status)) {
    const stop = pushButton("Stop", "helper-stop", () => {
      const current = helperRows(id, turnId).find(item => item.child_id === row.child_id);
      // A selection may still show the previous run. Never transfer its press to a new one.
      if (!current || current.revision !== row.revision || current.status !== "Running" || !current.addressable)
        return redrawHelpers();
      if (!failure || failure.retryable) stopHelper(id, turnId, current);
    });
    stop.dataset.revision = String(row.revision); // Replace the handler even if the new run looks identical.
    stop.dataset.control = row.child_id;
    stop.disabled = status === "Stopping" || Boolean(failure && !failure.retryable);
    line.append(stop);
  }
  if (failure) {
    const error = textNode("span", failure.text, "helper-error");
    error.setAttribute("role", "status");
    line.append(error);
  }
  return line;
}
/**
 * Fill one mount with the group of its exchange, or hide it when the snapshot holds no rows for it: an empty group
 * is left out. The group stays open while a child runs or stops, with the running and finished counts; when the last
 * child ends it folds once, by default, to the total and stopped counts. The owner's choice is kept across the
 * redraws in between, and a child that runs again reopens it.
 */
function fillHelperMount(mount) {
  const turnId = mount.dataset.turn;
  const id = state.id;
  const rows = id && state.helperSnapshots.has(id) ? helperRows(id, turnId) : [];
  if (!rows.length) {
    if (id) state.helperActive.delete(JSON.stringify([id, turnId]));
    mount.hidden = true;
    mount.replaceChildren();
    return;
  }
  const running = rows.filter(row => HELPER_ACTIVE.has(helperStatus(row, helperRowKey(id, turnId, row)))).length;
  const finished = rows.length - running;
  const stopped = rows.filter(row => row.status === "Stopped").length;
  const key = JSON.stringify([id, turnId]);
  if (running && !state.helperActive.get(key)) state.helperFolds.delete(key); // A child runs again: reopen.
  state.helperActive.set(key, running > 0);
  const open = running > 0 || (state.helperFolds.get(key) ?? false);
  const group = textNode("div", "", running ? "helper-group is-running" : "helper-group is-done");
  const fold = pushButton("", "helper-fold", () => {
    if (running) return;
    state.helperFolds.set(key, !open);
    redrawHelpers(false);
  });
  fold.dataset.control = "fold";
  fold.setAttribute("aria-disabled", String(running > 0));
  fold.setAttribute("aria-expanded", String(open));
  fold.setAttribute("aria-label", `Helpers: ${running ? `${running} running, ${finished} finished` : `${rows.length} total, ${stopped} stopped`}`);
  fold.append(textNode("span", open ? "▾" : "▸", "helper-chevron"));
  if (running) fold.append(textNode("span", "Helpers"));
  fold.append(textNode("span", running
    ? `${running} running · ${finished} finished`
    : `${rows.length} helpers · ${stopped} stopped`, "helper-summary"));
  const list = textNode("div", "", "helper-rows");
  list.hidden = !open;
  for (const row of rows) list.append(helperRow(id, turnId, row));
  group.append(fold, list);
  mount.hidden = false;
  if (!group.isEqualNode(mount.firstChild)) mount.replaceChildren(group);
}
function captureHelperFocus() {
  const focused = document.activeElement;
  const mount = focused?.closest(".helper-mount");
  if (mount) return {turn: mount.dataset.turn, control: focused.dataset.control};
}
function restoreHelperFocus(focus) {
  if (!focus?.control) return;
  const mount = $("messages").querySelector(`.helper-mount[data-turn="${CSS.escape(focus.turn)}"]`);
  const control = mount?.querySelector(`[data-control="${CSS.escape(focus.control)}"]:not(:disabled)`);
  (control || mount?.querySelector(".helper-fold"))?.focus({preventScroll: true});
}
/**
 * Update the mounted groups without redrawing the surrounding exchange. A user near the end of the chat is kept at
 * the end when the groups grow; any other redraw leaves the scroll alone, because one comes with every activity
 * read. Pass follow = false for the user's own press on the fold, which must stay under the pointer.
 */
function redrawHelpers(follow = true) {
  const area = $("messages");
  const {scrollTop, scrollHeight} = area;
  const nearBottom = scrollHeight - scrollTop - area.clientHeight < 100;
  const focus = captureHelperFocus();
  for (const mount of area.querySelectorAll(".helper-mount")) fillHelperMount(mount);
  restoreHelperFocus(focus);
  area.scrollTop = follow && nearBottom && area.scrollHeight > scrollHeight ? area.scrollHeight : scrollTop;
}
/** Build the mount of one exchange's helper group, above its activity or "Worked for" line. */
function helperMount(turnId) {
  const mount = textNode("div", "", "helper-mount");
  mount.dataset.turn = turnId;
  fillHelperMount(mount);
  return mount;
}
