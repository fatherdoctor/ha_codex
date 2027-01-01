"use strict";
/** Production controls for the Quiet Studio layout. No sample account data. */
const permissionNames = {default: "Ask for approval", "auto-review": "Approve for me", "read-only": "Read only", "full-access": "Full access"};
function updateStudio() {
  document.body.dataset.newChat = String(!state.id);
  const hour = new Date().getHours();
  const greeting = $("greeting");
  if (greeting) greeting.textContent = hour < 12 ? "Good morning" : hour < 18 ? "Nice to see you again" : "Good evening";
  $("phone-title").textContent = state.task?.title || "New chat";
  const mode = selectedPermissionMode();
  const waitingForDefaults = state.id === null && defaultsNeedRead;
  const permissionLabel = waitingForDefaults ? "Permission mode unavailable" : permissionNames[mode];
  $("permission-label").textContent = permissionLabel;
  $("permission-button").setAttribute('aria-label', permissionLabel);
  $("permission-button").title = permissionLabel;
  $("permission-button").classList.toggle("full-access", !waitingForDefaults && mode === "full-access");
  $("permission-button").disabled = waitingForDefaults || state.busy || state.loading || state.settingsBusy ||
    Boolean(state.task && ["queued", "running"].includes(state.task.status)) || Boolean(state.task?.queued_message);
  for (const choice of document.querySelectorAll("[data-mode]"))
    choice.setAttribute("aria-pressed", String(!waitingForDefaults && choice.dataset.mode === mode));
}
document.addEventListener("chat-view", updateStudio);

for (const button of document.querySelectorAll("[data-close]"))
  button.onclick = () => $(button.dataset.close).close();
$("phone-history").onclick = () => sidebar(true);
/**
 * Put the permissions pop-up directly above its button, inside the visible part of the page. On a phone
 * studio.css makes it a sheet at the bottom edge, so it gets no place here.
 */
function placePermissions() {
  const popup = $("permissions-dialog");
  popup.removeAttribute("style");
  if (matchMedia("(max-width:700px)").matches) return;
  const rect = $("permission-button").getBoundingClientRect();
  const width = Math.min(430, innerWidth - 16);
  popup.style.width = `${width}px`;
  popup.style.left = `${Math.max(8, Math.min(rect.left, innerWidth - width - 8))}px`;
  popup.style.bottom = `${Math.max(8, innerHeight - rect.top + 8)}px`;
  popup.style.maxHeight = `${Math.max(120, rect.top - 16)}px`;
}
$("permission-button").onclick = () => {
  if ($("permissions-dialog").open) {
    $("permissions-dialog").close();
    return;
  }
  $("permission-result").textContent = "";
  // One menu at a time: the model and reasoning picker closes (chat-compose.js).
  closePicker();
  updateStudio();
  placePermissions();
  $("permissions-dialog").show();
  renderSheetScrim();
};
$("permissions-dialog").addEventListener("close", renderSheetScrim);
$("sheet-scrim").addEventListener("click", () => {
  if (!$("permissions-dialog").open) return;
  $("permissions-dialog").close();
  $("permission-button").focus();
});
// The page gets another size with the window and when a keyboard opens or closes (keyboard.js).
new ResizeObserver(placePermissions).observe(document.querySelector(".app"));
for (const button of document.querySelectorAll("[data-mode]")) {
  button.onclick = async () => {
    if (state.settingsBusy) return;
    state.settingsBusy = true;
    for (const choice of document.querySelectorAll('[data-mode]')) choice.disabled = true;
    controls();
    const id = state.id;
    const previous = state.permissionModes.get(id);
    try {
      let mode = button.dataset.mode;
      let warning;
      if (id) {
        // Only the mode: the worker keeps each choice it gets for new chats, and this chat's model was not picked now.
        const data = await api(`tasks/${encodeURIComponent(id)}/settings`, { permission_mode: mode });
        mode = data.permission_mode;
        warning = data.warning;
        if (id === state.id && state.task) state.task.permission_mode = mode;
        state.permissionModes.set(id, mode);
        // The worker keeps the pick for new chats too.
        await readOptionsAfterSave();
      } else {
        // The button shows the pick while it is sent, and the earlier mode again if sending fails.
        state.permissionModes.set(id, mode);
        updateStudio();
        await keepNewChatMode(mode);
      }
      $("permissions-dialog").close();
      showError(warning);
      updateStudio();
    } catch (error) {
      if (previous) state.permissionModes.set(id, previous);
      else state.permissionModes.delete(id);
      $("permission-result").textContent = error.message;
    }
    finally {
      state.settingsBusy = false;
      // Full access stays unavailable while the owner's switch is off (full_access.js keeps the flag).
      for (const choice of document.querySelectorAll('[data-mode]'))
        choice.disabled = choice.dataset.mode === "full-access" && document.body.dataset.fullAccess !== "on";
      controls();
    }
  };
}
$("upload-photo").onclick = () => { $("plus-menu").hidden = true; $("file-input").click(); };
$("upload-document").onclick = () => { $("plus-menu").hidden = true; $("document-input").click(); };
$("document-input").onchange = async event => {
  const input = event.target;
  const files = [...input.files];
  for (const file of files) file.documentUpload = true;
  await acceptFiles(files);
  input.value = "";
};
document.addEventListener("pointerdown", event => {
  if (!$("plus-menu").contains(event.target) && !$("attach").contains(event.target)) $("plus-menu").hidden = true;
});
document.addEventListener("keydown", event => {
  if (event.key === "Escape") $("plus-menu").hidden = true;
  // The permissions pop-up is not modal, so the browser does not close it on Escape.
  if (event.key === "Escape" && $("permissions-dialog").open) {
    $("permissions-dialog").close();
    $("permission-button").focus();
  }
});
// The permissions pop-up closes on a press outside it (its button toggles it, and the dark layer closes it on a click).
document.addEventListener("pointerdown", event => {
  const popup = $("permissions-dialog");
  if (!popup.open || event.target === $("sheet-scrim")) return;
  if (popup.contains(event.target) || $("permission-button").contains(event.target)) return;
  popup.close();
  refocusAfterPress(event, $("permission-button"));
});

/** Dialogs where the person typed or changed a field since they opened; an outside click must not throw that away. */
const dirtyDialogs = new WeakSet();
for (const type of ["input", "change"])
  document.addEventListener(type, event => {
    if (event.isTrusted) event.target.closest?.("dialog") && dirtyDialogs.add(event.target.closest("dialog"));
  }, true);
document.addEventListener("close", event => dirtyDialogs.delete(event.target), true);
const dialogHasInput = dialog => dirtyDialogs.has(dialog);
// A click or tap on the dim area behind a modal dialog closes it, like Escape. A dialog whose fields were
// changed stays open, so nothing typed is lost. A press that starts inside the dialog (a text selection
// that ends outside it) never closes it.
let dialogPressStart = null;
document.addEventListener("pointerdown", event => {
  dialogPressStart = event.target;
}, true);
document.addEventListener("click", event => {
  const dialog = event.target;
  if (!(dialog instanceof HTMLDialogElement) || !dialog.open || dialog.id === "permissions-dialog") return;
  if (dialogPressStart !== dialog) return;
  const box = dialog.getBoundingClientRect();
  const inside = event.clientX >= box.left && event.clientX <= box.right && event.clientY >= box.top && event.clientY <= box.bottom;
  if (inside || dialogHasInput(dialog)) return;
  if (dialog.dispatchEvent(new Event("cancel", {cancelable: true}))) dialog.close();
});

// Keep code/QR and the remote actions on a separate page, not inside Settings.
$("connection-content").append($("remote-control-section"));
const retryConnection = textNode("button", "Retry connection", "subtle");
retryConnection.type = "button";
retryConnection.hidden = true;
retryConnection.onclick = async () => {
  retryConnection.disabled = true;
  try {
    // The worker's start ends an earlier host itself, and it keeps the owner's choice on.
    const data = await api("remote-control/start", {});
    renderRemoteControl(data.remote_control);
    $("connection-result").textContent = "";
  } catch (error) { $("connection-result").textContent = error.message; }
  finally { retryConnection.disabled = false; }
};
$("connection-content").append(retryConnection);
let connectionTimer;
function connectionLabel(rc) {
  if (!rc.enabled && !remoteStopFailed(rc)) return {state: "off", text: "Off"};
  if (rc.state === "starting") return {state: "starting", text: "Starting"};
  if (["ready", "pairing"].includes(rc.state))
    return {state: "ready", text: `Ready as ${rc.machine_name || rc.configured_name || "Home Assistant"}`};
  if (rc.state === "reconnecting") return {state: "reconnecting", text: "Reconnecting"};
  return {state: "error", text: rc.message || "Connection error"};
}
/** The Remote row's dot and words. */
function remoteFootRow(rc, label) {
  if (label.state === "ready") return ["ready", "Ready"];
  if (label.state === "reconnecting") return ["needs-owner", "Reconnecting"];
  if (label.state === "error") return ["error", remoteStopFailed(rc) ? "Not stopped" : "Connection error"];
  return [label.state, label.text];
}
function renderStudioRemote(rc) {
  const label = connectionLabel(rc);
  $("remote-control-pair").disabled = label.state !== "ready";
  retryConnection.hidden = label.state !== "error" || !rc.enabled;
  // The Remote row at the foot of the side bar keeps to a word or two; its tooltip and the window's title say more.
  setFootRow("remote-status-row", ...remoteFootRow(rc, label));
  // Only an error while the owner's switch is on counts as a sign-out; Off is the owner's choice.
  noteAttention("remote", Boolean(rc.enabled && label.state === "error"));
  $("remote-status-row").title = `Remote · ${label.text}`;
  document.body.dataset.connection = label.state;
  $("connection-title").textContent = `Remote connection · ${label.text}`;
  const card = $("remote-control-card");
  let pairingURL = null;
  try {
    const url = new URL(rc.pairing_url);
    if (url.protocol === "https:" && url.hostname === "chatgpt.com" &&
        url.pathname === "/codex/pair" && url.searchParams.get("pairing_code")) pairingURL = url.href;
  } catch (_) { /* Missing opaque pairing code: do not invent an app link. */ }
  if (rc.pairing_code && !card.querySelector("#copy-pairing-code")) {
    if (pairingURL) {
      const link = textNode("a", "Continue in ChatGPT", "pairing-continue");
      link.href = pairingURL;
      link.target = "_blank";
      link.rel = "noreferrer noopener";
      card.prepend(link);
    } else {
      card.querySelector("img")?.remove();
      card.append(textNode("p", "Use the manual code, or request a new code for a QR and app link.", "muted"));
    }
    const copy = textNode("button", "Copy code", "subtle");
    copy.type = "button";
    copy.id = "copy-pairing-code";
    copy.onclick = async () => {
      try { await navigator.clipboard.writeText(rc.pairing_code); copy.textContent = "Copied"; }
      catch (_) {
        const code = card.querySelector(".pairing-code");
        const range = document.createRange();
        range.selectNodeContents(code);
        const selection = window.getSelection();
        selection.removeAllRanges(); selection.addRange(range);
        copy.textContent = "Code selected — use Copy";
      }
    };
    card.append(copy);
  }
};
document.addEventListener("remote-view", event => renderStudioRemote(event.detail));
async function pollConnection() {
  clearTimeout(connectionTimer);
  if (REMOTE_PAUSED) return;
  try { await loadRemoteControl(); $("connection-result").textContent = ""; }
  catch (error) {
    $("connection-result").textContent = error.message;
    setFootRow("remote-status-row", "error", "Unavailable");
  }
  connectionTimer = setTimeout(pollConnection, $("connection-dialog").open ? 5000 : 15000);
}
function openConnection() {
  if (REMOTE_PAUSED) return;
  if ($("settings").open) $("settings").close();
  if (!$("connection-dialog").open) $("connection-dialog").showModal();
  pollConnection();
}
// The ChatGPT app pairing part of Accounts and connections in Settings opens the same window.
$("remote-connection-open").onclick = openConnection;
// Back returns to Settings, where the window was opened from; the X closes the window alone.
$("connection-back").onclick = () => {
  $("connection-dialog").close();
  $("settings-button").click();
};
$("app-pairing-new").onclick = () => {
  openConnection();
  $("remote-control-pair").click();
};
$("connection-dialog").addEventListener("close", () => polls.remote.stop());

// Workspace rules are loaded only when Workspace instructions in Settings opens their dedicated editor.
let workspaceSession = 0;
$("workspace-open").onclick = async () => {
  workspaceSession++;
  $("settings").close();
  $("workspace-dialog").showModal();
  $("agents").disabled = $("save-agents").disabled = $("load-starter").disabled = true;
  $("workspace-result").textContent = "Loading…";
  try {
    const data = await api("agents");
    $("builtin-text").textContent = data.builtin || "";
    $("agents").value = data.content || "";
    $("agents").disabled = $("save-agents").disabled = $("load-starter").disabled = false;
    $("workspace-result").textContent = "";
  } catch (error) { $("workspace-result").textContent = error.message; }
};
/** Put the shipped starter text into the editor. Only Save instructions writes it to the file. */
$("load-starter").onclick = async () => {
  const editor = $("agents");
  const session = workspaceSession;
  $("load-starter").disabled = true;
  try {
    const {content} = await api("agents/starter");
    // Ignore an answer for an editor session that has closed.
    if (session !== workspaceSession || !$("workspace-dialog").open || editor.disabled) return;
    // Checked after the answer came, so text typed in the meantime counts too.
    if (editor.value.trim() && editor.value !== content &&
        !window.confirm("Replace the text in the editor with the starter text?")) return;
    editor.value = content;
    // An outside click must not throw the loaded text away.
    dirtyDialogs.add($("workspace-dialog"));
    $("workspace-result").textContent = "Starter text loaded. It is not saved yet.";
  } catch (error) {
    if (session === workspaceSession && $("workspace-dialog").open) $("workspace-result").textContent = error.message;
  } finally {
    if (session === workspaceSession) $("load-starter").disabled = editor.disabled;
  }
};
$("save-agents").onclick = async () => {
  $("save-agents").disabled = true;
  try {
    await api("agents", {content: $("agents").value});
    $("workspace-result").textContent = "Instructions saved.";
    // The file exists now, so the note above the chat has nothing to say any more and must not come back.
    agentsHintMissing = false;
    setAgentsHintWaiting(agentsHintWaits);
  } catch (error) { $("workspace-result").textContent = error.message; }
  finally { $("save-agents").disabled = false; }
};

// A missing AGENTS.md is a setup hint above the chat, shown until it is dismissed in this browser, and away while a
// question or a permission request waits for its answer (setAgentsHintWaiting, called by renderTask in chat-thread.js).
const AGENTS_HINT_KEY = "codex-agents-hint-dismissed";
function agentsHintDismissed() {
  try { return Boolean(localStorage.getItem(AGENTS_HINT_KEY)); } catch (_error) { return false; }
}
// Whether the file is missing and whether a card waits. The note shows only when neither holds and nobody dismissed
// it; the hiding while a card waits is not a dismissal, so the note is back once nothing waits.
let agentsHintMissing = false;
let agentsHintWaits = false;
function setAgentsHintWaiting(waits) {
  agentsHintWaits = waits;
  $("agents-hint").hidden = agentsHintDismissed() || !agentsHintMissing || agentsHintWaits;
}
async function loadAgentsHint() {
  let data;
  try { data = await api("agents"); }
  catch (_error) { return; }
  agentsHintMissing = data.exists === false;
  if (!agentsHintDismissed()) $("agents-hint").hidden = data.exists !== false || agentsHintWaits;
  showAgentsNotice(data.notice || "");
}

// An AGENTS.md left in /homeassistant, or the backup of one that an earlier start moved, is a notice above the chat.
// Dismiss keeps that exact text away in this browser; a different notice shows again.
const AGENTS_NOTICE_KEY = "codex-agents-notice-dismissed";
function showAgentsNotice(text) {
  let dismissed = "";
  try { dismissed = localStorage.getItem(AGENTS_NOTICE_KEY) || ""; } catch (_error) { /* Show it. */ }
  $("agents-notice-text").textContent = text;
  $("agents-notice").hidden = !text || text === dismissed;
}
$("agents-notice-dismiss").onclick = () => {
  $("agents-notice").hidden = true;
  try { localStorage.setItem(AGENTS_NOTICE_KEY, $("agents-notice-text").textContent); }
  catch (_error) { /* The notice returns on the next visit. */ }
};
$("agents-notice-open").onclick = () => {
  $("agents-notice").hidden = true;
  $("workspace-open").click();
};
$("agents-hint-dismiss").onclick = () => {
  $("agents-hint").hidden = true;
  try { localStorage.setItem(AGENTS_HINT_KEY, "1"); } catch (_error) { /* The hint returns on the next visit. */ }
};
$("agents-hint-open").onclick = () => {
  $("agents-hint").hidden = true;
  $("workspace-open").click();
};
// The welcome screen and any view without a chat hold no waiting card, so the note is not kept away there.
document.addEventListener("chat-view", () => {
  if (!state.task && !state.loading) setAgentsHintWaiting(false);
});
loadAgentsHint();

document.addEventListener("thread-action", async event => {
  const {action, id} = event.detail;
  if (action === "archive" && !chatBatch.busy) {
    const archived = !chatOf(id)?.archived;
    try {
      await api(`tasks/${encodeURIComponent(id)}/archive`, {archived});
    } catch (error) {
      // The chat stays where it is, and the worker's own words stay in the notice. A save failure, and not
      // the busy wait, also asks for a refresh and a look at the list, because the choice may not have saved.
      // The notice shows where the list is: in it while the list is in view, and under the chat when the list
      // is out of reach. The side bar is inert exactly when the list is out of reach, the same test the pin makes.
      const waiting = error.status === 409;
      const failure = new Error(
        String(error.message || error) +
          (waiting ? "" : " Refresh the page and check the list before retrying."),
      );
      failure.status = error.status;
      failure.answered = error.answered;
      const showFailure = $("sidebar").inert ? showError : sidebarError;
      showFailure(failure);
      return;
    }
    // The move worked: clear an earlier notice, and take the chat out of the list it left.
    showError(null);
    sidebarError(null);
    dropMovedChat(id, archived);
    // The list read is its own: a failure to refresh is a connection matter, not a move that must be done again.
    try {
      // The row is gone, so the list read no longer closes the open chat: wait until the page can close it here.
      await openChatSettled(id);
      if (id === state.id) await selectChat(null);
      await loadList();
    } catch (error) { showError(error); }
  }
});
$("archive-list").onclick = async () => {
  if (chatBatch.busy) return;
  const mark = markListSwitch();
  state.archived = !state.archived;
  state.chats = []; state.next = null;
  $("archive-list").textContent = state.archived ? "Recent chats" : "Archived chats";
  renderList(); // The old rows go now: the read of the other list can take long or fail.
  // A failure that comes after another switch or a batch is not about the list that shows now.
  try { await loadList(); } catch (error) { if (mark === chatBatch.mark) sidebarError(error); }
};

/** Follow Home Assistant's theme now and whenever it changes (haTheme() is in chat-core.js). */
haTheme();
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", haTheme);
try {
  if (parent !== window) {
    const observer = new MutationObserver(haTheme);
    observer.observe(parent.document.documentElement, {attributes:true, attributeFilter:["style", "class"]});
    const host = parent.document.querySelector("home-assistant");
    if (host) observer.observe(host, {attributes:true, attributeFilter:["style", "class"]});
  }
} catch (_) { /* Same fallback as initial theme selection. */ }
window.addEventListener("resize", updateStudio);
updateStudio();
pollConnection();
