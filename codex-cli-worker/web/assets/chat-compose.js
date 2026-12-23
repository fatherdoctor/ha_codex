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
 * chat's model does not offer that level.
 */
function effectiveEffort(settings = selectedSettings()) {
  const effort =
    settings.reasoning_effort ||
    (settings.model && selectedModel(settings)?.default_effort) ||
    state.catalog?.defaults.reasoning_effort ||
    "medium";
  return selectedModel(settings) && !selectedEfforts(settings).includes(effort)
    ? "medium"
    : effort;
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
/**
 * After a press outside closed a panel, give the focus back to the panel's
 * button, unless the press was on another control. It waits for the click,
 * because the browser moves the focus itself between the press and the click.
 */
function refocusAfterPress(event, button) {
  if (event.target.closest("button, a, input, textarea, select, summary")) return;
  document.addEventListener("click", () => button.focus(), { once: true });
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
function nextChoiceNote() {
  const task = state.task;
  if (!task || !chatWorking() || task.queued_message) return "";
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
$("composer").addEventListener("submit", async (event) => {
  event.preventDefault();
  // A command of the page is run here, not sent; Codex's own commands go to the worker as a message with `command`.
  const typed = state.files.length ? null : slashCommand($("message").value);
  if (typed && !typed.command.codex) return runSlash(typed.command);
  if ($("send").disabled) return;
  closeStatus();
  const message = typed ? typed.message : $("message").value.trim();
  const id = state.id;
  state.busy = true;
  controls();
  showError(null);
  try {
    const attachments = await Promise.all(
      state.files.map(async (upload) => ({
        name: upload.name,
        kind: upload.kind || "image",
        data: await encodeUpload(upload),
      })),
    );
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
    );
    state.drafts.delete(id);
    state.draftFiles.delete(id);
    state.chatSettings.delete(id);
    // The pick was for the chat sent now; the next new chat starts on the mode the worker keeps.
    if (!id) state.permissionModes.delete(id);
    clearUploads();
    $("message").value = "";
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
    showError(error);
    // A failed request may have saved a terminal task; refresh status without retrying the message.
    await Promise.allSettled([loadList(), fetchSelected()]);
  } finally {
    state.busy = false;
    controls();
    resizeInput();
  }
});
/** Read a pending image as base64 for the JSON request body. */
function encodeUpload(upload) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () =>
      resolve(String(reader.result).split(",", 2)[1] || "");
    reader.onerror = () =>
      reject(new Error(`Could not read ${upload.name}.`));
    reader.readAsDataURL(upload.blob);
  });
}
/** Shrink an image whose longest edge exceeds the limit; other images pass through. */
async function prepareUpload(file) {
  if (file.documentUpload) {
    if (!file.size) {
      const bytes = await file.arrayBuffer().catch(() => null);
      if (!bytes?.byteLength) throw new Error('The file is empty or could not be read from the picker.');
      file = new File([bytes], file.name || 'document.txt', {type:file.type});
    }
    if (file.size > UPLOAD_MAX_BYTES) throw new Error('Files must contain 1 byte to 10 MB.');
    if (!/\.(txt|md|ya?ml|json|csv|log|py|js|html|css|xml|pdf)$/i.test(file.name))
      throw new Error('Choose a text, source, configuration or PDF file.');
    return {id: crypto.randomUUID(), name:file.name, size:file.size, blob:file, kind:'file', url:''};
  }
  const type = file.type === "image/jpg" ? "image/jpeg" : file.type;
  // Drag-and-drop and clipboard sources can omit the type; the worker sniffs the bytes.
  if (type && !UPLOAD_TYPES.includes(type))
    throw new Error(
      `${file.name || "This file"} is not a PNG, JPEG, GIF, or WebP image.`,
    );
  if (!file.size) {
    // Some mobile pickers hand over a file whose size is unknown until read.
    const bytes = await file.arrayBuffer().catch(() => null);
    if (!bytes || !bytes.byteLength)
      throw new Error(
        `${file.name || "The selected file"} is empty or could not be read from the picker.`,
      );
    file = new File([bytes], file.name || "image", { type });
  }
  let blob = file;
  let name = file.name || "image";
  let bitmap = null;
  try {
    bitmap = await createImageBitmap(file);
  } catch {
    bitmap = null; // Undecodable here; the worker still verifies the bytes.
  }
  if (bitmap) {
    const scale = Math.min(
      1,
      UPLOAD_MAX_EDGE / Math.max(bitmap.width, bitmap.height),
    );
    if (scale < 1 || file.size > UPLOAD_MAX_BYTES) {
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.round(bitmap.width * scale));
      canvas.height = Math.max(1, Math.round(bitmap.height * scale));
      canvas
        .getContext("2d")
        .drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      const output = type === "image/jpeg" ? "image/jpeg" : "image/png";
      const resized = await new Promise((resolve) =>
        canvas.toBlob(resolve, output, 0.9),
      );
      if (resized) {
        blob = resized;
        name =
          name.replace(/\.[^.]+$/, "") +
          (output === "image/jpeg" ? ".jpg" : ".png");
      }
    }
    bitmap.close();
  }
  if (blob.size > UPLOAD_MAX_BYTES)
    throw new Error(
      `${file.name || "This image"} is larger than ${UPLOAD_MAX_BYTES / (1024 * 1024)} MB.`,
    );
  return {
    id: globalThis.crypto?.randomUUID
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random()}`,
    name,
    size: blob.size,
    blob,
    url: URL.createObjectURL(blob),
  };
}
// Images still decoding or resizing, keyed by the pending list they belong to.
const preparing = new Map();
/** Count the images still being prepared for a pending list. */
function preparingCount(list) {
  return preparing.get(list) || 0;
}
/** Add chosen, dropped, or pasted files to the pending list after checks. */
async function addUploads(fileList) {
  const files = Array.from(fileList || []).filter(Boolean);
  if (!files.length) return;
  if (state.busy) {
    showError(new Error("Wait for the current message to finish sending, then attach the image."));
    return;
  }
  // The batch belongs to the draft it was picked in. Switching chats swaps
  // state.files for another list, so every step below works on this one.
  const target = state.files;
  /** Redraw the pending images and controls if this draft is still open. */
  const sync = () => {
    if (target !== state.files) return;
    renderPending();
    controls();
  };
  showError(null);
  for (const file of files) {
    if (target.length + preparingCount(target) >= UPLOADS_PER_MESSAGE) {
      showError(
        new Error(`Attach at most ${UPLOADS_PER_MESSAGE} images per message.`),
      );
      break;
    }
    preparing.set(target, preparingCount(target) + 1);
    sync();
    try {
      target.push(await prepareUpload(file));
    } catch (error) {
      showError(error);
    } finally {
      if (preparingCount(target) > 1)
        preparing.set(target, preparingCount(target) - 1);
      else preparing.delete(target);
      sync();
    }
  }
}
/** Drop one pending image and release its preview. */
function removeUpload(id) {
  const index = state.files.findIndex((item) => item.id === id);
  if (index < 0) return;
  URL.revokeObjectURL(state.files[index].url);
  // Mutate in place: a batch still decoding holds a reference to this list.
  state.files.splice(index, 1);
  renderPending();
  controls();
  $("attach").focus();
}
/** Forget every pending image after a successful send. */
function clearUploads() {
  for (const upload of state.files) URL.revokeObjectURL(upload.url);
  state.files = [];
  renderPending();
}
/** Show the pending images above the message box with remove buttons. */
function renderPending() {
  const strip = $("pending-files");
  strip.replaceChildren();
  for (const upload of state.files) {
    const item = textNode("div", "", "pending-file");
    const img = document.createElement(upload.kind === 'file' ? 'span' : 'img');
    if (upload.kind === 'file') img.textContent = '▤';
    else { img.src = upload.url; img.alt = ''; }
    const name = textNode("span", upload.name, "pending-name");
    name.title = `${upload.name} · ${sizeLabel(upload.size)}`;
    const remove = textNode("button", "×", "pending-remove");
    remove.type = "button";
    remove.setAttribute("aria-label", `Remove ${upload.name}`);
    remove.onclick = () => removeUpload(upload.id);
    item.append(img, name, remove);
    strip.append(item);
  }
  for (let count = preparingCount(state.files); count > 0; count--)
    strip.append(textNode("div", "Preparing image…", "pending-file preparing"));
  strip.hidden = !state.files.length && !preparingCount(state.files);
}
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
    console.error("Attaching images failed", error);
    showError(
      new Error(
        `Could not attach the image: ${String(error?.message || error)}`,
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
  acceptFiles(event.dataTransfer.files);
});
$("message").addEventListener("input", () => {
  resizeInput();
  renderSlash();
  controls();
});
$("message").addEventListener("keydown", (event) => {
  if (slashKeydown(event)) return;
  if (
    event.key === "Enter" &&
    !event.shiftKey &&
    !event.isComposing &&
    !matchMedia("(max-width:700px)").matches
  ) {
    event.preventDefault();
    $("composer").requestSubmit();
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
/**
 * The commands of the message box, in the order of the list. `aliases` are
 * second names. A command with `codex` is Codex's own: it is sent as a message
 * with `command`, and with `takesText` it keeps the text typed after it. Every
 * other command runs a control of the page. A slash word that is not here, or
 * is not available now, goes to Codex as text.
 */
const SLASH_COMMANDS = [
  {
    name: "status",
    icon: "◔",
    aliases: ["usage"],
    description: "Show the model, space and plan",
    available: () => true,
    run: () => showStatus(),
  },
  {
    name: "compact",
    icon: "⇲",
    codex: true,
    description: "Shorten this chat",
    available: () => codexCommandReady(),
  },
  {
    name: "review",
    icon: "✓",
    codex: true,
    takesText: true,
    description: "Review the changes",
    available: () => codexCommandReady(),
  },
  {
    name: "new",
    icon: "＋",
    description: "Start a new chat",
    available: () => !$("new-chat").disabled,
    run: () => selectChat(null),
  },
  {
    name: "model",
    icon: "◇",
    aliases: ["reasoning"],
    description: "Choose model and thinking time",
    available: () => Boolean(state.catalog) && !$("picker-button").disabled,
    run: () => openPicker(),
  },
  {
    name: "fast",
    icon: "⚡",
    description: "Turn Fast on or off",
    // Listed only while the chat's model has a Fast tier.
    available: () =>
      Boolean(state.catalog) &&
      !$("picker-button").disabled &&
      effectiveFast() !== null,
    run: () => toggleFast(),
  },
  {
    name: "stop",
    icon: "■",
    description: "Stop the answer",
    available: () => !stopButton.hidden && !stopButton.disabled,
    run: () => stopButton.click(),
  },
  {
    name: "rename",
    icon: "✎",
    description: "Rename this chat",
    available: () => Boolean(savedChat()),
    run: () => openRename(state.id),
  },
  {
    name: "export",
    icon: "↗",
    aliases: ["share"],
    description: "Download this chat",
    available: () => Boolean(savedChat()),
    run: () => openShare(state.id),
  },
  {
    name: "archive",
    icon: "▤",
    description: "Archive or restore this chat",
    available: () => chatIdle(),
    run: () =>
      document.dispatchEvent(
        new CustomEvent("thread-action", {
          detail: { action: "archive", id: state.id },
        }),
      ),
  },
  {
    name: "delete",
    icon: "⌫",
    description: "Delete this chat",
    available: () => chatIdle(),
    run: () => openDelete(state.id),
  },
];
/** Open Settings with one section open and in view, as the GitHub banner does. */
async function openSettingsAt(sectionId) {
  await $("settings-button").onclick();
  openSettingsSection($(sectionId));
  $(sectionId).scrollIntoView({ block: "start" });
}
/** The open chat, also when it is too old for the loaded list; null when it is new or waits for its first start. */
function savedChat() {
  const chat = chatOf(state.id);
  return chat && chat.status !== "in_queue" ? chat : null;
}
/**
 * True when a saved chat is open and nothing is running or queued in it: the
 * same rule the chat menu uses to enable Archive and Delete.
 */
function chatIdle() {
  const chat = savedChat();
  return Boolean(
    chat &&
      !["queued", "running"].includes(chat.status) &&
      !chatWorks(state.id) &&
      !state.task?.queued_message,
  );
}
/** Whether the open chat can run a command of Codex now. Such a command takes no files, so with files it is text. */
function codexCommandReady() {
  return chatIdle() && !state.files.length;
}
const slash = { matches: [], index: 0, dismissed: null };
/**
 * Return the commands to list for a message box value: none unless the
 * whole value is "/" and one word, else every command the page can run now
 * whose name or alias starts with that word.
 */
function slashMatches(value) {
  const typed = /^\/(\S*)$/.exec(value);
  if (!typed) return [];
  const word = typed[1].toLowerCase();
  return SLASH_COMMANDS.filter(
    (command) =>
      [command.name, ...(command.aliases || [])].some((name) =>
        name.startsWith(word),
      ) && command.available(),
  );
}
/**
 * Return the runnable command a message names and the message to send for it,
 * or null for plain text. Text after the command makes the message plain text,
 * unless the command takes text.
 */
function slashCommand(value) {
  const typed = /^\/(\S+)(?:\s+([\s\S]+))?$/.exec(value.trim());
  if (!typed) return null;
  const word = typed[1].toLowerCase();
  const text = typed[2] || "";
  const command = SLASH_COMMANDS.find(
    ({ name, aliases = [], takesText, available }) =>
      [name, ...aliases].includes(word) && (!text || takesText) && available(),
  );
  // The worker reads the command word in small letters.
  return command ? { command, message: `/${command.name}${text && ` ${text}`}` } : null;
}
/** Build a command's icon; screen readers skip it and read the name. */
function slashIcon(glyph) {
  const icon = textNode("span", glyph, "slash-icon");
  icon.setAttribute("aria-hidden", "true");
  return icon;
}
/** Show or hide the command list for the message box's current text. */
function renderSlash() {
  const value = $("message").value;
  if (slash.dismissed !== null && slash.dismissed !== value)
    slash.dismissed = null;
  const previous = slash.matches[slash.index]?.name;
  slash.matches = slash.dismissed === null ? slashMatches(value) : [];
  const keep = slash.matches.findIndex((command) => command.name === previous);
  slash.index = keep >= 0 ? keep : 0;
  const list = $("slash-popover");
  list.replaceChildren();
  slash.matches.forEach((command, index) => {
    const option = textNode("div", "", "slash-option");
    option.id = `slash-${command.name}`;
    option.setAttribute("role", "option");
    option.setAttribute("aria-selected", String(index === slash.index));
    const typed = /^\/(\S*)$/.exec(value)[1];
    const name = textNode("span", "/", "slash-name");
    // Mark the letters the person typed; an alias match, such as /usa for
    // /status, marks nothing.
    const marked = command.name.startsWith(typed.toLowerCase())
      ? typed.length
      : 0;
    name.append(
      textNode("span", command.name.slice(0, marked), "slash-match"),
      document.createTextNode(command.name.slice(marked)),
    );
    option.append(
      slashIcon(command.icon),
      name,
      textNode("span", command.description, "slash-description"),
    );
    // Keep the focus, and the phone keyboard, on the message box.
    option.addEventListener("pointerdown", (event) => event.preventDefault());
    option.addEventListener("click", () => runSlash(command));
    list.append(option);
  });
  const open = slash.matches.length > 0;
  // The command list and the model and reasoning picker are never open together.
  if (open) closePicker();
  list.hidden = !open;
  $("message").setAttribute("aria-expanded", String(open));
  if (open)
    $("message").setAttribute(
      "aria-activedescendant",
      `slash-${slash.matches[slash.index].name}`,
    );
  else $("message").removeAttribute("aria-activedescendant");
}
/**
 * Run a command, if the page can still run it. A command of the page clears
 * the message box first. A command of Codex is sent like a typed message, so
 * its text stays in the box when sending fails.
 */
function runSlash(command) {
  if (!command.available()) return renderSlash();
  $("message").value = command.codex ? `/${command.name}` : "";
  slash.dismissed = command.codex ? $("message").value : null;
  // A dialog this command opens returns focus to the message box, not to a
  // row that the chat menu used earlier.
  menu.returnId = null;
  resizeInput();
  renderSlash();
  controls();
  if (command.codex) $("composer").requestSubmit();
  else command.run();
}
/**
 * Handle a key in the message box while the command list is open: the
 * arrows move the highlight, Enter or Tab runs the highlighted command and
 * Escape closes the list until the text changes. Returns true when it used
 * the key.
 */
function slashKeydown(event) {
  if ($("slash-popover").hidden || event.isComposing) return false;
  const count = slash.matches.length;
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    slash.index =
      (slash.index + (event.key === "ArrowDown" ? 1 : -1) + count) % count;
  } else if ((event.key === "Enter" && !event.shiftKey) || event.key === "Tab") {
    event.preventDefault();
    runSlash(slash.matches[slash.index]);
    return true;
  } else if (event.key === "Escape") {
    slash.dismissed = $("message").value;
  } else return false;
  event.preventDefault();
  event.stopPropagation();
  renderSlash();
  $(`slash-${slash.matches[slash.index]?.name}`)?.scrollIntoView({
    block: "nearest",
  });
  return true;
}
$("message").addEventListener("blur", () => {
  if (!$("slash-popover").hidden) {
    slash.dismissed = $("message").value;
    renderSlash();
  }
});
$("message").addEventListener("focus", () => {
  slash.dismissed = null;
  renderSlash();
});
