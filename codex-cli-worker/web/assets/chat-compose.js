"use strict";
// Compose a message, choose its model, and attach its files.

const NO_SELECTION = Object.freeze({
  model: null,
  reasoning_effort: null,
  fast: null,
});
/**
 * Return the model, reasoning level and Fast mode selected for the open chat.
 * A null value means the chat follows the add-on setting (for Fast mode, the
 * model's own default). A new chat with no choice of its own starts on the
 * last choice made in the picker, when the worker offers one.
 */
function selectedSettings() {
  return (
    state.chatSettings.get(state.id) ||
    (!state.id && state.catalog?.new_chat_settings) ||
    NO_SELECTION
  );
}
/** The models a chat can run on, with the add-on's own model when it is not one of the usual choices. */
function chatModels() {
  const {
    models = [],
    default_model: id,
    default_efforts: efforts,
    default_fast: fast = null,
  } = state.catalog || {};
  return !id || models.some((model) => model.id === id)
    ? models
    : [{ id, label: id, efforts, fast }, ...models];
}
/**
 * Return the entry of the model a chat runs on: the one it selected, or else
 * the add-on's own model. Undefined when that model is not among the choices.
 */
function selectedModel(settings = selectedSettings()) {
  return chatModels().find(
    (model) => model.id === (settings.model || state.catalog?.default_model),
  );
}
/**
 * Return the reasoning levels a chat can choose from: those of its model, or
 * those of the add-on's model, or none before the chat options are loaded.
 */
function selectedEfforts(settings = selectedSettings()) {
  return (
    selectedModel(settings)?.efforts || state.catalog?.default_efforts || []
  );
}
/**
 * Return the reasoning level that applies to a chat: its own selection, or
 * else the level the worker gives its model (the defaults' level for a chat
 * on the default model). Falls back to medium when neither is known or the
 * chat's model does not offer that level, and to the model's first level when
 * it has no medium, as the worker does (resolve_chat_settings in model_settings.py).
 */
function effectiveEffort(settings = selectedSettings()) {
  const effort =
    settings.reasoning_effort ||
    (settings.model && selectedModel(settings)?.default_effort) ||
    state.catalog?.defaults?.reasoning_effort ||
    "medium";
  const efforts = selectedModel(settings) ? selectedEfforts(settings) : [];
  if (!efforts.length || efforts.includes(effort)) return effort;
  return efforts.includes("medium") ? "medium" : efforts[0];
}
/**
 * Return whether a chat runs on Fast: null when its model has no Fast tier,
 * else the chat's own choice, or the model's default when it chose nothing.
 * The worker decides the same way (run_fast in server.py).
 */
function effectiveFast(settings = selectedSettings()) {
  const model = selectedModel(settings);
  const offered = model ? (model.fast ?? null) : null;
  if (offered === null) return null;
  return settings.fast ?? offered;
}
/**
 * Show the Fast switch in the panel for the open chat: on while it runs on
 * Fast, disabled with the reason in its help line when its model has no Fast tier.
 */
function renderFast() {
  const fast = effectiveFast();
  const button = $("effort-fast");
  button.disabled = $("picker-button").disabled || fast === null;
  button.setAttribute("aria-checked", String(fast === true));
  $("fast-help").textContent =
    fast === null
      ? "Not available for this model."
      : "Quicker answers. Uses more of your plan.";
}
/** Turn Fast mode on or off for the open chat; nothing happens when its model has no Fast tier. */
async function toggleFast() {
  const fast = effectiveFast();
  if (fast === null) return;
  await saveSelection({ ...selectedSettings(), fast: !fast });
}
/** True while the model panel is open. */
function pickerOpen() {
  return !$("model-popover").hidden;
}
/** Show the dark layer (phones only, by studio.css) while the model or the mode panel is open. */
function renderSheetScrim() {
  $("sheet-scrim").hidden = !pickerOpen() && !$("permissions-dialog").open;
}
/** Close the model panel. With focus, the chip gets the focus back when the panel was open. */
function closePicker(focus = false) {
  const wasOpen = pickerOpen();
  $("model-popover").hidden = true;
  $("picker-button").setAttribute("aria-expanded", "false");
  renderSheetScrim();
  if (focus && wasOpen) $("picker-button").focus();
}
let pendingRefocusClear = null;
const INTERACTIVE_TARGET = "button, a, input, textarea, select, summary";
/**
 * After a press outside closed a panel, give the focus back to the panel's
 * button, unless the press was on another control. It waits for the click,
 * because the browser moves the focus itself between the press and the click.
 */
function refocusAfterPress(event, button) {
  pendingRefocusClear?.();
  if (event.target.closest(INTERACTIVE_TARGET)) return;
  const finish = (clickEvent) => {
    clear();
    if (!clickEvent.target?.closest?.(INTERACTIVE_TARGET)) button.focus();
  };
  const clear = () => {
    document.removeEventListener("click", finish);
    document.removeEventListener("pointercancel", clear);
    document.removeEventListener("pointerdown", clear, true);
    pendingRefocusClear = null;
  };
  pendingRefocusClear = clear;
  document.addEventListener("click", finish);
  document.addEventListener("pointercancel", clear);
  document.addEventListener("pointerdown", clear, true);
}
/**
 * Fill the "How long it thinks" part for a level, by default the one that
 * applies to the open chat: its name, and the slider with one stop per level
 * the model offers.
 */
function renderEffort(effort = effectiveEffort()) {
  const efforts = selectedEfforts();
  const index = Math.max(0, efforts.indexOf(effort));
  $("effort-level").textContent = effortLabels[effort] || effort;
  $("effort-slider").title = effortDescriptions[effort] || "";
  $("effort-slider").max = Math.max(0, efforts.length - 1);
  $("effort-slider").value = index;
  $("effort-slider").setAttribute(
    "aria-valuetext",
    effortLabels[effort] || effort,
  );
  $("effort-slider").style.setProperty(
    "--effort-fill",
    `${(index / Math.max(1, efforts.length - 1)) * 100}%`,
  );
  $("effort-dots").replaceChildren(...efforts.map(() => textNode("span", "")));
}
/** The name of the model a chat runs on, whether it selected one or follows the add-on setting. */
function modelLabel(settings = selectedSettings()) {
  return selectedModel(settings)?.label || settings.model || "Model";
}
/**
 * Show the chip: the model name, a small bolt while the chat runs on Fast,
 * and the reasoning level in grey.
 */
function renderChip() {
  const settings = selectedSettings();
  const effort = effectiveEffort(settings);
  $("picker-model").textContent = modelLabel(settings);
  $("effort-label").textContent = effortLabels[effort] || effort;
  $("picker-fast").hidden = effectiveFast(settings) !== true;
  $("picker-button").title = settings.reasoning_effort
    ? "Model and reasoning (Ctrl+Shift+M)"
    : "Model and add-on default reasoning (Ctrl+Shift+M)";
}
/** Whether the choices for the next message are locked. A waiting message keeps the settings it was sent with. */
function choiceLocked() {
  return (
    !state.catalog ||
    state.loading ||
    state.busy ||
    state.settingsBusy ||
    Boolean(state.task?.queued_message)
  );
}
/**
 * Say what the next message uses when that differs from the running answer, or
 * "" when nothing differs, the chat does not work or a message waits already.
 */
function nextChoiceNote({ includeQueued = false } = {}) {
  const task = state.task;
  if (!task || !chatWorking() || (!includeQueued && task.queued_message)) return "";
  const now = task.chat_settings || NO_SELECTION;
  const next = selectedSettings();
  const own = state.catalog?.default_model;
  const parts = [];
  if ((next.model || own) !== (now.model || own)) parts.push(modelLabel(next));
  // Only a level or a Fast setting the person chose, not one that came with the other model.
  const effort = effectiveEffort(next);
  if (
    (next.reasoning_effort ?? null) !== (now.reasoning_effort ?? null) &&
    effort !== effectiveEffort(now)
  )
    parts.push(`thinking level ${effortLabels[effort] || effort}`);
  const fast = effectiveFast(next);
  if (
    (next.fast ?? null) !== (now.fast ?? null) &&
    fast !== null &&
    fast !== effectiveFast(now)
  )
    parts.push(fast ? "Fast" : "no Fast");
  const mode = selectedPermissionMode();
  if (mode !== (task.permission_mode || "default"))
    parts.push(
      `“${document.querySelector(`[data-mode="${mode}"] strong`)?.textContent || mode}”`,
    );
  return parts.length ? `The next message uses ${parts.join(", ")}.` : "";
}
/**
 * studio.js locks the mode button while the chat works. The mode chosen then
 * is for the next message, so the button is opened again.
 */
function unlockMode() {
  if (chatWorking() && !choiceLocked()) $("permission-button").disabled = false;
}
// studio.js also locks it outside controls(), for example when its panel opens or the window changes size.
new MutationObserver(unlockMode).observe($("permission-button"), {
  attributes: true,
  attributeFilter: ["disabled"],
});
let newChatModeSave = Promise.resolve();
/**
 * Keep a mode picked for a message not sent yet as the one new chats start on,
 * and read back what the worker kept: it never keeps Full access. Picks are
 * saved one after another, so the last one stays.
 */
function keepNewChatMode(mode) {
  newChatModeSave = newChatModeSave
    .catch(() => {}) // The pick that failed has shown its own error.
    .then(() => api("chat-options/new-chat", { permission_mode: mode }))
    .then(() => loadChatOptions(true));
  return newChatModeSave;
}
// While the chat works, a mode is held for the next message. Seen before the button's own action, which saves it.
$("permissions-dialog").addEventListener(
  "click",
  (event) => {
    const choice = event.target.closest("[data-mode]");
    if (!choice || choice.disabled || !chatWorking()) return;
    event.stopPropagation();
    if (!choiceLocked()) {
      state.permissionModes.set(state.id, choice.dataset.mode);
      keepNewChatMode(choice.dataset.mode).catch(showError);
    }
    $("permissions-dialog").close();
    controls();
  },
  true,
);
/**
 * Show the open chat's model and reasoning level on the chip. The picker is
 * disabled and closed until the chat options are loaded, while the chat loads
 * or has a waiting message, and while a message or a stop request is being
 * sent. While a selection is being saved the controls are disabled but the
 * picker stays open, so the owner sees the result in place.
 */
function renderPicker() {
  const disabled = choiceLocked();
  for (const id of ["picker-button", "effort-slider", "effort-reset"])
    $(id).disabled = disabled;
  if (disabled && !state.settingsBusy) closePicker();
  renderFast();
  renderChip();
  if (pickerOpen()) {
    renderEffort();
    renderModels();
  }
}
/**
 * Store a model and reasoning selection for the open chat. A saved chat sends
 * it to the worker and keeps what the worker returns; a new chat sends it to
 * the worker only as the choice for new chats, and holds it in state until
 * its first message is sent. A chat that works does the same as a new chat:
 * its choice goes with the next message, and the running answer keeps its own.
 * Either way the worker keeps it for new chats, and the page reloads what the
 * next new chat starts on, since an add-on option can still set the model or
 * the level. The open picker shows the choice while it is sent, and the
 * earlier one again if sending fails. Errors show above the composer.
 */
async function saveSelection(settings) {
  const id = state.id;
  const saved = Boolean(id) && !chatWorking();
  const previous = state.chatSettings.get(id);
  state.chatSettings.set(id, settings);
  state.settingsBusy = true;
  controls();
  showError(null);
  try {
    const data = await api(
      saved
        ? `tasks/${encodeURIComponent(id)}/settings`
        : "chat-options/new-chat",
      { chat_settings: settings },
    );
    settings = data.chat_settings;
    if (saved && state.task) state.task.chat_settings = settings;
    state.chatSettings.set(id, settings);
    // The worker decides what the next new chat starts on: an add-on option can set the model or the level.
    await loadChatOptions(true);
  } catch (error) {
    if (previous) state.chatSettings.set(id, previous);
    else state.chatSettings.delete(id);
    showError(error);
  } finally {
    state.settingsBusy = false;
    controls();
  }
}
/**
 * Put the open panel right above the chip with its right edge on the chip's
 * right edge, moved in when that would leave the window, and no higher than
 * the space above the chip. On a phone studio.css makes it a sheet at the
 * bottom edge, so it gets no place here.
 */
function placePicker() {
  const popover = $("model-popover");
  popover.style.left = popover.style.maxHeight = "";
  if (!pickerOpen() || matchMedia("(max-width:700px)").matches) return;
  if (!popover.offsetParent) return;
  const margin = 8;
  const chip = $("picker-button").getBoundingClientRect();
  const tools = popover.offsetParent.getBoundingClientRect();
  const width = popover.offsetWidth;
  const left = Math.max(
    margin,
    Math.min(chip.right - width, innerWidth - width - margin),
  );
  popover.style.left = `${left - tools.left}px`;
  // The panel ends 10 px above the message box's buttons (chat.css).
  popover.style.maxHeight = `${Math.max(120, tools.top - 10 - margin)}px`;
}
// The page gets another size with the window and when a keyboard opens or closes (keyboard.js).
new ResizeObserver(placePicker).observe(document.querySelector(".app"));
/**
 * Close the other menus of the message box, so only the picker is open: the
 * add menu, the slash command list, the permissions pop-up and a chat's
 * actions menu.
 */
function closeOtherMenus() {
  $("plus-menu").hidden = true;
  $("attach").setAttribute("aria-expanded", "false");
  if (!$("slash-popover").hidden) {
    slash.dismissed = $("message").value;
    renderSlash();
  }
  if ($("permissions-dialog").open) $("permissions-dialog").close();
  closeChatMenu();
}
/**
 * Move the focus to the row of the chat's model, or to the first row when
 * the chat holds a model that is no longer in the list.
 */
function focusModel() {
  const options = $("model-options");
  (
    options.querySelector('[aria-pressed="true"]') || options.firstElementChild
  )?.focus();
}
/**
 * Fill the model list with one button per model; the chat's model is checked.
 * The help line is the description the worker sends; without one there is no
 * line. A button saves the choice and the panel stays open.
 */
function renderModels() {
  const options = $("model-options");
  const focused = options.contains(document.activeElement)
    ? document.activeElement.dataset.model
    : null;
  options.replaceChildren();
  for (const model of chatModels()) {
    const button = textNode("button", "", "model-option");
    button.type = "button";
    button.dataset.model = model.id;
    button.disabled = $("picker-button").disabled;
    const selected = model.id === selectedModel()?.id;
    button.setAttribute("aria-pressed", String(selected));
    const title = textNode("span", "", "model-option-title");
    title.append(
      textNode("span", model.label),
      textNode("span", selected ? "✓" : "", "model-check"),
    );
    button.append(title);
    if (model.description)
      button.append(textNode("span", model.description, "model-option-help"));
    button.onclick = async () => {
      // The add-on's own model is saved as no selection, so the chat keeps following the add-on setting.
      const settings = {
        ...selectedSettings(),
        model: model.id === state.catalog.default_model ? null : model.id,
      };
      if (
        settings.reasoning_effort &&
        !selectedEfforts(settings).includes(settings.reasoning_effort)
      )
        settings.reasoning_effort = null;
      await saveSelection(settings);
      if (pickerOpen()) focusModel();
    };
    options.append(button);
  }
  if (focused)
    options.querySelector(`[data-model="${CSS.escape(focused)}"]`)?.focus();
}
/**
 * Open the model panel, filled for the open chat, or close it when it is
 * already open. The focus goes to the chat's model.
 */
function openPicker() {
  if (pickerOpen()) {
    closePicker(true);
    return;
  }
  if ($("picker-button").disabled) return;
  closeOtherMenus();
  $("model-popover").hidden = false;
  $("picker-button").setAttribute("aria-expanded", "true");
  renderPicker();
  renderSheetScrim();
  placePicker();
  focusModel();
}
$("picker-button").onclick = () => openPicker();
$("sheet-scrim").addEventListener("click", () => closePicker(true));
$("effort-slider").addEventListener("input", () =>
  renderEffort(selectedEfforts()[Number($("effort-slider").value)]),
);
$("effort-slider").addEventListener("change", async () => {
  const effort = selectedEfforts()[Number($("effort-slider").value)];
  await saveSelection({ ...selectedSettings(), reasoning_effort: effort });
  if (pickerOpen()) $("effort-slider").focus();
});
$("effort-fast").onclick = async () => {
  await toggleFast();
  if (pickerOpen()) $("effort-fast").focus();
};
// Reset returns to the default model, level and Fast setting, whatever the chat had selected, as in the ChatGPT apps.
$("effort-reset").onclick = async () => {
  await saveSelection({ ...NO_SELECTION });
  if (pickerOpen()) $("effort-reset").focus();
};
document.addEventListener("pointerdown", (event) => {
  // The dark layer closes on its click instead, so the same tap cannot reach a button behind it.
  if (
    !pickerOpen() ||
    $("chat-picker").contains(event.target) ||
    event.target === $("sheet-scrim")
  )
    return;
  closePicker();
  refocusAfterPress(event, $("picker-button"));
});
$("chat-picker").addEventListener("focusout", (event) => {
  if (event.relatedTarget && !$("chat-picker").contains(event.relatedTarget))
    closePicker();
});
// Ctrl+Shift+M opens and closes the picker from anywhere on the page, as in the desktop app.
document.addEventListener("keydown", (event) => {
  // Escape works from the whole page: while a choice is saved, no control of the panel holds the focus.
  if (event.key === "Escape" && pickerOpen()) {
    event.preventDefault();
    closePicker(true);
  }
  if (
    event.ctrlKey &&
    event.shiftKey &&
    !event.altKey &&
    !event.metaKey &&
    event.key.toLowerCase() === "m" &&
    (pickerOpen() || !$("picker-button").disabled) &&
    // A modal dialog keeps the keys; the permissions pop-up is not modal and closes instead.
    !document.querySelector("dialog:modal")
  ) {
    event.preventDefault();
    openPicker();
  }
});
// The arrow keys move between the models; on the slider they keep changing the level.
$("model-options").addEventListener("keydown", (event) => {
  if (!["ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) return;
  event.preventDefault();
  const options = [...$("model-options").children];
  const index = options.indexOf(document.activeElement);
  const next =
    event.key === "Home"
      ? 0
      : event.key === "End"
        ? options.length - 1
        : (index + (event.key === "ArrowDown" ? 1 : -1) + options.length) %
          options.length;
  options[next].focus();
});
let optionsRequest = 0;
/**
 * Load the models, defaults, and settings the UI needs into state.catalog and
 * update the controls. With quiet, a failed request shows no error.
 */
async function loadChatOptions(quiet = false) {
  // A slow answer must not replace the catalog of a request made after it.
  const request = ++optionsRequest;
  try {
    const catalog = await api("chat-options");
    if (request === optionsRequest) state.catalog = catalog;
  } catch (error) {
    if (!quiet) showError(error);
  }
  controls();
}
/**
 * Make the message box tall, or small again so that it fits its text. The
 * list of messages stays where it was scrolled to.
 */
function setTallBox(tall) {
  const place = $("messages").scrollTop;
  $("composer").classList.toggle("tall", tall);
  const name = `Make the message box ${tall ? "smaller" : "taller"}`;
  $("message-size").setAttribute("aria-label", name);
  $("message-size").title = name;
  if (!tall) resizeInput();
  $("messages").scrollTop = place;
}
$("message-size").onclick = () =>
  setTallBox(!$("composer").classList.contains("tall"));
// The press leaves the focus in the message box, so a phone keeps its keyboard open.
$("message-size").addEventListener("mousedown", (event) =>
  event.preventDefault(),
);
/**
 * Read the chat at the worker right before a send, and tell whether it changed since its draft was started: the page
 * itself reads the chat only every few seconds. When it changed, the page shows the chat as it is now. A 404 reaches
 * the caller, because the chat is gone. Any other failed or late read holds nothing back: the send that follows says
 * what is wrong.
 */
async function changedElsewhere(id) {
  if (!id) return false;
  let task;
  try {
    ({ task } = await api(`tasks/${encodeURIComponent(id)}`, undefined, "GET", { limitMs: LATE_READ_MS }));
  } catch (error) {
    if (error.status === 404) throw error;
    return state.drafts.isStale(id);
  }
  if (!state.drafts.isStale(id, task)) return false;
  await fetchSelected().catch(() => {}); // The next refresh reports worker problems.
  return true;
}
$("composer").addEventListener("submit", async (event) => {
  event.preventDefault();
  // A command of the page is run here, not sent; Codex's own commands go to the worker as a message with `command`.
  const typed = state.files.length ? null : slashCommand($("message").value);
  if (typed && !typed.command.codex) {
    setTallBox(false);
    return runSlash(typed.command);
  }
  if ($("send").disabled) return;
  const id = state.id;
  // The chat changed while this text waited in the box: the first press keeps the text and warns, and the next
  // explicit press sends it once.
  const confirmed = state.drafts.warned.has(id);
  if (confirmed) state.drafts.confirm(id);
  else if (id === null && state.drafts.isStale(id)) {
    state.drafts.warn(id);
    controls();
    return;
  }
  closeStatus();
  const message = typed ? typed.message : $("message").value.trim();
  state.busy = true;
  controls();
  showError(null);
  // A failed send frees the page before its refresh: a refresh that gets no answer must not hold the
  // message box read-only after the plain line shows.
  let freed = false;
  let accepted = false;
  try {
    if (!confirmed && (await changedElsewhere(id))) {
      state.drafts.warn(id);
      return;
    }
    const attachments = await Promise.all(
      state.files.map(async (upload) => ({
        name: upload.name,
        kind: upload.kind || "image",
        data: await encodeUpload(upload),
      })),
    );
    // The message send that carries attached files is known to take longer: a large upload needs more
    // than the short limit. A send without files keeps the default REQUEST_TIMEOUT_MS.
    const result = await api(
      id ? `tasks/${encodeURIComponent(id)}/continue` : "tasks",
      {
        ...(id ? { message } : { prompt: message }),
        ...(typed ? { command: typed.command.name } : {}),
        ...(attachments.length ? { attachments } : {}),
        chat_settings: selectedSettings(),
        permission_mode: selectedPermissionMode(),
        // If this chat works or no more chats can, the worker holds this message in its queue.
        queue: true,
      },
      undefined,
      attachments.length ? { limitMs: LONG_REQUEST_TIMEOUT_MS } : {},
    );
    accepted = true;
    state.drafts.discardDraft(id);
    $("message").value = ""; // Before any controls(), which would save the sent text again.
    state.draftFiles.delete(id);
    state.chatSettings.delete(id);
    // The pick was for the chat sent now; the next new chat starts on the mode the worker keeps.
    if (!id) state.permissionModes.delete(id);
    clearUploads();
    setTallBox(false);
    renderSlash();
    if (result.status !== "in_queue") noteStarted(result.task_id);
    state.busy = false;
    if (result.status === "in_queue" && id && chatWorking()) {
      // The answer runs on: add the message below it and keep its steps. A read already on its way is older.
      state.generation++;
      await fetchSelected(true);
    } else await selectChat(result.task_id);
    await loadList();
    // The queue is listed first, so bring the new entry into view.
    if (result.status === "in_queue") $("chat-list").scrollTop = 0;
  } catch (error) {
    if (!accepted && id && error.status === 404 && state.id === id) {
      // The chat was deleted from another device while the text waited: carry it into the new-chat box. This first
      // press is the warning; the next explicit Send starts a new chat.
      state.busy = false;
      freed = true;
      leaveGoneChat(id, { pressedSend: true });
      await loadList().catch(() => {}); // Takes the chat out of the list; the next refresh reports worker problems.
    } else {
      showError(error);
      // Free the page at once, before the refresh below.
      state.busy = false;
      controls();
      resizeInput();
      freed = true;
      // A failed request may have saved a terminal task; refresh status without retrying the message.
      await Promise.allSettled([loadList(), fetchSelected()]);
    }
  } finally {
    if (!freed) {
      state.busy = false;
      controls();
      resizeInput();
    }
  }
});
// Android WebViews, including the Home Assistant app, ask the system Photo
// Picker for a multi-select when the input allows several files, but their
// file-chooser result handling reads only a single URI, so the page receives
// nothing. Single selection returns a plain URI and works; pick again for more.
if (
  /Android/.test(navigator.userAgent) &&
  /; wv\)|Home Assistant/.test(navigator.userAgent)
)
  for (const id of ["file-input", "document-input"]) $(id).removeAttribute("multiple");
$("attach").onclick = () => {
  closePicker();
  const panel = $('plus-menu'); panel.hidden = !panel.hidden;
  $('attach').setAttribute('aria-expanded', String(!panel.hidden));
};
/** Feed picked, pasted, or dropped files to addUploads and report any surprise. */
async function acceptFiles(fileList) {
  try {
    await addUploads(fileList);
  } catch (error) {
    console.error("Attaching files failed", error);
    showError(
      new Error(
        `Could not attach the file: ${String(error?.message || error)}`,
      ),
    );
  }
}
$("file-input").addEventListener("change", async () => {
  const input = $("file-input");
  await acceptFiles(input.files);
  input.value = "";
});
$("message").addEventListener("paste", (event) => {
  // With text on the clipboard the browser pastes the text; files are taken only when it holds no text.
  // Empty text pastes nothing, so it counts as no text and the picture is taken.
  if (event.clipboardData?.getData("text/plain")) return;
  const files = [...(event.clipboardData?.files || [])].filter(
    (file) => !file.type || file.type.startsWith("image/"),
  );
  if (!files.length) return;
  event.preventDefault();
  acceptFiles(files);
});
for (const type of ["dragenter", "dragover"])
  $("composer").addEventListener(type, (event) => {
    if (![...(event.dataTransfer?.types || [])].includes("Files")) return;
    event.preventDefault();
    $("composer").classList.add("dropping");
  });
$("composer").addEventListener("dragleave", (event) => {
  if (!$("composer").contains(event.relatedTarget))
    $("composer").classList.remove("dropping");
});
$("composer").addEventListener("drop", (event) => {
  $("composer").classList.remove("dropping");
  if (!event.dataTransfer?.files?.length) return;
  event.preventDefault();
  const files = [...event.dataTransfer.files];
  // Marked like the files of the document picker (studio.js); prepareUpload tells a document from a picture.
  for (const file of files) file.droppedUpload = true;
  acceptFiles(files);
});
$("message").addEventListener("input", () => {
  resizeInput();
  renderSlash();
  controls();
});
/**
 * Whether a key press sends the text: Ctrl+Enter and Cmd+Enter always, Enter alone only without a touch
 * pointer. The message box and the editor of a waiting message (chat-thread.js) both ask here.
 */
function enterSends(event) {
  // Safari ends a text composition before this event; only the key code 229 still tells.
  if (event.key !== "Enter" || event.isComposing || event.keyCode === 229) return false;
  if (event.ctrlKey || event.metaKey) return true;
  return !event.shiftKey && !matchMedia("(pointer: coarse)").matches;
}
$("message").addEventListener("keydown", (event) => {
  if (event.isComposing || event.keyCode === 229) return;
  // The open command list keeps its Enter; Ctrl+Enter and Cmd+Enter send the text as typed.
  const sendKey = event.key === "Enter" && (event.ctrlKey || event.metaKey);
  if (!sendKey && slashKeydown(event)) return;
  if (enterSends(event)) {
    event.preventDefault();
    // A key held down is one press: its repeats must not confirm the warning that the press brought.
    if (!event.repeat) $("composer").requestSubmit();
  }
});
$("messages").addEventListener("click", (event) => {
  const button = event.target.closest("[data-prompt]");
  if (button) {
    $("message").value = button.dataset.prompt;
    resizeInput();
    controls();
    $("message").focus();
  }
});

// Submission identifiers for steer requests, retained across reconnects and reloads so a second click replays the
// same submission id and gets the recorded outcome instead of sending a second copy.
const STEER_SUBMISSIONS_STORE = "codex-steer-submissions";
const STEER_REQUEST_TIMEOUT_MS = 40000;
let steerSubmissionsLoaded = false;
const steerSubmissions = new Map();
const steerPending = new Map();

function loadSteerSubmissions() {
  if (steerSubmissionsLoaded) return;
  steerSubmissionsLoaded = true;
  try {
    const raw = JSON.parse(sessionStorage.getItem(STEER_SUBMISSIONS_STORE) || "[]");
    if (Array.isArray(raw)) {
      for (const item of raw) {
        if (Array.isArray(item) && typeof item[0] === "string" && typeof item[1] === "string")
          steerSubmissions.set(item[0], item[1]);
      }
    }
  } catch (_) {
    /* Storage may be disabled; keep the map in memory. */
  }
}
function saveSteerSubmissions() {
  try {
    sessionStorage.setItem(STEER_SUBMISSIONS_STORE, JSON.stringify([...steerSubmissions.entries()].slice(-50)));
  } catch (_) {
    /* Storage may be full or disabled. */
  }
}
function steerSubmissionSlot(taskId, turnId, fields) {
  return fields.queue_id
    ? `queue:${taskId}:${turnId}:${fields.queue_id}:${fields.revision ?? 0}`
    : `text:${taskId}:${turnId}:${fields.text}`;
}
function getSteerSubmissionId(slot) {
  loadSteerSubmissions();
  let id = steerSubmissions.get(slot);
  if (!id) {
    id = uploadId();
    steerSubmissions.set(slot, id);
    saveSteerSubmissions();
  }
  return id;
}
function clearSteerSubmissionId(slot) {
  loadSteerSubmissions();
  if (steerSubmissions.delete(slot)) saveSteerSubmissions();
}
function pruneSteerSubmissions(task) {
  loadSteerSubmissions();
  if (!task?.task_id || !steerSubmissions.size) return;
  let changed = false;
  const activeTurn = task.status === "running" ? task.current_turn_id : "";
  for (const slot of [...steerSubmissions.keys()]) {
    const parts = slot.split(":");
    if (parts[1] === task.task_id && parts[2] !== activeTurn) {
      steerSubmissions.delete(slot);
      changed = true;
    }
  }
  if (changed) saveSteerSubmissions();
}
/** Submit text or a queued entry to the running turn, retaining submission_id across reconnects until settled. */
async function submitSteer(taskId, turnId, fields, onOutcome) {
  if (state.busy || steerPending.has(taskId) || !taskId || !turnId) return null;
  const slot = steerSubmissionSlot(taskId, turnId, fields);
  const submissionId = getSteerSubmissionId(slot);
  const pending = { ...fields, expected: $("message").value, restored: "" };
  steerPending.set(taskId, pending);
  controls();
  showError(null);
  try {
    const data = await api(
      `tasks/${encodeURIComponent(taskId)}/steer`,
      { turn_id: turnId, submission_id: submissionId, ...fields },
      "POST",
      { limitMs: STEER_REQUEST_TIMEOUT_MS },
    );
    if (data.state !== "reserved") clearSteerSubmissionId(slot);
    onOutcome?.(data, pending);
    return data;
  } catch (error) {
    if (error.status >= 400 && error.status < 500) {
      clearSteerSubmissionId(slot);
      if (state.id === taskId) showError(error);
    } else if (state.id === taskId) {
      showError(new Error(
        "Delivery could not be confirmed. Try again after reconnecting to check without sending a second copy.",
      ));
    }
    return null;
  } finally {
    await refreshAfterSteer(taskId);
    steerPending.delete(taskId);
    controls();
  }
}
function steerBlockReason() {
  const task = state.task;
  const turn = currentPageTurn();
  if (steerPending.has(state.id)) return "Wait for the current delivery to finish.";
  if (connectionLost()) return "Reconnect to send text to the current answer.";
  if (state.busy || state.loading || state.settingsBusy || chatBatch.busy || deletingHere.has(state.id))
    return "Wait for the current action to finish.";
  if (task?.status !== "running" || !task.current_turn_id || turn?.turn_id !== task.current_turn_id)
    return "Wait for this chat to start answering.";
  if (task.permission_required) return "Review the permission request above first.";
  if (turn.command) return "Wait for the running command to finish.";
  return "";
}
function composerSteerReason() {
  const queueAction = state.task?.queued_message
    ? "Handle the waiting message before using Queue."
    : "Use Queue instead.";
  return steerBlockReason() ||
    (state.files.length || preparingCount(state.files) ? `Remove attachments. ${queueAction}` : "") ||
    (slashCommand($("message").value, { includeUnavailable: true }) ? "Clear the command to send plain text." : "") ||
    (nextChoiceNote({ includeQueued: true }) ? `Change the settings to match the current answer. ${queueAction}` : "") ||
    (!$("message").value.trim() ? "Type text to add to the current answer." : "");
}
const steerButton = pushButton("Send now", "subtle steer-send", submitComposerSteer);
steerButton.id = "steer-send";
steerButton.hidden = true;
steerButton.setAttribute("aria-describedby", "steer-help");
$("send").before(steerButton);

function describeSteer(button, help, reason) {
  button.disabled = Boolean(reason);
  button.title = reason || "Add the text to the current answer";
  help.textContent = reason ? `Send now: ${reason}` : "";
  help.hidden = !reason;
}

async function submitComposerSteer() {
  if (steerButton.hidden || composerSteerReason()) return;
  const id = state.id;
  const turn = currentPageTurn();
  const draft = $("message").value;
  closeStatus();
  if (state.drafts.warned.has(id)) state.drafts.confirm(id);
  else if (state.drafts.isStale(id)) {
    state.drafts.warn(id);
    controls();
    return;
  }
  await submitSteer(id, turn.turn_id, { text: draft.trim() }, (data, pending) => {
    if (data?.state === "delivered to the running turn" || data?.state === "unconfirmed") {
      const open = state.id === id;
      if ((open ? $("message").value : state.drafts.get(id)) === pending.expected) {
        if (pending.restored) state.drafts.set(id, pending.restored);
        else state.drafts.discardDraft(id);
        if (open) {
          $("message").value = pending.restored;
          setTallBox(false);
          renderSlash();
          resizeInput();
          controls();
        }
      }
    } else if (data?.state === "refused" && state.id === id) {
      showError("Your text was not delivered. Try Send now again or use Queue.");
    }
  });
}
async function refreshAfterSteer(id) {
  await Promise.allSettled([loadList()]);
  if (state.id !== id) return;
  state.generation++;
  await Promise.allSettled([fetchSelected(true)]);
}
function queuedSteerReason(entry) {
  if (entry.steer?.state === "reserved") return "Wait for Codex to confirm delivery.";
  if (entry.steer?.state === "unconfirmed") return "Resolve the unconfirmed delivery above.";
  const blocked = steerBlockReason();
  if (blocked) return blocked;
  const task = state.task;
  const turn = currentPageTurn();
  if (entry.sent_during_turn_id !== turn.turn_id)
    return "Let this message start from the queue, or type new text to send now.";
  if (entry.prompt_attachments?.length) return "Leave messages with attachments in the queue.";
  if (entry.command || entry.answers_turn_id) return "Leave commands and answers to questions in the queue.";
  if (!entry.message?.trim()) return "Edit the waiting message to add text.";
  const mode = turn.permission_mode || task.permission_mode || "default";
  const current = task.chat_settings || NO_SELECTION;
  const next = entry.chat_settings || NO_SELECTION;
  if ((entry.permission_mode || mode) !== mode ||
      ["model", "reasoning_effort", "fast"].some(field => (current[field] ?? null) !== (next[field] ?? null)))
    return "Leave this message in the queue to use its own model and permission settings.";
  return "";
}
async function steerQueued(taskId, entry) {
  if (state.id !== taskId || state.task?.queued_message?.queue_id !== entry.queue_id ||
      state.task.queued_message.steer || queuedSteerReason(entry)) return;
  const data = await submitSteer(taskId, currentPageTurn().turn_id, {
    queue_id: entry.queue_id, revision: entry.revision ?? 0,
  });
  if (data?.state === "refused" && state.id === taskId)
    showError("The message is back in the queue. Try Send now again or let it start from the queue.");
}
function recoverQueuedEdit(edit) {
  if (state.edit === edit) state.edit = null;
  if (!edit.text.trim() || edit.text === edit.original) return;
  returnMessage(edit.taskId, edit.text);
  if (state.id === edit.taskId) {
    renderSlash();
    showError("The waiting message changed. Your unsaved edit is in the message box.");
  }
}
document.addEventListener("chat-view", () => {
  if (state.task) pruneSteerSubmissions(state.task);
  steerButton.hidden = state.task?.status !== "running";
  describeSteer(steerButton, $("steer-help"), steerButton.hidden ? "" : composerSteerReason());
  const button = $("queued-steer");
  const entry = state.task?.queued_message;
  if (!button) return;
  const current = entry && button.dataset.queueId === entry.queue_id;
  const reason = current ? queuedSteerReason(entry) : "Wait for the queue to refresh.";
  describeSteer(button, $("queued-steer-help"), reason);
  const locked = !current || Boolean(entry.steer) || steerPending.get(state.id)?.queue_id === entry.queue_id;
  for (const control of [$("queued-edit-button"), $("queued-remove")]) {
    if (!control) continue;
    control.disabled = locked;
    control.title = locked ? reason : "";
  }
});

// The correction draft: a revision of one message. The original stays in the chat, and the revision is sent as a new
// message below it, marked as a correction. The draft is its own, above the message box, and the box draft above is
// never read or changed by it. It is kept per chat in sessionStorage, so a chat switch, an error, or a reload keeps
// it, and the reference to the original message carries through the queue and the history at the worker.
let correctionBusy = false;

/** Build the correction panel once, above the message box. */
function buildCorrectionPanel() {
  const composeArea = document.querySelector(".compose-area");
  if (!composeArea) return;
  const panel = textNode("section", "", "correction-panel");
  panel.id = "correction-panel";
  panel.hidden = true;
  panel.setAttribute("aria-label", "Correction draft");
  const title = textNode("p", "", "correction-title");
  title.id = "correction-title";
  title.append(textNode("strong", "Correction"), textNode("span", " — the original message stays in the chat"));
  const note = textNode("p", "The work already done stands: the file changes and actions of the original message "
    + "stay as they are, and your correction is sent as a new message below it.", "correction-note");
  note.id = "correction-note";
  panel.setAttribute("aria-describedby", note.id);
  const label = textNode("label", "Correction text", "sr-only");
  label.htmlFor = "correction-text";
  const box = document.createElement("textarea");
  box.id = "correction-text";
  box.rows = 2;
  const choice = textNode("p", "", "correction-choice");
  choice.id = "correction-choice";
  const actions = textNode("div", "", "correction-actions");
  const now = pushButton("Send now", "subtle", () => sendCorrection("now"));
  now.id = "correction-now";
  const queue = pushButton("Queue", "subtle", () => sendCorrection("queue"));
  queue.id = "correction-queue";
  const send = pushButton("Send correction", "", () => sendCorrection("follow"));
  send.id = "correction-send";
  const cancel = pushButton("Cancel", "subtle", cancelCorrection);
  cancel.id = "correction-cancel";
  actions.append(now, queue, send, cancel);
  const help = textNode("p", "", "queued-note");
  help.id = "correction-help";
  help.hidden = true;
  panel.append(title, note, label, box, choice, actions, help);
  composeArea.insertBefore(panel, $("composer"));
  box.addEventListener("input", () => {
    if (!state.correction) return;
    state.correction.text = box.value;
    // Changed text is a new action: an old id would report the earlier text as sent and drop this one.
    state.correction.correction_id = uploadId();
    saveCorrection(state.id, state.correction);
    renderCorrection();
  });
  box.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      cancelCorrection();
    }
  });
}

/** Draw the correction panel from state: its text, the choice the chat now offers, and the busy state. */
function renderCorrection() {
  const panel = $("correction-panel");
  if (!panel) return;
  const record = state.correction;
  if (!record || !state.id || !state.task) {
    panel.hidden = true;
    return;
  }
  panel.hidden = false;
  const box = $("correction-text");
  // Keep what is being typed: a redraw from outside the box does not replace the text under the caret.
  if (document.activeElement !== box && box.value !== record.text) box.value = record.text;
  // When the turn changes, ask for a fresh choice: the offering is read from the chat now, at every draw.
  const working = state.task?.status === "running";
  $("correction-now").hidden = !working;
  $("correction-queue").hidden = !working;
  $("correction-send").hidden = working;
  $("correction-choice").textContent = working
    ? "The chat is working. Send the correction now into the running turn, or queue it behind the answer."
    : "The chat is free. This correction is sent as a normal follow-up below the original message.";
  const reason = correctionBusy ? "Wait for the correction to finish."
    : connectionLost() ? "Reconnect to send the correction."
      : !box.value.trim() ? "Type text to send this correction." : "";
  for (const id of ["correction-now", "correction-queue", "correction-send"]) {
    $(id).disabled = Boolean(reason);
    $(id).title = reason;
  }
  $("correction-cancel").disabled = correctionBusy;
  const help = $("correction-help");
  help.textContent = reason;
  help.hidden = !reason;
}

/** Open the correction draft of one message: a separate draft with the original text and a clear correction label. */
function openCorrection(turnId) {
  if (!state.task || !state.id || correctionBusy) return;
  const turn = (state.task.turns || []).find(item => item.turn_id === turnId);
  if (!turn) return;
  const kept = readCorrection(state.id);
  // The draft of this same message comes back with what was typed; another message starts on its own original text.
  state.correction = kept && kept.turn_id === turnId
    ? { chatId: state.id, ...kept }
    : { chatId: state.id, turn_id: turnId, text: String(turn.message || ""), correction_id: uploadId() };
  saveCorrection(state.id, state.correction);
  renderCorrection();
  showError(null);
  const box = $("correction-text");
  box.focus();
  box.setSelectionRange(box.value.length, box.value.length);
}

/** Cancel the correction draft: nothing is sent and nothing changes; the message box draft is left alone. */
function cancelCorrection() {
  if (correctionBusy) return;
  state.correction = null;
  saveCorrection(state.id, null);
  renderCorrection();
  showError(null);
}

/** Send the correction through the delivery path the chat now offers; the draft stays on an error. */
async function sendCorrection(mode) {
  const record = state.correction;
  const id = state.id;
  if (!record || record.chatId !== id || correctionBusy || !id) return;
  const text = $("correction-text").value.trim();
  if (!text) return;
  closeStatus();
  correctionBusy = true;
  renderCorrection();
  showError(null);
  try {
    let data;
    if (mode === "now") {
      const turnId = state.task?.current_turn_id;
      if (!turnId) throw new Error("This chat is not running a turn now, so there is no turn to add the text to.");
      data = await api(
        `tasks/${encodeURIComponent(id)}/steer`,
        { turn_id: turnId, submission_id: record.correction_id, text, corrects_turn_id: record.turn_id },
        "POST",
        { limitMs: STEER_REQUEST_TIMEOUT_MS },
      );
      if (data?.state === "refused" || (data?.state !== "delivered to the running turn"
          && data?.state !== "unconfirmed")) {
        // The action was not accepted, so the next press is a fresh action with its own id. The draft stays.
        // Only a definite refusal frees the id; a reserved delivery keeps it, so a retry sends no second copy.
        if (data?.state === "refused") record.correction_id = uploadId();
        saveCorrection(id, record);
        showError(new Error(data?.state === "refused"
          ? "Your text was not delivered. Try Send now again or use Queue."
          : "Delivery could not be confirmed. The correction stays here; try again after reconnecting."));
        return;
      }
    } else {
      // Queue and the normal follow-up go through the same route; the worker holds it in the queue when it must.
      data = await api(
        `tasks/${encodeURIComponent(id)}/continue`,
        { message: text, corrects_turn_id: record.turn_id, correction_id: record.correction_id, queue: true },
        "POST",
      );
      if (data?.status !== "in_queue") noteStarted(data.task_id);
    }
    // Accepted: the draft is done with. Clear it, close the panel, and show the chat as it is now.
    if (state.correction === record) state.correction = null;
    saveCorrection(id, null);
    state.generation++;
    await Promise.allSettled([fetchSelected(true), loadList()]);
  } catch (error) {
    // The draft stays, in this chat, for the next press; the worker refuses a stale turn and says so.
    showError(error);
  } finally {
    correctionBusy = false;
    renderCorrection();
    controls();
  }
}

document.addEventListener("chat-view", () => {
  // Keep the correction draft on a chat switch: the open chat's own draft comes back from storage.
  if (state.correction && state.correction.chatId !== state.id) state.correction = null;
  if (state.correction) state.correction.chatId = state.id;
  else if (state.id) {
    const kept = readCorrection(state.id);
    if (kept) state.correction = { chatId: state.id, ...kept };
  }
  renderCorrection();
});

buildCorrectionPanel();
