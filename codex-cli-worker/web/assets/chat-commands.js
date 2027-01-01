"use strict";
// Pending image uploads for the message box, the editor of a waiting message, and the slash commands: their table, the list above the box, and its keys, blur and focus.
// Loads right after chat-compose.js, whose handlers use the names below only once every script has loaded.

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
/** Return a unique id for a pending upload; crypto.randomUUID is absent on plain http pages. */
function uploadId() {
  return typeof globalThis.crypto?.randomUUID === "function"
    ? globalThis.crypto.randomUUID()
    : `${Date.now()}-${Math.random()}`;
}
// The document kinds the worker takes (DOCUMENT_SUFFIXES in uploads.py).
const DOCUMENT_NAME = /\.(txt|md|ya?ml|json|csv|log|py|js|html|css|xml|pdf)$/i;
// A still picture above either limit goes in as a smaller JPEG.
const PHOTO_MAX_EDGE = 1999;
const PHOTO_MAX_BYTES = 1024 * 1024;
/** Whether a dropped file is a picture: by its type, or by its first bytes when the browser gives no type. */
async function isPicture(file) {
  if (file.type) return file.type === "image/jpg" || UPLOAD_TYPES.includes(file.type);
  const head = await file.slice(0, 12).arrayBuffer().catch(() => new ArrayBuffer(0));
  return /^(\x89PNG\r\n\x1a\n|\xff\xd8\xff|GIF8[79]a|RIFF[^]{4}WEBP)/.test(
    String.fromCharCode(...new Uint8Array(head)),
  );
}
/** Whether a picture can move, which a JPEG would lose. Every GIF counts as one that can. */
async function isAnimated(file) {
  const bytes = new Uint8Array(await file.arrayBuffer());
  const tag = (at) => String.fromCharCode(...bytes.subarray(at, at + 4));
  if (tag(0) === "GIF8") return true;
  if (tag(8) === "WEBP") return tag(12) === "VP8X" && Boolean(bytes[20] & 2);
  if (tag(0) !== "\x89PNG") return false;
  // The chunk that announces an animated PNG stands before the pixels.
  const view = new DataView(bytes.buffer);
  for (let at = 8; at + 8 <= bytes.length; at += 12 + view.getUint32(at)) {
    if (tag(at + 4) === "acTL") return true;
    if (tag(at + 4) === "IDAT") return false;
  }
  return false;
}
/** JPEG step-down adapted from Parlor release/v0.5, parlor_room/web/lib/pictures.js (MIT). */
async function smallerPhoto(bitmap) {
  const longest = Math.max(bitmap.width, bitmap.height);
  for (let edge = Math.min(PHOTO_MAX_EDGE, longest); edge >= 1; edge *= 0.75) {
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round((bitmap.width * edge) / longest));
    canvas.height = Math.max(1, Math.round((bitmap.height * edge) / longest));
    const pen = canvas.getContext("2d");
    if (!pen) return null;
    pen.imageSmoothingQuality = "high";
    // A JPEG has no clear parts: without a ground they would turn black.
    pen.fillStyle = "white";
    pen.fillRect(0, 0, canvas.width, canvas.height);
    pen.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    for (const quality of [0.85, 0.7]) {
      const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", quality));
      if (!blob) return null;
      if (blob.size < PHOTO_MAX_BYTES) return blob;
    }
  }
  return null;
}
/**
 * Check one file and return its pending entry. A picked document (documentUpload) and a dropped file with the name
 * of one go in as a file. A large still picture goes in as a smaller copy; every other picture passes through.
 */
async function prepareUpload(file) {
  if (file.documentUpload || (file.droppedUpload && DOCUMENT_NAME.test(file.name))) {
    const label = file.name || "The selected file";
    if (!file.size) {
      const bytes = await file.arrayBuffer().catch(() => null);
      if (!bytes?.byteLength) throw new Error(`${label} is empty or could not be read.`);
      file = new File([bytes], file.name || 'document.txt', {type:file.type});
    }
    if (file.size > UPLOAD_MAX_BYTES) throw new Error(`${label} is larger than ${UPLOAD_MAX_BYTES / (1024 * 1024)} MB.`);
    if (!DOCUMENT_NAME.test(file.name))
      throw new Error(`${label} was left out: choose a text, source, configuration or PDF file.`);
    return {id: uploadId(), name:file.name, size:file.size, blob:file, kind:'file', url:''};
  }
  if (file.droppedUpload && !(await isPicture(file)))
    throw new Error(
      `${file.name || "This file"} was left out: only text, source, configuration and PDF files and PNG, JPEG, GIF and WebP images can go in.`,
    );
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
    // Turned as the photo says. An older browser does not know the option.
    bitmap = await createImageBitmap(file, { imageOrientation: "from-image" }).catch(() =>
      createImageBitmap(file),
    );
  } catch {
    bitmap = null; // Undecodable here; the worker still verifies the bytes.
  }
  if (bitmap) {
    try {
      const large =
        Math.max(bitmap.width, bitmap.height) > PHOTO_MAX_EDGE || file.size > PHOTO_MAX_BYTES;
      // Moving pictures keep all their frames and remain subject to the worker's size limit.
      if (large && !(await isAnimated(file))) {
        const smaller = await smallerPhoto(bitmap);
        if (smaller) {
          blob = smaller;
          name = `${name.replace(/\.[^.]+$/, "")}.jpg`;
        }
      }
    } catch {
      // If conversion is unavailable, let the worker validate the original.
    } finally {
      bitmap.close();
    }
  }
  if (blob.size > UPLOAD_MAX_BYTES)
    throw new Error(
      `${file.name || "This image"} is larger than ${UPLOAD_MAX_BYTES / (1024 * 1024)} MB.`,
    );
  return {
    id: uploadId(),
    name,
    size: blob.size,
    blob,
    url: URL.createObjectURL(blob),
  };
}
// Files still being read, decoded or resized, keyed by the pending list they belong to.
const preparing = new Map();
/** Count the files still being prepared for a pending list. */
function preparingCount(list) {
  return preparing.get(list) || 0;
}
/** Add chosen, dropped, or pasted files to the pending list after checks. */
async function addUploads(fileList) {
  const files = Array.from(fileList || []).filter(Boolean);
  if (!files.length) return;
  if (state.busy) {
    showError(new Error("Wait for the current message to finish sending, then attach the file."));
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
  // Every file of the batch that stays out is named, so a later reason does not replace an earlier one.
  const reasons = [];
  const left = [];
  const sayLeft = () =>
    showError(
      [
        ...reasons,
        ...(left.length
          ? [`A message takes at most ${UPLOADS_PER_MESSAGE} files and images. Left out: ${left.join(", ")}.`]
          : []),
      ].join(" "),
    );
  for (const file of files) {
    if (target.length + preparingCount(target) >= UPLOADS_PER_MESSAGE) {
      left.push(file.name || "a file without a name");
      sayLeft();
      continue;
    }
    preparing.set(target, preparingCount(target) + 1);
    sync();
    try {
      target.push(await prepareUpload(file));
    } catch (error) {
      reasons.push(String(error?.message || error));
      sayLeft();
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
    const size = textNode("span", sizeLabel(upload.size), "pending-size");
    size.style.flexShrink = "0"; // A long name is cut; the size stays whole.
    item.append(img, name, size, remove);
    strip.append(item);
  }
  for (let count = preparingCount(state.files); count > 0; count--)
    strip.append(textNode("div", "Preparing file…", "pending-file preparing"));
  strip.hidden = !state.files.length && !preparingCount(state.files);
}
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
/** Open Settings with one section open and in view. */
async function openSettingsAt(sectionId) {
  return openAccountItem(sectionId);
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
      !chatQueued(state.id),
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
function slashCommand(value, { includeUnavailable = false } = {}) {
  const typed = /^\/(\S+)(?:\s+([\s\S]+))?$/.exec(value.trim());
  if (!typed) return null;
  const word = typed[1].toLowerCase();
  const text = typed[2] || "";
  const command = SLASH_COMMANDS.find(
    ({ name, aliases = [], takesText, available }) =>
      [name, ...aliases].includes(word) && (!text || takesText) && (includeUnavailable || available()),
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

/** Open the editor for a waiting message, starting from its current text. */
function startEdit(entry) {
  const text = entry.message || "";
  state.edit = { id: entry.queue_id, taskId: state.id, text, original: text, saving: false };
  showError(null);
  renderTask(true);
}
/** Close the editor and keep the waiting message as it was. */
function cancelEdit() {
  if (state.edit?.saving) return;
  state.edit = null;
  renderTask(true);
}
/** Save the edited text of a waiting message. */
async function saveEdit() {
  const edit = state.edit;
  const message = edit?.text.trim();
  if (!message || edit.saving) return;
  edit.saving = true;
  renderTask(true);
  showError(null);
  try {
    await api(`queue/${encodeURIComponent(edit.id)}`, { message });
    if (state.edit === edit) state.edit = null;
  } catch (error) {
    edit.saving = false;
    // A chat switch closes the editor, and a 404 means the message started: both keep the text as a draft.
    const closed = state.edit !== edit;
    if (closed || error.status === 404) recoverQueuedEdit(edit);
    if (error.status !== 404)
      showError(closed && edit.text !== edit.original
        ? new Error(`Your edit was not saved. It is in the message box of its chat. ${error.message || ""}`.trim())
        : error);
    if (state.id === edit.taskId) renderTask(true);
  }
  await reloadQueue();
}
