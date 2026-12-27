"use strict";
/**
 * The owner's Full access setting: the Full access choice in a chat's
 * permissions (in bold while the setting is on), and the Settings section that turns
 * it on (after the warning is confirmed) or off. The worker checks again that
 * the change comes from an administrator and that the warning was confirmed.
 * The switch is a warning, not a grant layer: a chat set to Full access only
 * starts Codex with Full access's own settings.
 */
let fullAccess = null;
// While a change is under way, a status read that arrives must not free the button.
let fullAccessSaving = false;

/** Show the setting everywhere the page marks it. */
function renderFullAccess(setting) {
  if (!setting) return;
  fullAccess = setting;
  const on = setting.enabled === true;
  document.body.dataset.fullAccess = on ? "on" : "off";
  $("full-access-state").textContent = on ? "On. Chats set to Full access run outside the sandbox." : "Off.";
  $("full-access-toggle").textContent = on ? "Turn off Full access" : "Turn on Full access";
  $("full-access-toggle").disabled = fullAccessSaving;
  const option = document.querySelector('[data-mode="full-access"]');
  option.disabled = !on;
  $("full-access-option-text").textContent = on
    ? "Commands run outside the sandbox, with the app's full access."
    : "Off. An administrator can turn it on in Settings.";
  setSectionStatus("full-access-section", on ? "On" : "Off", on);
  if (!on) forgetFullAccessChoices();
  updateStudio();
}

/**
 * Turning Full access off returns each chat set to it to Default; the worker does the
 * same for the saved chats. So turning it on again starts every chat at Default, and
 * the owner chooses Full access again in the chat's Permissions.
 */
function forgetFullAccessChoices() {
  for (const [id, mode] of state.permissionModes) {
    if (mode === "full-access") state.permissionModes.delete(id);
  }
  if (state.task?.permission_mode === "full-access") state.task.permission_mode = "default";
}

/** Read the setting from the worker and show it. */
async function loadFullAccess() {
  const data = await api("full-access");
  renderFullAccess(data.full_access);
}

/**
 * Save the setting; turning it on sends the id of the warning the owner confirmed. A failed
 * request can still have changed the setting, so the page then shows what the worker has.
 */
async function saveFullAccess(enabled) {
  const result = $("full-access-result");
  fullAccessSaving = true;
  $("full-access-toggle").disabled = true;
  try {
    const body = enabled ? { enabled, confirm: fullAccess.warning_id } : { enabled };
    const data = await api("full-access", body, "POST", { limitMs: REMOTE_STOP_TIMEOUT_MS });
    renderFullAccess(data.full_access);
    result.textContent = enabled ? "Full access is on." : "Full access is off.";
  } catch (error) {
    result.textContent = error.message;
    await loadFullAccess().catch(() => {}); // The line above already names the failure.
  } finally {
    fullAccessSaving = false;
    $("full-access-toggle").disabled = false;
  }
}

$("full-access-toggle").onclick = () => {
  if (!fullAccess) return;
  if (fullAccess.enabled) {
    saveFullAccess(false);
    return;
  }
  $("full-access-warning").textContent = fullAccess.warning;
  $("full-access-dialog").showModal();
};
$("full-access-cancel").onclick = () => $("full-access-dialog").close();
$("full-access-confirm").onclick = () => {
  $("full-access-dialog").close();
  saveFullAccess(true);
};
document.addEventListener("worker-status", event => renderFullAccess(event.detail.full_access));
loadFullAccess().catch(() => {});
