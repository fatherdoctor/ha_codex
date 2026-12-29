"use strict";
// The Helpers group of the chat page: one group per exchange above its activity or "Worked for" line, with one row
// per helper (a Codex sub-agent) that the exchange started. chat-activity.js is the lifecycle: it seeds the group
// from the task read, merges the full snapshot of each activity read, keeps polling while a child runs or stops,
// and calls redrawHelpers() when a held selection ends. This file holds the rows, the fold, the clocks and the
// Stop of one child. renderTask's signature tracks the saved turns and holds no runtime snapshot, so the helper-only
// changes are applied inside the mounted groups by redrawHelpers(), not by a redraw of the chat.

// The statuses that keep a child (and its group) running; the others count as finished.
const HELPER_ACTIVE = new Set(["Running", "Stopping"]);
// The page's own rows, by chat. The worker's snapshot is the full set each read carries; nothing else is kept.
state.helperSnapshots = new Map(); // chat id -> the full snapshot last applied
state.helperRevisions = new Map(); // chat id -> the last snapshot revision applied, so an older one is left out
state.helperClocks = new Map(); // "<chat>/<turn>/<child>" -> {startedAt} for a running child, {frozen} for an ended one
state.helperPending = new Set(); // "<chat>/<child>" while one stop request is under way
state.helperFailures = new Map(); // "<chat>/<child>" -> {text, retryable} of a stop that did not go through
state.helperFolds = new Map(); // "<chat>/<turn>" -> the owner's open choice, kept across the redraws in between
state.helperActive = new Map(); // "<chat>/<turn>" -> whether a child ran at the last fill, for the reopen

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
  const chat = state.id && state.helperSnapshots.get(state.id);
  return Boolean(chat && Object.values(chat.turns)
    .some(rows => (Array.isArray(rows) ? rows : []).some(row => HELPER_ACTIVE.has(row.status))));
}
/** The status words one row shows now: "Stopping" while its own stop request waits. */
function helperStatus(row, id) {
  return state.helperPending.has(`${id}/${row.child_id}`) ? "Stopping" : row.status;
}
/**
 * Merge one full snapshot into the page's rows for one chat, under the chat-switch generation the caller already
 * checked. A snapshot older than the last one applied is left out; a change with zero new steps still lands, because
 * the snapshot is the whole set. The clock of a running child starts from the snapshot's elapsed time, kept unless
 * it is clearly off, and an ended child keeps its final time. The draw waits for a held selection (holdDrawing);
 * drawHeld() applies the latest snapshot when the hold ends.
 */
function applyHelperSnapshot(id, data) {
  if (!id) return false;
  const snapshot = helperSnapshotOf(data);
  const seen = state.helperRevisions.get(id) ?? -1;
  if (snapshot.revision < seen) return false;
  state.helperRevisions.set(id, snapshot.revision);
  state.helperSnapshots.set(id, snapshot);
  for (const [turnId, rows] of Object.entries(snapshot.turns)) {
    for (const row of Array.isArray(rows) ? rows : []) {
      const key = `${id}/${turnId}/${row.child_id}`;
      const clock = state.helperClocks.get(key) || {};
      if (HELPER_ACTIVE.has(row.status)) {
        const startedAt = Date.now() - (Number(row.elapsed_ms) || 0);
        if (clock.startedAt === undefined || Math.abs(startedAt - clock.startedAt) > 1500) clock.startedAt = startedAt;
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
/** Forget one chat's snapshots, clocks, presses and fold choices, as a chat that is opened again starts fresh. */
function forgetHelpers(id) {
  state.helperSnapshots.delete(id);
  state.helperRevisions.delete(id);
  for (const map of [state.helperClocks, state.helperFolds, state.helperActive, state.helperFailures])
    for (const key of [...map.keys()]) if (key.startsWith(`${id}/`)) map.delete(key);
  for (const key of [...state.helperPending]) if (key.startsWith(`${id}/`)) state.helperPending.delete(key);
}
/** The state words of one row: its status, and how long it has run or ran, from the row's own clock. */
function helperStateText(id, turnId, row, status) {
  const clock = state.helperClocks.get(`${id}/${turnId}/${row.child_id}`);
  let duration = "";
  if (typeof clock?.frozen === "number") duration = elapsedLabel(clock.frozen);
  else if (clock?.startedAt !== undefined) duration = elapsedLabel(Date.now() - clock.startedAt);
  return duration ? `${status} · ${duration}` : status;
}
/** Update the running children's clocks each second, on their own and beside the parent's; a held selection waits. */
function tickHelpers() {
  const id = state.id;
  if (!id || !state.helperSnapshots.has(id)) return;
  for (const mount of document.querySelectorAll(".helper-mount")) {
    for (const row of helperRows(id, mount.dataset.turn)) {
      if (!HELPER_ACTIVE.has(row.status)) continue;
      const node = mount.querySelector(`[data-child="${CSS.escape(row.child_id)}"] .helper-state`);
      if (!node) continue;
      const text = helperStateText(id, mount.dataset.turn, row, helperStatus(row, id));
      if (node.textContent !== text && (textHold.over || !textSelected(node))) node.textContent = text;
    }
  }
}
/**
 * Stop one running helper. While the request is under way the row shows Stopping with the action disabled, and a
 * second press adds nothing. The full snapshot of the reply is merged. A failure shows under the row; the press may
 * be made again only when the worker says a retry may work. A chat that was left while the request ran drops it.
 */
async function stopHelper(id, row) {
  const key = `${id}/${row.child_id}`;
  if (state.helperPending.has(key)) return;
  state.helperPending.add(key);
  state.helperFailures.delete(key);
  redrawHelpers();
  let failure = null;
  try {
    // A plain fetch, so a 409 with its body (which says whether a retry may work) is read as it stands.
    const response = await fetch(`tasks/${encodeURIComponent(id)}/helpers/${encodeURIComponent(row.child_id)}/stop`, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({revision: row.revision}),
    });
    const data = await response.json().catch(() => null);
    if (!response.ok || !data?.ok)
      failure = {text: data?.error || `The worker returned HTTP ${response.status}.`, retryable: Boolean(data?.retryable)};
    else if (id === state.id) applyHelperSnapshot(id, data.helpers);
  } catch (error) {
    failure = {text: String(error?.message || error), retryable: false};
  } finally {
    state.helperPending.delete(key);
  }
  if (id !== state.id) return; // The chat was left: the reply belongs to no group on the page.
  if (failure) state.helperFailures.set(key, failure);
  redrawHelpers();
}
/** Build one helper row: the task as text, its state and duration, and Stop while its turn runs. */
function helperRow(id, turnId, row) {
  const line = textNode("div", "", "helper-row");
  line.dataset.child = row.child_id;
  const key = `${id}/${row.child_id}`;
  // The worker's own word that a retry may work comes first; a press of this page that did not go through stands
  // behind it, with its own word for the row.
  const failure = (row.stop_error?.retryable ? {text: row.stop_error.error, retryable: true} : null) ||
    state.helperFailures.get(key) || null;
  line.append(textNode("span", row.label || row.child_id, "helper-task"));
  line.append(textNode("span", helperStateText(id, turnId, row, helperStatus(row, id)), "helper-state"));
  if (failure) line.append(textNode("span", failure.text, "helper-error"));
  if (row.addressable && HELPER_ACTIVE.has(helperStatus(row, id))) {
    const stop = pushButton("Stop", "helper-stop", () => {
      // The press stops the row of the latest snapshot, not the one this draw began with, so its revision stands.
      const current = helperRows(id, turnId).find(item => item.child_id === row.child_id);
      if (current) stopHelper(id, current);
    });
    stop.dataset.control = row.child_id;
    // Off while this page's own press waits, while the worker shows the run as Stopping (a second press would be
    // refused), and after a failure that does not say a retry may work.
    stop.disabled = state.helperPending.has(key) || row.status === "Stopping" ||
      (state.helperFailures.has(key) && !failure?.retryable);
    line.append(stop);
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
    mount.hidden = true;
    mount.replaceChildren();
    return;
  }
  const running = rows.filter(row => HELPER_ACTIVE.has(row.status)).length;
  const finished = rows.length - running;
  const stopped = rows.filter(row => row.status === "Stopped").length;
  const key = `${id}/${turnId}`;
  if (running && !state.helperActive.get(key)) state.helperFolds.delete(key); // A child runs again: reopen.
  state.helperActive.set(key, running > 0);
  const open = state.helperFolds.get(key) ?? running > 0;
  const group = textNode("div", "", running ? "helper-group is-running" : "helper-group is-done");
  const fold = pushButton("", "helper-fold", () => {
    state.helperFolds.set(key, !open);
    redrawHelpers();
  });
  fold.dataset.control = "fold";
  fold.setAttribute("aria-expanded", String(open));
  fold.setAttribute("aria-label", "Helpers");
  fold.append(textNode("span", open ? "▾" : "▸", "helper-chevron"),
    textNode("span", running
      ? `${running} running · ${finished} finished`
      : `${rows.length} helpers · ${stopped} stopped`, "helper-summary"));
  const list = textNode("div", "", "helper-rows");
  list.hidden = !open;
  for (const row of rows) list.append(helperRow(id, turnId, row));
  group.append(fold, list);
  mount.hidden = false;
  mount.replaceChildren(group);
}
/** Redraw every mounted helper group on the page, keeping a control of one that has the focus. */
function redrawHelpers() {
  const focused = document.activeElement;
  const keep = focused?.closest?.(".helper-mount") ? focused.dataset.control : null;
  for (const mount of document.querySelectorAll(".helper-mount")) fillHelperMount(mount);
  if (keep) document.querySelector(`.helper-mount [data-control="${CSS.escape(keep)}"]`)?.focus({preventScroll: true});
}
/** Build the mount of one exchange's helper group, above its activity or "Worked for" line. */
function helperMount(turnId) {
  const mount = textNode("div", "", "helper-mount");
  mount.dataset.turn = turnId;
  fillHelperMount(mount);
  return mount;
}
