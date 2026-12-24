"use strict";
// The slash commands of the message box: their table, the list above the box, and its keys, blur and focus.
// Loads right after chat-compose.js, whose handlers use the names below only once every script has loaded.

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
