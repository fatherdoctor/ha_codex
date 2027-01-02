"use strict";
// The other connection controls of the Settings window: remote control, the app configuration, the ChatGPT app
// pairing part, and the opening and closing of the window itself. The page must load this file right after
// chat-connections.js, which holds the GitHub sign-in: the two share one scope, so each still sees the names of
// the other, and this file runs its top-level code at once, so nothing here may wait on a later file.
let remoteCardKey = "";
/**
 * Show the remote-control state in the settings dialog: on or off, the machine name, the pairing code as large text
 * and a QR code, and the recent messages. polls.remote checks again while the dialog is open: every five seconds
 * while remote control is on, else every 15 seconds. A failed check tries again at the five-second step while the
 * dialog stays open; a read that brings no data (Remote Control paused) ends the repeats.
 */
async function loadRemoteControl() {
  if (REMOTE_PAUSED) return;
  const { remote_control: rc } = await api("remote-control");
  renderRemoteControl(rc);
  return rc;
}
poll("remote", loadRemoteControl,
  (rc, failed) => (!$("settings").open ? null : failed ? 5000 : !rc ? null : rc.enabled ? 5000 : 15000),
  { whileHidden: true, onError: settingsError });
/** Whether the last stop failed: the owner's choice is off, but the host may still run. */
function remoteStopFailed(rc) {
  return Boolean(!rc.enabled && rc.state === "error");
}
/** Draw one remote-control state; the buttons follow what can be done now. */
function renderRemoteControl(rc) {
  const name = rc.machine_name || rc.configured_name;
  let status = rc.message || rc.state || "Unknown";
  if (!rc.enabled && !remoteStopFailed(rc)) status = `Off. When on, this Home Assistant shows in the ChatGPT app as “${rc.configured_name}”.`;
  $("remote-control-status").textContent = status;
  $("remote-read-tools").textContent = rc.read_tools || "";
  showTextOrHide("remote-control-name-warning", rc.name_warning);
  showTextOrHide("remote-control-policy-warning", rc.policy_warning);
  const card = $("remote-control-card");
  const key = JSON.stringify([name, rc.enabled, rc.pairing_code, rc.pairing_qr, rc.pairing_url]);
  // Polling must not replace the code while a person copies it or scans its QR.
  if (key !== remoteCardKey) {
    remoteCardKey = key;
    const code = rc.enabled && rc.pairing_code;
    card.replaceChildren(...(code
      ? [textNode("p", `Pairing code for “${name}”:`), textNode("p", code, "pairing-code")] : []));
    if (code && rc.pairing_qr?.startsWith("data:image/svg+xml;base64,"))
      card.append(Object.assign(document.createElement("img"),
        { src: rc.pairing_qr, alt: `QR code for pairing code ${code}`, className: "pairing-qr" }));
  }
  renderAppPairing(rc, status);
  renderRemoteControlName(rc);
  $("remote-control-start").hidden = rc.enabled;
  $("remote-control-stop").hidden = !rc.enabled && !remoteStopFailed(rc);
  $("remote-control-pair").hidden = !rc.enabled;
  // The markup hides the note; it belongs to the section, and the sandbox risk is worth the room.
  $("remote-control-note").hidden = false;
  $("remote-control-log").textContent = (rc.log || []).join("\n");
  $("remote-control-log-box").hidden = !(rc.log || []).length;
  document.dispatchEvent(new CustomEvent("remote-view", {detail: rc}));
}
const REMOTE_NAME_LOCKED = "Turn remote control off to change the name.";
/**
 * Show the configured machine name in its field. Codex reads the name when remote control starts, so the field
 * is locked while it is on and then shows the name in use. Polling never replaces a name the person is still
 * typing while it is off. The locked note goes when remote control is off; the result of a save stays.
 */
function renderRemoteControlName(rc) {
  const input = $("remote-control-name");
  const note = $("remote-control-name-note");
  if (rc.enabled) delete input.dataset.edited;
  if (!input.dataset.edited) input.value = rc.configured_name || "";
  input.disabled = Boolean(rc.enabled);
  // A status poll must not open Save name again while a save is on its way.
  $("remote-control-name-save").disabled = input.disabled || Boolean(remoteNameSave);
  if (rc.enabled) note.textContent = REMOTE_NAME_LOCKED;
  else if (note.textContent === REMOTE_NAME_LOCKED) note.textContent = "";
}
$("remote-control-name").oninput = () => { $("remote-control-name").dataset.edited = "1"; };
/** The name save that is on its way, or null. One at a time, so an older name never lands after a newer one. */
let remoteNameSave = null;
/** Save the name to the add-on option that the Configuration tab also sets. False, with an error shown, on failure. */
function saveRemoteControlName() {
  remoteNameSave ??= sendRemoteControlName().finally(() => {
    remoteNameSave = null;
    $("remote-control-name-save").disabled = $("remote-control-name").disabled;
  });
  return remoteNameSave;
}
/** Send the name in the field. Text typed after that stays in the field as an unsaved edit when the reply comes. */
async function sendRemoteControlName() {
  const input = $("remote-control-name");
  const note = $("remote-control-name-note");
  const sent = input.value;
  $("remote-control-name-save").disabled = true;
  try {
    const data = await api("remote-control/name", { name: input.value });
    if (input.value === sent) delete input.dataset.edited;
    renderRemoteControl(data.remote_control);
    const configured = data.remote_control.configured_name;
    note.textContent = `Saved “${sent.trim() || configured}”. ${data.notice || ""}`
      + (input.dataset.edited ? " The newer text in the field is not saved yet." : "");
    return true;
  } catch (error) {
    note.textContent = error.message;
    return false;
  }
}
/**
 * Before Turn on: wait for a save that is on its way, then save what was typed after it. The field takes no more
 * text until Turn on has its answer, since Codex reads the name when it starts. False when a save failed.
 */
async function saveNameBeforeStart() {
  $("remote-control-name").readOnly = true;
  await remoteNameSave;
  return !$("remote-control-name").dataset.edited || saveRemoteControlName();
}
$("remote-control-name-form").onsubmit = (event) => { event.preventDefault(); saveRemoteControlName(); };
const ADDON_CONFIGURATION_UNKNOWN =
  "Home Assistant did not give this app's address. Open the app's Configuration tab from the Home Assistant settings.";
/**
 * Point the Add-on configuration row at this app's Configuration tab. The slug differs per install, so the
 * worker asks Supervisor. The row has no link until Supervisor answers, and it says where to go when it cannot.
 */
async function loadAddonConfiguration() {
  const row = $("addon-configuration");
  const description = $("addon-configuration-description");
  description.dataset.usual ??= description.textContent;
  const data = await api("addon-configuration").catch(() => ({}));
  if (typeof data.url === "string" && data.url.startsWith("/config/app/")) {
    row.href = data.url;
    description.textContent = description.dataset.usual;
  } else {
    row.removeAttribute("href");
    description.textContent = ADDON_CONFIGURATION_UNKNOWN;
  }
}
// The worker answers these two when Codex's own command ends; a start answers at once and keeps the default limit.
const REMOTE_ACTION_LIMITS = { pair: REMOTE_PAIR_TIMEOUT_MS, stop: REMOTE_STOP_TIMEOUT_MS };
// Turn on saves a typed name first, since Codex reads the name when it starts; a failed save keeps it off.
for (const [id, action, prepare] of [
  ["remote-control-start", "start", saveNameBeforeStart],
  ["remote-control-stop", "stop"], ["remote-control-pair", "pair"]]) {
  $(id).onclick = async () => {
    await busyAction($(id), async () => {
      if (prepare && !(await prepare())) return;
      const data = await api(`remote-control/${action}`, {}, "POST", { limitMs: REMOTE_ACTION_LIMITS[action] });
      renderRemoteControl(data.remote_control);
      settingsError("");
    }, settingsError);
    if (prepare) $("remote-control-name").readOnly = false;
    polls.remote.run().catch(settingsError);
  };
}
/** The ChatGPT app pairing part of Accounts and connections: the remote state, a new pairing code and Turn off. */
function renderAppPairing(rc, status) {
  const ready = rc.enabled && ["ready", "pairing"].includes(rc.state);
  const stopFailed = remoteStopFailed(rc);
  const failed = stopFailed ||
    (rc.enabled && !ready && !["starting", "reconnecting"].includes(rc.state));
  // Neither ready nor failed is "starting" or "reconnecting", which the page shows as it is.
  const word = stopFailed ? "not stopped" : !rc.enabled ? "off" : ready ? "on"
    : failed ? "connection error" : rc.state;
  $("app-pairing-status").textContent = status;
  $("app-pairing-new").hidden = !ready;
  $("app-pairing-off").hidden = !rc.enabled && !stopFailed;
  // The part's own header shows the word too, capitalized as the other headers are.
  setSectionStatus("app-pairing-section", word[0].toUpperCase() + word.slice(1), failed);
  setAccountPart("app-pairing-section", word, failed);
}
$("app-pairing-off").onclick = () => $("remote-control-stop").click();
/** Show an error in the result line of the settings dialog. */
function settingsError(error) {
  const result = $("connection-dialog").open ? $("connection-result") : $("settings-result");
  result.textContent = String(error.message || error);
}
$("settings-button").onclick = async () => {
  sidebar(false);
  haTheme();
  $("settings").showModal();
  $("settings-result").textContent = "";
  const results = await Promise.allSettled(
    [polls.login.run(), polls.github.run(), polls.remote.run(), loadAddonConfiguration()]);
  for (const result of results)
    if (result.status === "rejected") settingsError(result.reason);
};
$("close-settings").onclick = () => $("settings").close();
$("settings").addEventListener("close", () => {
  // While signed out, the sign-in page or the line still waits for the worker's word that the sign-in worked.
  if (!signinPage.auth || signinPage.auth.codex_login?.status_ok) polls.login.stop();
  polls.remote.stop();
  $("github-result").textContent = "";
});
/**
 * After a sign-out, drop every draft so the old session's text cannot come back or be saved again by this window:
 * the shared drafts of all chats, this window's own drafts, and the visible box.
 */
function clearDraftsOnSignOut() {
  state.drafts.clearDrafts();
  state.drafts.clearWindow();
  for (const files of state.draftFiles.values()) {
    if (files === state.files) continue;
    for (const upload of files) URL.revokeObjectURL(upload.url);
  }
  state.draftFiles.clear();
  clearUploads();
  $("message").value = "";
  resizeInput();
  controls();
}
for (const [id, path] of [["login", "auth/start"], ["login-cancel", "auth/cancel"], ["logout", "auth/logout"]]) {
  $(id).onclick = () => busyAction($(id), async () => {
    await api(path, {});
    if (path === "auth/logout") clearDraftsOnSignOut();
    await polls.login.run();
    $("settings-result").textContent = "";
  }, chatgptSignInError);
}
