"use strict";
// The Settings window and the account lines: usage, attention notes, the integration line, the sections,
// text size, the ChatGPT sign-in, GitHub, remote control, the app configuration and pairing. Loads after chat-core.js.
let usageLoading = false;
// The last sign-in state and reads behind the ChatGPT details in Settings; see renderChatgptDetails.
// changes counts the sign-in changes, so that a usage read can tell it was asked for an earlier account.
const chatgptAccount = { auth: null, status: null, signedIn: null, changes: 0 };
/** Show the text in its element; without text the element hides. */
function showTextOrHide(id, text) {
  $(id).textContent = text || "";
  $(id).hidden = !text;
}
/** Put the nodes in their element; without a node the element hides. */
function showNodesOrHide(id, nodes) {
  $(id).replaceChildren(...nodes);
  $(id).hidden = !nodes.length;
}
/** The terms and values of a details list, from its rows. */
const detailNodes = (rows) => rows.flatMap(([term, value]) => [textNode("dt", term), textNode("dd", value)]);
/**
 * Show the quota left for the five-hour and weekly limits as a figure and a bar, with the reset time as a tooltip, and
 * the plan line under them. A limit the account does not report reads Unknown, one with a bad value Unavailable, and a
 * note says when the quota is stale or missing, with the worker's reason when it gives one.
 */
function renderUsage(usage, planType) {
  // An account can lack either limit, and the worker may have no quota data at all.
  usage = usage || {};
  // The worker's percentages already represent quota left, not quota used.
  for (const [id, key] of [["usage-five-hour", "five_hour"], ["usage-weekly", "weekly"]]) {
    const raw = usage[`${key}_percent`];
    const percent = typeof raw === "number" || (typeof raw === "string" && raw.trim()) ? Number(raw) : NaN;
    const valid = Number.isFinite(percent) && percent >= 0 && percent <= 100;
    // An empty field in a good read means the account has no such window.
    const unreported = usage.status === "ok" && (raw === undefined || raw === null || raw === "");
    $(id).textContent = valid ? `${percent}% left` : unreported ? "Unknown" : "Unavailable";
    // The bar is as long as the quota left, turns red below 5%, and is an outline without a value.
    const bar = $(`${id}-bar`);
    bar.style.width = valid ? `${percent}%` : "0";
    bar.parentElement.classList.toggle("low", valid && percent < 5);
    bar.parentElement.classList.toggle("unknown", !valid);
    const reset = dateLabel(usage[`${key}_reset_at`], true) || usage[`${key}_reset`];
    $(id).title = bar.parentElement.title = valid && reset ? `Resets ${reset}` : "";
  }
  showTextOrHide("usage-note", usage.status === "deferred" ? "Last known quota; refreshes after the task finishes."
    : usage.status === "ok" ? "" : usage.error || "Quota is currently unavailable.");
  $("usage-plan").textContent = planLine(usage, planType);
}
/** A reset time short enough for the side bar: the weekday and the time. */
function shortResetLabel(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" });
}
/** The plan type the worker reports, capitalized ("Pro"), or "" when it reports none. */
function planName(planType) {
  const plan = typeof planType === "string" ? planType.trim() : "";
  return plan && `${plan[0].toUpperCase()}${plan.slice(1)}`;
}
/**
 * The plan line under the quota bars, for example "Pro plan · Weekly resets Mon 9:00 AM · 5h resets 2:30 PM". The plan
 * is information only; a reset time shows only for a window the read reported.
 */
function planLine(usage, planType) {
  const plan = planName(planType);
  const parts = [plan ? `${plan} plan` : "Plan unknown"];
  for (const [key, name] of [["weekly", "Weekly"], ["five_hour", "5h"]]) {
    const reset = shortResetLabel(usage[`${key}_reset_at`]) || usage[`${key}_reset`];
    if (usage[`${key}_percent`] !== undefined && usage[`${key}_percent`] !== "" && reset)
      parts.push(`${name} resets ${reset}`);
  }
  return parts.join(" · ");
}
/*
 * The three rows at the foot of the side bar: Codex (the ChatGPT sign-in), GitHub and Remote (the ChatGPT app
 * connection). Each shows one word or two and a dot: ready, starting, needs-owner, error or off.
 */
function setFootRow(id, dot, text) {
  $(id).dataset.state = dot;
  $(id.replace("-row", "-summary")).textContent = text;
}
/*
 * The warning symbol on the Settings icon, and on a phone on the menu buttons: yellow for an approval or a schedule
 * proposal that waits, red for a sign-out; red wins. Each part of the page reports what it last read with
 * noteAttention, from the polls it already runs. GitHub ("expired" or "revoked", not "disconnected") and Remote
 * ("error", only while its switch is on) count only a sign-out the owner did not ask for. ChatGPT not signed in, or its
 * status unreadable, is the one red the owner cannot dismiss: no chat can run without it.
 *
 * Dismiss hides the warnings shown at that moment. A warning comes back when something new happens: a new approval or
 * proposal, or a sign-out after the account was working again. Dismissed keys live in this page only.
 */
const attention = { chatgpt: "", github: "", remote: false, approvals: [], proposals: [], dismissed: new Set() };
/** Every warning in the reported state, each with a key that changes when something new happens. */
function attentionWarnings(parts) {
  const warnings = [];
  const warn = (key, level, label, dismissible = true) => warnings.push({ key, level, label, dismissible });
  if (parts.chatgpt === "signed-out") warn("chatgpt", "red", "ChatGPT signed out", false);
  if (parts.chatgpt === "unavailable") warn("chatgpt", "red", "ChatGPT unavailable", false);
  if (["expired", "revoked"].includes(parts.github)) warn(`github:${parts.github}`, "red", "GitHub signed out");
  if (parts.remote) warn("remote", "red", "Remote disconnected");
  for (const id of parts.approvals) warn(`approval:${id}`, "yellow", "Approval waiting");
  for (const id of parts.proposals) warn(`proposal:${id}`, "yellow", "Schedule proposal waiting");
  return warnings;
}
/** The warnings to show: those not dismissed, plus the red that cannot be dismissed. */
function shownWarnings(warnings, dismissed) {
  return warnings.filter((warning) => !warning.dismissible || !dismissed.has(warning.key));
}
/** Draw the warning from the state each part last reported. */
function showAttention() {
  const warnings = attentionWarnings(attention);
  // A key that is gone is no longer dismissed, so the same thing coming back counts as new.
  const current = new Set(warnings.map((warning) => warning.key));
  for (const key of attention.dismissed) if (!current.has(key)) attention.dismissed.delete(key);
  const shown = shownWarnings(warnings, attention.dismissed);
  const level = shown.some((warning) => warning.level === "red") ? "red" : shown.length ? "yellow" : "";
  const label = [...new Set(shown.map((warning) => warning.label))].join(", ");
  if (level) document.body.dataset.attention = level;
  else delete document.body.dataset.attention;
  $("attention-label").textContent = label;
  for (const id of ["settings-button", "menu", "phone-history"]) $(id).title = label;
  $("attention-dismiss").hidden = !shown.some((warning) => warning.dismissible);
}
/** Record what one part of the page read (chatgpt, github, remote, approvals or proposals), then redraw. */
function noteAttention(part, value) {
  attention[part] = value;
  showAttention();
}
$("attention-dismiss").onclick = () => {
  for (const warning of shownWarnings(attentionWarnings(attention), attention.dismissed))
    if (warning.dismissible) attention.dismissed.add(warning.key);
  showAttention();
};
/** Open Settings at one part of Accounts and connections, as a foot row or a banner asks. */
async function openAccountItem(sectionId) {
  await $("settings-button").onclick();
  openSettingsSection($(sectionId));
  $(sectionId).scrollIntoView({ block: "start" });
}
for (const id of ["codex-status-row", "github-status-row", "remote-status-row"])
  $(id).onclick = () => openAccountItem($(id).dataset.section);
// Where the line at the top of the chat sends someone to install the integration.
const INTEGRATION_INSTALL_URL = "https://github.com/fatherdoctor/ha_codex#installation";
/**
 * Show a line at the top of the chat while the Codex integration is not installed, is older than the worker needs, or
 * is not in touch with the worker. Any other state hides the line.
 */
function renderIntegration(integration) {
  const notice = $("integration-notice");
  const state = integration?.state;
  const minimum = integration?.minimum_version;
  let reason = "";
  if (state === "not_installed") reason = "is not installed.";
  else if (state === "outdated")
    reason = `is out of date. Update it${minimum ? ` to ${minimum} or newer` : ""}, then restart Home Assistant.`;
  else if (state === "not_connected")
    reason = "is installed but not connected. Restart Home Assistant, then add Codex under Settings > Devices & services.";
  // The status is read every minute. An unchanged line is left alone, so that
  // a screen reader does not announce it again.
  const signature = reason ? `${state} ${minimum || ""}` : "";
  if (notice.dataset.shown !== signature) {
    notice.dataset.shown = signature;
    notice.replaceChildren();
    if (reason) {
      notice.append(`Some features are not available because the Codex integration ${reason}`);
      if (state === "not_installed") notice.append(" ", outsideLink("How to install it", INTEGRATION_INSTALL_URL));
    }
  }
  notice.hidden = !reason;
}
/**
 * Fetch the worker status, show its quota and the state of the Codex integration, and reload the chat options.
 * polls.usage runs it every minute while the page is shown. A failed check shows the quota as unavailable and leaves
 * the integration line as it is. A reply to a read that started before a change of ChatGPT sign-in is dropped, and
 * the status is read again.
 */
async function loadUsage() {
  if (usageLoading) return;
  usageLoading = true;
  const changes = chatgptAccount.changes;
  try {
    const data = await api("status");
    if (changes !== chatgptAccount.changes) return;
    document.dispatchEvent(new CustomEvent("worker-status", { detail: data }));
    renderUsage(data.codex_usage, data.account_access?.plan_type);
    renderIntegration(data.integration);
    showTextOrHide("codex-access", data.account_access?.message); // Whether a turn has confirmed Codex access.
    chatgptAccount.status = data;
    renderChatgptDetails();
    // The quota check also tells the worker which model Codex picks when the add-on names none.
    // Not awaited: the quota shown must not depend on it.
    if (state.catalog) loadChatOptions(true);
  } catch (_) {
    if (changes !== chatgptAccount.changes) return;
    renderUsage();
    showTextOrHide("codex-access", "Codex access could not be checked.");
    // A failed read drops the plan and quota rows rather than keep stale ones.
    chatgptAccount.status = null;
    renderChatgptDetails();
  } finally {
    usageLoading = false;
    // The read was for the account before the change: read again for the account now signed in.
    if (changes !== chatgptAccount.changes) loadUsage();
  }
}
poll("usage", loadUsage, () => 60000);
/*
 * A model, level or Fast choice made while the open chat works is held on the page (saveSelection in chat-compose.js),
 * because the worker refuses it then. Once the chat is free, the held choice is saved on the chat, so the worker has
 * what the chip shows, also after a reload. When that save fails, the chip shows the worker's choice again.
 */
const heldChoices = new Set(); // The ids of the chats with a held choice.
let choiceSaving = false; // state.settingsBusy at the last chat-view event, to see a save start.
/** Whether two chat settings hold the same choice; a missing value follows the add-on, as null does. */
function sameChoice(one, other) {
  return ["model", "reasoning_effort", "fast"].every((key) => (one?.[key] ?? null) === (other?.[key] ?? null));
}
/**
 * Note a choice that saveSelection sends while the chat works, and save it once the chat is free. Only such a choice
 * counts: any other difference comes from another tab or device, and this page must not overwrite it.
 */
function followHeldChoice() {
  const starts = state.settingsBusy && !choiceSaving;
  choiceSaving = state.settingsBusy;
  const { id, task } = state;
  if (!id || !task) return;
  const choice = state.chatSettings.get(id);
  if (!choice || sameChoice(choice, task.chat_settings)) heldChoices.delete(id);
  else if (starts && chatWorking()) heldChoices.add(id);
  // A moment later, so that the control that made the choice has its focus back first.
  if (heldChoices.has(id) && !chatWorking() && !choiceLocked()) setTimeout(saveHeldChoice);
}
/** Save the open chat's held choice, unless the chat works again or its choices are locked. */
async function saveHeldChoice() {
  const { id, task } = state;
  const choice = state.chatSettings.get(id);
  if (!heldChoices.has(id) || !task || !choice || chatWorking() || choiceLocked()) return;
  heldChoices.delete(id);
  const focused = document.activeElement;
  const onModel = $("model-options").contains(focused);
  // saveSelection goes back to the choice it finds here when the save fails, so that must be the worker's.
  state.chatSettings.set(id, task.chat_settings || NO_SELECTION);
  await saveSelection(choice);
  // The save disabled the panel's controls, which takes the focus away.
  if (!pickerOpen() || document.activeElement !== document.body) return;
  if (onModel) focusModel();
  else focused.focus();
}
document.addEventListener("chat-view", followHeldChoice);
// The list says which chat works. Read it as soon as the open chat's answer ends, not at the next refresh, so that a
// choice made right after the answer is saved at once.
document.addEventListener("chat-exchange-end", () => {
  if (state.id && state.active === state.id) loadList().catch(() => {}); // The refresh reports worker problems.
});
/*
 * Settings sections start collapsed (add-on 0.3.2). Each section's first heading becomes a button with the title and a
 * one-line status; the rest of the section opens under it on tap. A section that needs the owner says so in its
 * header, so nothing important hides in a closed section. One top-level section is open at a time.
 */
function collapseSettingsSections() {
  // Sections marked data-own-dialog move to a dialog of their own (studio.js) and stay open there.
  const sections = document.querySelectorAll("#settings > section:not([data-own-dialog]), #accounts-section > section");
  sections.forEach((section, index) => {
    const heading = section.querySelector(":scope > h3, :scope > h4");
    if (!heading || heading.querySelector(".settings-toggle")) return;
    const body = textNode("div", "", "settings-body");
    body.id = `${section.id || `settings-section-${index}`}-body`;
    body.hidden = true;
    while (heading.nextSibling) body.append(heading.nextSibling);
    section.append(body);
    const toggle = textNode("button", "", "settings-toggle");
    toggle.type = "button";
    toggle.setAttribute("aria-expanded", "false");
    toggle.setAttribute("aria-controls", body.id);
    toggle.append(textNode("span", heading.textContent.trim(), "settings-title"), textNode("span", "", "settings-status"));
    toggle.onclick = () => openSettingsSection(section, toggle.getAttribute("aria-expanded") !== "true");
    heading.replaceChildren(toggle);
  });
}
/**
 * Open or close one settings section. Opening a part, such as GitHub, opens the section that holds it too.
 * Opening a top-level section closes the other top-level sections, so one is open at a time.
 */
function openSettingsSection(section, open = true) {
  const toggle = section.querySelector(":scope > :is(h3, h4) > .settings-toggle");
  const body = section.querySelector(":scope > .settings-body");
  if (!toggle || !body) return;
  toggle.setAttribute("aria-expanded", String(open));
  body.hidden = !open;
  const parent = section.parentElement?.closest("#settings section");
  if (open && parent) openSettingsSection(parent);
  if (open && !parent) closeOtherSettingsSections(section);
}
/** Close every top-level settings section except the one given. Parts inside a closed section keep their state. */
function closeOtherSettingsSections(keep) {
  for (const other of document.querySelectorAll("#settings > section")) {
    if (other !== keep) openSettingsSection(other, false);
  }
}
/** Put a one-line status in a section's header; attention marks one that needs the owner. */
function setSectionStatus(sectionId, text, attention = false) {
  const section = $(sectionId);
  const status = section?.querySelector(":scope > :is(h3, h4) > .settings-toggle .settings-status");
  if (!status) return;
  status.textContent = text;
  section.classList.toggle("needs-attention", Boolean(attention));
}
/*
 * Accounts and connections holds three parts. Its header joins a few words for each part, for example "ChatGPT signed
 * in · GitHub not connected · app off". When a part needs the owner, the header is marked and names only those parts.
 */
const accountParts = {
  "chatgpt-section": { label: "ChatGPT", word: "", attention: false },
  "github-section": { label: "GitHub", word: "", attention: false },
  "app-pairing-section": { label: "app", word: "", attention: false },
};
/** Record one part's short state and redraw the Accounts and connections header. */
function setAccountPart(sectionId, word, attention = false) {
  accountParts[sectionId].word = word;
  accountParts[sectionId].attention = Boolean(attention);
  const parts = Object.values(accountParts).filter((part) => part.word);
  // When a part needs the owner, the header names only those parts, so it stays short and plain.
  const waiting = parts.filter((part) => part.attention);
  const words = (waiting.length ? waiting : parts).map((part) => `${part.label} ${part.word}`).join(" · ");
  setSectionStatus("accounts-section", words, waiting.length > 0);
}
collapseSettingsSections();
setSectionStatus("workspace-section", "AGENTS.md");
const TEXT_SIZES = ["normal", "larger", "largest"];
const TEXT_SIZE_KEY = "codex-text-size";
/**
 * Show the page at one of the three text sizes and tick that choice in Settings. The stylesheet multiplies every font
 * size by --text-scale, which the data-text-size attribute on the root sets. With save, remember the choice on this
 * device for the next visit. Normal is saved too: with nothing saved, a touch screen starts at Larger.
 */
function setTextSize(value, save = false) {
  const size = TEXT_SIZES.includes(value) ? value : "normal";
  if (size === "normal") delete document.documentElement.dataset.textSize;
  else document.documentElement.dataset.textSize = size;
  for (const input of document.querySelectorAll("input[data-text-size-choice]"))
    input.checked = input.value === size;
  setSectionStatus("text-size-section", size[0].toUpperCase() + size.slice(1));
  if (save) keepOnDevice(TEXT_SIZE_KEY, size);
}
// text-size.js has already set the size of this visit on the root, from the saved choice or the device.
setTextSize(document.documentElement.dataset.textSize);
for (const input of document.querySelectorAll("input[data-text-size-choice]"))
  input.addEventListener("change", () => setTextSize(input.value, true));
/*
 * The time left on a sign-in code. The worker sends the seconds left, by its own clock; the page counts down from
 * when that reply arrived, so a phone with a wrong clock still shows the right time. One poll, codeTimes, serves
 * every countdown on the page and ends when the last card has left it.
 */
const codeDeadlines = new Map();
/**
 * Build the expiry line and the hidden "Get a new code" button for a card; nothing when the time is unknown. kind
 * ("chatgpt" or "github") lets a later status reply set the time again; see followCodeTime. words turns the seconds
 * left into the sentence shown. onEnd is called when the countdown finds that the time is over.
 */
function codeExpiry(secondsLeft, getNewCode, kind, words = clockWords, onEnd = () => {}) {
  if (typeof secondsLeft !== "number" || !Number.isFinite(secondsLeft)) return [];
  const line = textNode("p", "", "muted signin-expiry");
  const button = textNode("button", "Get a new code");
  button.type = "button";
  button.hidden = true;
  // Only a ChatGPT request can fail here: newGithubCode shows its own errors.
  button.onclick = () => busyAction(button, getNewCode, chatgptSignInError);
  const entry = { deadline: performance.now() + secondsLeft * 1000, button, kind, words, onEnd };
  codeDeadlines.set(line, entry);
  showCodeTime(line, entry);
  if (!polls.codeTimes.waiting) polls.codeTimes.after(1000);
  return [line, button];
}
/**
 * Set the time left on the shown codes of one kind from the worker's latest reply. The card is built once per code,
 * and the page's own count can stop while a phone sleeps, so each status reply corrects it.
 */
function followCodeTime(kind, secondsLeft) {
  if (typeof secondsLeft !== "number" || !Number.isFinite(secondsLeft)) return;
  for (const [line, entry] of codeDeadlines) {
    if (entry.kind !== kind) continue;
    entry.deadline = performance.now() + secondsLeft * 1000;
    showCodeTime(line, entry);
  }
}
/** The time left on a sign-in card, to the second. */
function clockWords(left) {
  return `The code expires in ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}.`;
}
/** The time left on the sign-in page, in whole minutes. */
function minuteWords(left) {
  const minutes = Math.floor(left / 60);
  const time = minutes > 1 ? `${minutes} more minutes` : minutes === 1 ? "1 more minute" : "less than a minute";
  return `Waiting for ChatGPT. The code works for ${time}.`;
}
/** Show the time left on one code; an expired code says so and offers a new one. True when the time is over. */
function showCodeTime(line, { deadline, button, words }) {
  const left = Math.max(0, Math.round((deadline - performance.now()) / 1000));
  const expired = left === 0;
  line.textContent = expired ? "This code has expired. Get a new code to sign in." : words(left);
  line.classList.toggle("signin-expired", expired);
  button.hidden = !expired;
  return expired;
}
/** Update every countdown on the page; a card that left the page is forgotten. */
function showCodeTimes() {
  for (const [line, entry] of codeDeadlines) {
    if (!line.isConnected) codeDeadlines.delete(line);
    else if (showCodeTime(line, entry)) entry.onEnd();
  }
}
poll("codeTimes", showCodeTimes, () => (codeDeadlines.size ? 1000 : null), { whileHidden: true });
/** Show a failed sign-in request where the person looks: in Settings, on the sign-in page or above the message box. */
function chatgptSignInError(error) {
  if ($("settings").open) return settingsError(error);
  if ($("signin-page").hidden) return showError(error);
  showTextOrHide("signin-error", String(error.message || error));
}
/** Replace a waiting ChatGPT sign-in with a new one, for a code that expired. */
async function newChatgptCode() {
  await api("auth/cancel", {});
  await startChatgptSignIn();
}
// What the sign-in card shows now; the card is rebuilt only when this changes,
// so a code being read or a QR being scanned never jumps under the user's thumb.
let shownLogin = null;
/** The address of the ChatGPT sign-in page, or "" unless the worker sent an https one. */
function chatgptSignInUrl(auth) {
  if (!auth.verification_url) return "";
  const url = new URL(auth.verification_url, location.href);
  return url.protocol === "https:" ? url.href : "";
}
/** A sign-in code in large letters, read out letter by letter after its name. */
function signInCode(text, name = "Sign-in code") {
  const code = textNode("p", text, "signin-code");
  code.setAttribute("aria-label", `${name} ${text.split("").join(" ")}`);
  return code;
}
/** A link that opens a page outside the app in a new tab. */
function outsideLink(text, href, className) {
  const link = textNode("a", text, className);
  link.href = href;
  link.target = "_blank";
  link.rel = "noreferrer noopener";
  return link;
}
/**
 * The main action beside a sign-in code, and the line that says what it did. A real link, so no pop-up blocker stops
 * it. The copy starts first, inside the same press. Both parts are signin-live: they go when the code runs out (chat.css).
 */
function copyCodeLink(label, url, code, className) {
  const copied = textNode("p", "", "signin-copied signin-live");
  copied.setAttribute("role", "status");
  const link = outsideLink(label, url, `${className} signin-live`);
  link.addEventListener("click", async () => {
    copied.textContent = (await copyCodeText(code)) ? "Code copied" : "Copy the code";
  });
  return [link, copied];
}
/**
 * Build the sign-in card: the code in large letters that stay put until the sign-in ends or is canceled, the link to
 * the sign-in page, and the QR code of the same page. The link comes first, so a phone shows it without a scroll.
 */
function signInCard(auth) {
  const card = textNode("div", "", "signin-card");
  const url = chatgptSignInUrl(auth);
  if (url) card.append(outsideLink("Open the ChatGPT sign-in page", url, "signin-link"));
  if (auth.user_code) card.append(signInCode(auth.user_code), ...codeExpiry(auth.expires_in, newChatgptCode, "chatgpt"));
  else card.append(textNode("p", "Waiting for the sign-in code…", "muted"));
  if (auth.qr_path) card.append(signInQr(auth.qr_path, "QR code that opens the ChatGPT sign-in page"));
  return card;
}
/** The QR code of a sign-in page, in a fold that starts closed on a phone: a phone cannot scan its own screen. */
function signInQr(src, alt, label = "Show QR code") {
  const img = Object.assign(document.createElement("img"), { src, alt, className: "signin-qr", width: 220, height: 220 });
  const fold = textNode("details", "", "disclosure signin-qr-fold");
  fold.open = !matchMedia("(max-width:700px)").matches;
  fold.append(textNode("summary", label), img);
  return fold;
}
/*
 * The sign-in page takes the place of the chat while the assistant is not signed in and there is no saved chat, and
 * after "Sign in again". With saved chats, one line above the message box says that the sign-in ended, and the chat
 * and the draft stay. The code comes from the worker's status each time and is never saved here; this device
 * remembers only that step 1 was done, that "Sign in again" was pressed and whether it was signed in last time.
 */
const CHATGPT_SECURITY_URL = "https://chatgpt.com/#settings/Security";
const SIGNIN_SETTING_KEY = "codex-signin-setting-done";
const SIGNIN_AGAIN_KEY = "codex-signin-again";
const SIGNED_IN_MARK = "codex-signed-in"; // Read in the head of index.html, before the page draws.
const SIGNIN_DONE_MS = 1500;
/** Whether this device remembers a yes under the key. */
function deviceMark(key) {
  try {
    return localStorage.getItem(key) === "1";
  } catch (_) {
    return false; // Storage may be disabled: the mark then lasts until a reload.
  }
}
/** Keep a value on this device for the next visit; an empty one is removed. */
function keepOnDevice(key, value) {
  try {
    if (value) localStorage.setItem(key, value);
    else localStorage.removeItem(key);
  } catch (_) {
    /* Storage may be disabled: the value lasts until the page is reloaded. */
  }
}
const signinPage = {
  auth: null, // The worker's last answer.
  savedChats: null, // Whether the worker has any chat, archived ones too; null while it must be asked.
  endedCode: "", // The code whose countdown ended on this page; the worker can still report it as waiting.
  settingDone: deviceMark(SIGNIN_SETTING_KEY),
  again: deviceMark(SIGNIN_AGAIN_KEY),
  back: false, // Back was pressed on step 2: step 1 shows although a code waits.
  shown: "", // What the page shows now, so that a poll never rebuilds a code being read or copied.
  focus: false, // A press asked for the next view, which then takes the focus.
  doneTimer: 0,
};
function setSigninSettingDone(done) {
  signinPage.settingDone = done;
  signinPage.back = !done;
  keepOnDevice(SIGNIN_SETTING_KEY, done ? "1" : "");
}
function setSigninAgain(again) {
  signinPage.again = again;
  keepOnDevice(SIGNIN_AGAIN_KEY, again ? "1" : "");
}
/** End the wait that index.html starts: the chat shows, unless the sign-in page has taken its place. */
function showChatColumn() {
  delete document.documentElement.dataset.signinWait;
}
/**
 * Ask the worker once whether there is a saved chat, unless the list already shows one. A failed read changes nothing,
 * so the next check asks again.
 */
async function readSavedChats() {
  if (signinPage.savedChats !== null || state.chats.length || state.queue.length) return;
  const data = await api("tasks?summary=true&limit=1").catch(() => null);
  // Without an answer it is not known: the chat stays, with the line above the message box.
  if (data) signinPage.savedChats = Boolean(data.total || data.tasks?.length);
}
// A chat in the list makes the earlier answer old: when the last chat is deleted, the worker is asked again.
document.addEventListener("chat-view", () => {
  if (state.chats.length || state.queue.length) signinPage.savedChats = null;
});
/** True unless the worker said that there is no chat. */
function hasSavedChats() {
  return state.chats.length > 0 || state.queue.length > 0 || signinPage.savedChats !== false;
}
/** A sign-in that runs; the worker needs a moment before it reports a new one as pending. */
function signInRuns(auth) {
  return Boolean(auth.pending) || ["queued", "starting"].includes(auth.status);
}
/** A code that still waits at the worker although its time is over, by the worker's count or by the page's. */
function signinCodeEnded(auth) {
  return signInRuns(auth) && Boolean(auth.user_code)
    && (auth.expires_in === 0 || auth.user_code === signinPage.endedCode);
}
/** Step 2 once the setting is on. A code that waits or failed was asked for, so it is step 2 as well. */
function signinStep(auth) {
  if (signinPage.back) return 1;
  return signinPage.settingDone || signInRuns(auth) || auth.status === "failed" ? 2 : 1;
}
/** Put the page in place of the messages and the message box, or give them back. */
function showSigninPage(show) {
  if ($("signin-page").hidden !== show) return;
  $("signin-page").hidden = !show;
  $("messages").hidden = show;
  document.querySelector(".compose-area").hidden = show;
  if (show) return;
  // The next visit draws the page afresh. A hidden box has no height to measure, so a draft is measured again.
  signinPage.shown = "";
  resizeInput();
}
/** Draw the page or the line from the worker's last answer. */
function renderSigninPage() {
  const auth = signinPage.auth;
  if (!auth) return;
  if (auth.codex_login?.status_ok) {
    $("signin-line").hidden = true;
    setSigninAgain(false);
    signinPage.back = false;
    if ($("signin-page").hidden || signinPage.doneTimer) return;
    drawSigninView("done", { step: 3, title: "Signed in", help: "", body: [] });
    signinPage.doneTimer = setTimeout(() => {
      signinPage.doneTimer = 0;
      showSigninPage(false);
    }, SIGNIN_DONE_MS);
    return;
  }
  clearTimeout(signinPage.doneTimer);
  signinPage.doneTimer = 0;
  const saved = hasSavedChats();
  const show = signinPage.again || !saved;
  $("signin-line").hidden = show;
  showSigninPage(show);
  if (!show) return;
  const step = signinStep(auth);
  const waits = signInRuns(auth) && !signinCodeEnded(auth);
  const key = JSON.stringify([step, saved, signInRuns(auth), waits, auth.status === "failed" && auth.error,
    auth.login_id, auth.user_code, auth.verification_url, auth.qr_path]);
  if (key === signinPage.shown) return;
  drawSigninView(key, step === 1 ? signinSettingView(saved) : waits ? signinCodeView(auth) : signinEndedView(auth));
}
function drawSigninView(key, { step, title, help, body }) {
  signinPage.shown = key;
  $("signin-page").dataset.step = step;
  $("signin-step").textContent = `Step ${step} of 3`;
  $("signin-title").textContent = title;
  showTextOrHide("signin-help", help);
  $("signin-body").replaceChildren(...body);
  $("signin-error").hidden = true;
  if (signinPage.focus) $("signin-title").focus();
  signinPage.focus = false;
}
/** A button of the page; its action runs once at a time and the view that follows takes the focus. */
function signinButton(text, action, className = "signin-text-button") {
  const button = textNode("button", text, className);
  button.type = "button";
  button.onclick = () => {
    $("signin-error").hidden = true;
    signinPage.focus = true;
    return busyAction(button, action, chatgptSignInError);
  };
  return button;
}
function signinLinks(...buttons) {
  const row = textNode("div", "", "signin-links");
  row.append(...buttons);
  return row;
}
/** Ask the worker for a code; it keeps the code of a sign-in that already runs. */
async function requestChatgptCode() {
  await api("auth/start", {});
  signinPage.endedCode = "";
}
/** Ask for a code and show it. */
async function startChatgptSignIn() {
  await requestChatgptCode();
  await polls.login.run();
}
/** Leave the page for the chat; without a saved chat there is nothing to go back to and the page stays. */
function leaveSigninPage() {
  if (!signinPage.again) return;
  setSigninAgain(false);
  renderSigninPage();
}
/** Step 1: the ChatGPT setting without which the code is refused. */
function signinSettingView(saved) {
  const done = signinButton("I did this", async () => {
    // Remembered only once the worker took the request: after a failure, step 1 must come back.
    await requestChatgptCode();
    setSigninSettingDone(true);
    await polls.login.run();
  });
  return {
    step: 1, title: "Allow sign-in with a code",
    help: "ChatGPT, Settings, Security: turn on device code authorization.",
    body: [
      outsideLink("Open ChatGPT settings", CHATGPT_SECURITY_URL, "signin-go"),
      signinLinks(done, ...(saved ? [signinButton("Back", leaveSigninPage)] : [])),
    ],
  };
}
function signinBackButton() {
  return signinButton("Back", () => {
    setSigninSettingDone(false);
    renderSigninPage();
  });
}
/** Step 2 while a code waits. When its time is over, signinEndedView takes the place of the whole view. */
function signinCodeView(auth) {
  const view = { step: 2, title: "Enter this code in ChatGPT", help: "The code stays here while you switch apps." };
  const links = signinLinks(signinBackButton(), signinButton("Get a new code", newChatgptCode));
  if (!auth.user_code) return { ...view, body: [textNode("p", "Waiting for the sign-in code…", "muted"), links] };
  const code = signInCode(auth.user_code);
  const body = [code];
  const url = chatgptSignInUrl(auth);
  if (url) body.push(...copyCodeLink("Copy code and open ChatGPT", url, code, "signin-go"));
  const expiry = codeExpiry(auth.expires_in, newChatgptCode, "chatgpt", minuteWords, () => {
    signinPage.endedCode = auth.user_code;
    renderSigninPage();
  });
  body.push(...(expiry.length ? expiry : [textNode("p", "Waiting for ChatGPT.", "muted")]));
  if (auth.qr_path) {
    const phone = matchMedia("(max-width:700px)").matches;
    body.push(signInQr(auth.qr_path, "QR code that opens the ChatGPT sign-in page",
      phone ? "Show a QR code" : "Use your phone instead"));
  }
  return { ...view, body: [...body, links] };
}
/**
 * Step 2 with no code that works: why the last one ended, in the worker's words when it gives any, and a new one. A
 * code whose time is over can still wait at the worker, which must cancel it before it makes another.
 */
function signinEndedView(auth) {
  const timeOver = signinCodeEnded(auth);
  const ended = timeOver || auth.status === "failed";
  const reason = timeOver ? "Its time is over. Get a new code to sign in."
    : ended ? auth.error || "The last sign-in did not finish." : "No code is waiting.";
  return {
    step: 2, title: ended ? "This code has ended" : "Get a code for ChatGPT", help: "",
    body: [
      textNode("p", reason, ended ? "signin-reason signin-expired" : "signin-reason"),
      signinButton("Get a new code", timeOver ? newChatgptCode : startChatgptSignIn, "signin-go"),
      signinLinks(signinBackButton()),
    ],
  };
}
$("signin-again").onclick = () => busyAction($("signin-again"), async () => {
  setSigninAgain(true);
  signinPage.back = false;
  signinPage.focus = true;
  // With the setting already on, the press asks for the code at once.
  if (signinPage.settingDone || signInRuns(signinPage.auth)) await startChatgptSignIn();
  else signinPage.back = true;
  renderSigninPage();
}, (error) => {
  renderSigninPage();
  chatgptSignInError(error);
});
// Opening a chat or a new one leaves the page that "Sign in again" opened.
$("chat-list").addEventListener("click", (event) => {
  if (event.target.closest(".row-main")) leaveSigninPage();
});
$("new-chat").addEventListener("click", leaveSigninPage);
/** The person comes back from ChatGPT: a phone may have stopped the timers, so read the sign-in at once. */
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && signinPage.auth && !signinPage.auth.codex_login?.status_ok) polls.login.run().catch(() => {});
});
/**
 * Show the ChatGPT sign-in state in the settings dialog and, while the assistant is not signed in, on the sign-in
 * page or in the line above the message box. polls.login checks again every three seconds while a sign-in waits,
 * every 30 seconds while signed out, and every five minutes while signed in, so an expired sign-in shows.
 */
async function loadLogin() {
  let auth;
  try {
    ({ auth } = await api("auth/status"));
  } catch (error) {
    setFootRow("codex-status-row", "error", "Unavailable");
    noteAttention("chatgpt", "unavailable");
    showChatColumn();
    throw error;
  }
  if (!auth.codex_login?.status_ok) await readSavedChats();
  renderLogin(auth);
  return auth;
}
/*
 * The ChatGPT sign-in details under its status line, like GitHub's: the sign-in method the Codex CLI reports, the
 * plan, OpenAI's last answer and the weekly quota left. Two reads feed it (auth/status and status), so each keeps
 * its last answer here. A row shows only what the worker reported; no account name or email is shown, because the
 * worker does not send one.
 */
/** The sign-in method in the Codex CLI's "login status" line, or "" when it names none. */
function chatgptSignInMethod(message) {
  if (/\bChatGPT\b/i.test(message || "")) return "ChatGPT account";
  if (/\bAPI key\b/i.test(message || "")) return "API key";
  return "";
}
/** The rows of the ChatGPT details list while signed in; none while signed out. */
function chatgptDetailRows(auth, status) {
  if (!auth) return [];
  const rows = [];
  const method = chatgptSignInMethod(auth.codex_login?.message);
  if (method) rows.push(["Sign-in", method]);
  const plan = planName(status?.account_access?.plan_type);
  if (plan) rows.push(["Plan", plan]);
  // While signed in, OpenAI's last answer can only be "ok": a refusal signs the page out.
  const checked = auth.codex_login?.server_check === "ok" && dateLabel(auth.codex_login.server_checked_at, true);
  rows.push(["Last check", checked ? `${checked}: OpenAI accepted the sign-in` : "Not checked yet"]);
  // The worker sends the quota left as a number or a numeric string; any other value shows no row.
  const raw = status?.codex_usage?.weekly_percent;
  const weekly = typeof raw === "number" || (typeof raw === "string" && raw.trim()) ? Number(raw) : NaN;
  if (Number.isFinite(weekly) && weekly >= 0 && weekly <= 100) rows.push(["Weekly quota", `${weekly}% left`]);
  return rows;
}
/** Put the ChatGPT details rows on the Settings page. */
function renderChatgptDetails() {
  showNodesOrHide("chatgpt-details", detailNodes(chatgptDetailRows(chatgptAccount.auth, chatgptAccount.status)));
}
poll("login", loadLogin,
  (auth) => (!auth || auth.codex_login?.status_ok ? 300000 : signInRuns(auth) ? 3000 : 30000), { whileHidden: true });
/*
 * A sign-out or a new sign-in clears the plan and quota of the account before it, in Settings and in the side bar,
 * and reads them again. A read already running for the earlier account is dropped when it returns (see loadUsage),
 * so the page never shows one account's plan beside another's sign-in.
 */
function forgetAccountOnChange(signedIn) {
  const before = chatgptAccount.signedIn;
  chatgptAccount.signedIn = signedIn;
  if (before === null || before === signedIn) return;
  chatgptAccount.changes += 1;
  chatgptAccount.status = null;
  renderUsage();
  loadUsage();
}
/** Put the sign-in state on the page; see loadLogin. */
function renderLogin(auth) {
  const signedIn = Boolean(auth.codex_login?.status_ok);
  const pending = Boolean(auth.pending);
  // The worker reports "rejected" when OpenAI refused the saved sign-in (expired or revoked),
  // although the local sign-in file is still there.
  const lapsed = !signedIn && auth.codex_login?.server_check === "rejected";
  // The last sign-in ended without signing in; the worker says why when it can.
  const failed = !signedIn && !pending && auth.status === "failed";
  const failure = `The last sign-in did not finish. ${auth.error || "Get a new code to try again."}`;
  $("login-status").textContent = signedIn ? auth.codex_login.message || "Signed in to ChatGPT."
    : failed ? failure
      : lapsed ? "The ChatGPT sign-in expired or was revoked. Sign in again." : "Not signed in to ChatGPT.";
  noteAttention("chatgpt", signedIn ? "signed-in" : "signed-out");
  const sectionStatus = signedIn ? "Signed in" : pending ? "Signing in: enter the code"
    : failed ? "Sign-in failed" : lapsed ? "Sign-in expired" : "Not signed in";
  // A code that waits is no trouble; a saved sign-in that OpenAI refused is, also while a new code waits.
  const needsOwner = !signedIn && (!pending || lapsed);
  setSectionStatus("chatgpt-section", sectionStatus, needsOwner);
  setAccountPart("chatgpt-section", sectionStatus.toLowerCase(), needsOwner);
  setFootRow("codex-status-row", signedIn ? "ready" : failed ? "error" : "needs-owner",
    signedIn ? "Ready" : pending ? "Signing in" : sectionStatus);
  $("login").textContent = failed ? "Get a new code" : "Sign in";
  const key = JSON.stringify([signedIn, lapsed, pending, auth.login_id, auth.user_code, auth.verification_url]);
  if (key !== shownLogin) {
    shownLogin = key;
    $("login-card").replaceChildren(...(pending ? [signInCard(auth)] : []));
  } else if (pending) {
    followCodeTime("chatgpt", auth.expires_in);
  }
  // Sign in shows only while signed out with no code waiting; Sign out only while a sign-in, even a lapsed one, is saved.
  $("login").hidden = pending || signedIn;
  $("logout").hidden = !signedIn && !auth.codex_login?.has_auth_file;
  chatgptAccount.auth = signedIn ? auth : null;
  forgetAccountOnChange(signedIn);
  renderChatgptDetails();
  // While a sign-in waits, the section shows only the card and Cancel (CSS hides the rest).
  $("chatgpt-section").classList.toggle("signing-in", pending);
  $("login-cancel").hidden = !pending;
  signinPage.auth = auth;
  keepOnDevice(SIGNED_IN_MARK, signedIn ? "1" : "");
  renderSigninPage();
  showChatColumn();
}
/*
 * GitHub sign-in (add-on 0.3). The worker holds the sign-in; this page only shows its status and sends button
 * presses. The device code is shown on the page while a sign-in waits and nowhere else: it is never logged, never
 * kept in browser storage, and the pasted token is cleared from its field at once.
 */
let githubStatus = null;
let githubReached = true; // Whether the last read of the status worked.
let githubReadAt = null; // When githubStatus was read, by this device's clock.
let githubRevokeUrl = "";
const GITHUB_BAD_STATES = ["expired", "revoked", "access_changed", "failed"];
const GITHUB_STATE_TEXT = {
  disconnected: "Not connected to GitHub.",
  connecting: "Connecting. Enter the code below on GitHub.",
  near_expiry: "GitHub still works, but this sign-in expires within 7 days. Choose Sign in before then.",
  expired: "The GitHub sign-in expired. Choose Sign in.",
  revoked: "GitHub no longer accepts this sign-in. Choose Sign in. If needed, restore the App's repository access on GitHub.",
  access_changed: "The GitHub sign-in has no repository that it can read and write.",
  failed: "The GitHub sign-in cannot be checked.",
};
// Sign in starts a GitHub App sign-in, so a token connection is sent to the token form instead.
const GITHUB_TOKEN_STATE_TEXT = {
  near_expiry: "GitHub still works, but this token expires within 7 days. Create a new token on GitHub, then choose Use a token instead.",
  expired: "This GitHub token expired. Create a new token on GitHub, then choose Use a token instead.",
  revoked: "GitHub no longer accepts this token. Create a new token on GitHub, then choose Use a token instead.",
};
/** The sentence for a GitHub state, with the recovery step that fits the kind of sign-in. */
function githubStateText(state, kind) {
  return (kind === "token" && GITHUB_TOKEN_STATE_TEXT[state]) || GITHUB_STATE_TEXT[state] || state;
}
// The order in which requests were sent, so a late reply never replaces the status of a newer one.
let githubSent = 0;
let githubShown = 0;
/** Send a GitHub request; every reply carries the status, also a refusal's, so the card stays true. */
async function githubApi(path, body, signal) {
  const order = ++githubSent;
  const post = { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  const response = await pageFetch(path, { ...(body === undefined ? {} : post), signal });
  const data = await response.json().catch(() => null);
  if (data && data.github && typeof data.github === "object" && order > githubShown) {
    githubShown = order;
    renderGithub(data.github);
  }
  if (!response.ok || !data?.ok)
    throw workerError(data?.error || data?.text || `The worker returned HTTP ${response.status}.`, response.status);
  return data;
}
/** The address when it is https on github.com with no user name, password or port (the browser drops 443), else "". */
function githubUrl(href) {
  try {
    const url = new URL(href);
    return url.protocol === "https:" && url.hostname === "github.com" && !url.username && !url.password && !url.port
      ? url.href : "";
  } catch (_) {
    return "";
  }
}
// GitHub's page of the App (DOCS.md names it too), where a person installs it on repositories.
const GITHUB_APP_URL = "https://github.com/apps/codex-for-home-assistant";
// GitHub's list of the person's installed Apps, for an owner who uses an App of their own.
const GITHUB_INSTALLED_APPS_URL = "https://github.com/settings/installations";
/** Where the person picks repositories. The worker has no address of its own until the App is installed. */
function githubChooseUrl(github) {
  return githubUrl(github.add_repositories_url)
    || (github.client_id_source === "option" ? GITHUB_INSTALLED_APPS_URL : GITHUB_APP_URL);
}
function githubRepositories(github) {
  return (github.repositories || []).filter((repo) => repo && typeof repo.full_name === "string");
}
/** The worker's word for one repository. An older worker sends no access word. */
function githubAccess(repo) {
  return repo.access || (repo.push ? "Read and write" : "Read only");
}
/**
 * Where the sign-in stands, from the worker's status only and never from a press: "start" no sign-in, "code" a code
 * waits, "choose" GitHub shared no repository that can be written, "untested" no check has run, "failed" the last
 * check was not good, "reading" it was good and no write is known to be allowed, and "working" it was good and a
 * repository can be read and written.
 */
function githubView(github) {
  const flow = github.flow?.status;
  if (flow === "waiting_for_user") return "code";
  const state = github.state || "disconnected";
  // needs_install: GitHub said yes, and the worker keeps the approval until a repository is shared.
  if (["disconnected", "connecting"].includes(state)) return flow === "needs_install" ? "choose" : "start";
  if (!github.last_check) return "untested";
  const repositories = githubRepositories(github);
  if (state === "access_changed" && github.kind !== "token" && !repositories.some((repo) => repo.push)) return "choose";
  // "unreachable": the worker keeps the state of the check before, but this check did not reach GitHub.
  if (!["ok", "near_expiry"].includes(state) || github.last_check.reason === "unreachable") return "failed";
  return repositories.some((repo) => githubAccess(repo) === "Read and write") ? "working" : "reading";
}
const GITHUB_STEPS = ["Enter this code at GitHub", "Choose what Codex may open", "We test it"];
/** The three lines of a GitHub App sign-in, each with its mark; none once the test is good, and none for a token. */
function githubStepItems(github, view) {
  if (["working", "reading"].includes(view) || (github.kind === "token" && view !== "code")) return [];
  const at = { start: 0, code: 0, choose: 1 }[view] ?? 2;
  const stopped = ["choose", "failed"].includes(view)
    || (view === "start" && ["expired", "failed"].includes(github.flow?.status));
  return GITHUB_STEPS.map((text, index) => {
    const state = index < at ? "done" : index > at ? "later" : stopped ? "stopped" : "current";
    const item = textNode("li", "", `github-step ${state}`);
    const mark = textNode("span", { done: "✓", stopped: "!" }[state] || String(index + 1), "github-step-mark");
    if (state === "done" || state === "stopped") {
      mark.setAttribute("role", "img");
      mark.setAttribute("aria-label", state === "done" ? "Done:" : "Stopped:");
    }
    if (index === at) item.setAttribute("aria-current", "step");
    const words = textNode("span", text);
    if (view === "choose" && index === at)
      words.append(textNode("small", githubRepositories(github).length
        ? "GitHub shared no repository that Codex can write to." : "GitHub shared no repository with Codex."));
    item.append(mark, words);
    return item;
  });
}
/** A day and a time inside a sentence, for example "today at 4:12 PM"; "" for a value that is not a date. */
function dayAndTime(value) {
  const date = new Date(value || "");
  if (Number.isNaN(date.getTime())) return "";
  const day = date.toDateString() === new Date().toDateString() ? "today" : `on ${dateLabel(date)}`;
  return `${day} at ${date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}`;
}
const GITHUB_HEADLINES = {
  start: "Connect GitHub", code: "Connect GitHub",
  choose: "Not connected yet", untested: "Not tested yet", failed: "The test failed", reading: "Reading works",
  working: "Connected and working",
};
/** The sentences under the headline: what happened, in the worker's words, and the step that corrects it. */
function githubStatusText(github, view) {
  const kind = github.kind === "token" ? "token" : "app";
  const state = String(github.state || "disconnected");
  const parts = [];
  if (view === "choose") parts.push("One step is left. It is on GitHub's page.");
  else if (view === "untested") parts.push("The sign-in is saved. Press Test again to test it.");
  else if (view === "failed" && github.last_check.reason === "unreachable")
    parts.push("The last test did not reach GitHub.", GITHUB_BAD_STATES.includes(state) && githubStateText(state, kind));
  else if (view === "failed") {
    const reason = String(github.last_check.reason || "").replace(/\.$/, "");
    parts.push(githubStateText(state, kind), reason && `Reason: ${reason}.`);
  } else if (state !== "ok") parts.push(githubStateText(state, kind));
  parts.push(github.next_step);
  const tested = ["working", "reading"].includes(view) && dayAndTime(github.last_check.at);
  if (tested) parts.push(`Tested ${tested}.`);
  if (github.account?.login) parts.push(`Signed in as ${github.account.login}.`);
  return parts.filter(Boolean).join(" ");
}
function githubExpiry(github) {
  if (!github.expires_at)
    return github.kind === "app" ? "Does not expire; revoke it on GitHub." : "No expiry reported.";
  const days = Math.floor((new Date(github.expires_at).getTime() - Date.now()) / 86400000);
  if (Number.isNaN(days)) return "";
  return `${dateLabel(github.expires_at, true)} (${days < 0 ? "expired" : days === 0 ? "today" : `in ${days} day${days === 1 ? "" : "s"}`})`;
}
/** Step 1: the code in a box, one press that copies it and opens GitHub, and the QR code of the same page. */
function githubFlowCard(flow) {
  const card = textNode("div", "", "signin-card github-flow-card");
  if (!flow.user_code) {
    card.append(textNode("p", "Waiting for the GitHub code…", "muted"));
    return card;
  }
  const code = signInCode(flow.user_code, "GitHub code");
  card.append(code);
  const url = githubUrl(flow.verification_uri || "https://github.com/login/device");
  if (url) card.append(...copyCodeLink("Copy code and open GitHub", url, code, "signin-link"));
  // The query names this code's expiry, so a new code never shows the QR image of the last one.
  const qr = signInQr(`github/qr.svg?flow=${encodeURIComponent(flow.expires_at || "")}`,
    "QR code that opens the GitHub sign-in page");
  for (const part of [code, qr]) part.classList.add("signin-live");
  card.append(textNode("p", "You can switch apps. This page waits and keeps the code.", "signin-live"),
    ...codeExpiry(flow.expires_in, newGithubCode, "github"), qr);
  return card;
}
/** Replace a waiting GitHub sign-in with a new one, for a code that expired. */
async function newGithubCode() {
  githubResult("");
  await githubApi("github/cancel", {}).then(() => githubApi("github/connect", {}))
    .catch((error) => githubResult(String(error.message || error), true));
  polls.github.run().catch(() => {});
}
/** The words of githubWords for a stored sign-in that is not known to work, and that the worker does not call bad. */
const GITHUB_UNPROVEN = {
  untested: ["Not tested yet", "not tested yet", "starting", "Not tested yet"],
  failed: ["The last test did not reach GitHub", "not reached", "error", "Not reached"],
  reading: ["Reading works, writing is not tested", "reading works", "ready", "Reading works"],
};
/** The GitHub header, its words in the Accounts and connections header, and the dot and words of the foot row. */
function githubWords(github, { view, waiting, connected, bad, install, retry }) {
  const foot = bad ? ["needs-owner", "Needs attention"] : ["ready", "Ready"];
  if (waiting) return ["Connecting: enter the code", "waiting for the code",
    ...(connected ? foot : ["needs-owner", "Enter the code"])];
  if (install) return ["Not connected yet: choose on GitHub", "waiting for a repository", "needs-owner", "One step left"];
  if (retry) return ["Sign-in did not finish", "sign-in did not finish", "error", "Sign-in did not finish"];
  if (!connected) return ["Not connected", "not connected", "off", "Not connected"];
  if (!bad && GITHUB_UNPROVEN[view]) return GITHUB_UNPROVEN[view];
  const condition = bad ? githubStateText(github.state, github.kind).replace(/\.$/, "") : "Connected";
  const account = github.account?.login ? ` as ${github.account.login}` : "";
  // The count is of the repositories in use here; with none yet, the header names no number.
  const count = (github.working || []).length;
  const inUse = count ? `, ${count === 1 ? "1 repository" : `${count} repositories`}` : "";
  return [`${condition}${account}${inUse}`, bad ? "needs attention" : "connected", ...foot];
}
/** Other repositories shown at once; a broad token can open a thousand, so the rest are folded. */
const GITHUB_OTHERS_SHOWN = 20;
/**
 * One repository with what the worker's last good check says about it; after a check that was not good, or while the
 * page does not reach the worker, only the worker's word. The worker tests no write. It learns that one worked only
 * from a push with a fine-grained token (record_push); for the other sign-ins "Read and write" is what GitHub allows.
 */
function githubRepositoryLine(github, repo, note = "") {
  const access = githubAccess(repo);
  const tested = githubReached && ["working", "reading"].includes(githubView(github));
  const write = {
    "Read and write": github.token_type === "fine_grained" ? "Test write worked." : "Changes are allowed.",
    "Read only": "Changes are not allowed.",
    "Not tested": "Writing is tested at the first push.",
  }[access];
  return `${repo.private ? "🔒 " : ""}${repo.full_name}${note} · ${tested && write ? `Test read worked. ${write}` : access}`;
}
/**
 * The repository list: the repositories in use here, each one no longer reached, then the others the sign-in
 * opens, and one line with their number. None of these lines is an error.
 */
function githubRepositoryItems(github) {
  const working = new Set(Array.isArray(github.working) ? github.working : []);
  const usable = Array.isArray(github.usable_repositories) ? new Set(github.usable_repositories) : null;
  const fresh = new Set(github.extra || []);
  const repositories = githubRepositories(github);
  const items = repositories.filter((repo) => working.has(repo.full_name))
    .map((repo) => textNode("li", githubRepositoryLine(github, repo)));
  for (const name of github.missing || [])
    // Red only when no writable repository is left; a sign-in that works has no error to show.
    if (typeof name === "string") items.push(textNode("li", `${name} · no longer reached`,
      github.state === "access_changed" ? "github-missing" : "muted"));
  if (!items.length) items.push(textNode("li", "No repository is in use on this box yet. Clone or link one under Repositories on this box.", "muted"));
  const others = repositories.filter((repo) => !working.has(repo.full_name));
  const otherItem = (repo) => {
    const note = fresh.has(repo.full_name) ? " · new" : usable && repo.push && !usable.has(repo.full_name) ? " · not chosen" : "";
    return textNode("li", githubRepositoryLine(github, repo, note), "muted");
  };
  items.push(...others.slice(0, GITHUB_OTHERS_SHOWN).map(otherItem));
  const rest = others.slice(GITHUB_OTHERS_SHOWN);
  if (rest.length) {
    const fold = document.createElement("details");
    // The list is drawn again at each poll; an opened fold stays open.
    fold.open = Boolean($("github-repositories").querySelector("details")?.open);
    const lines = document.createElement("ul");
    lines.append(...rest.map(otherItem));
    fold.append(textNode("summary", `Show ${rest.length.toLocaleString("en-US")} more`), lines);
    const item = textNode("li", "", "muted");
    item.append(fold);
    items.push(item);
  }
  if (others.length || github.repositories_capped) {
    const total = repositories.length.toLocaleString("en-US");
    const opens = github.repositories_capped ? `at least ${total} repositories; the inventory is capped at 1,000 plus any repositories checked by name`
      : repositories.length === 1 ? "1 repository" : `${total} repositories`;
    const added = fresh.size === 1 ? " 1 is new: choose Accept this access to let Codex use it."
      : fresh.size ? ` ${fresh.size} are new: choose Accept this access to let Codex use them.` : "";
    items.push(textNode("li", `This ${github.kind === "token" ? "token" : "sign-in"} opens ${opens}.${added}`, "muted github-others"));
  }
  return items;
}
/**
 * Put the GitHub status on the card and the banner. Only the contract's fields are read. With reached false, github is
 * the last status that was read, for githubNotReached to put its words on. Returns whether the owner must do something.
 */
function renderGithub(github, reached = true) {
  githubStatus = github;
  githubReached = reached;
  const state = String(github.state || "disconnected");
  if (reached) {
    githubReadAt = new Date();
    noteAttention("github", state);
  }
  const flow = github.flow && typeof github.flow === "object" ? github.flow : { status: "idle" };
  const view = githubView(github);
  const waiting = view === "code";
  const approved = flow.status === "needs_install"; // See githubView.
  const connected = !["disconnected", "connecting"].includes(state);
  const kind = github.kind === "token" ? "token" : "app";
  if (connected && github.revoke_url) githubRevokeUrl = github.revoke_url;
  showTextOrHide("github-headline", GITHUB_HEADLINES[view]);
  $("github-status").textContent = githubStatusText(github, view);
  // A waiting code hides this line, but not the words of githubNotReached.
  $("github-status").classList.toggle("signin-hide", reached);
  showNodesOrHide("github-steps", githubStepItems(github, view));
  const rows = [];
  if (connected) {
    rows.push(["Sign-in", kind === "app" ? "GitHub App" : github.token_type === "classic" ? "Classic token" : "Fine-grained token"]);
    if (github.connected_at) rows.push(["Signed in", dateLabel(github.connected_at, true)]);
    rows.push(["Expiry", githubExpiry(github)]);
    rows.push(["Access", github.permission_problem
      ? String(github.permission_problem)
      : github.permissions ? "At least Contents read and write, Metadata read"
        : kind === "token" ? "Shown for each repository" : "Unknown"]);
    if (github.last_check?.at)
      rows.push(["Last check", `${dateLabel(github.last_check.at, true)}${github.last_check.reason ? `: ${github.last_check.reason}` : ""}`]);
  }
  showNodesOrHide("github-details", detailNodes(rows));
  showNodesOrHide("github-repositories", connected ? githubRepositoryItems(github) : []);
  // The App's Configure page on GitHub, where the owner adds repositories; a token has no such page.
  const addUrl = connected && view !== "choose" && kind === "app" ? githubUrl(github.add_repositories_url) : "";
  $("github-add-repositories").hidden = !addUrl;
  // A new approval beside a stored sign-in can be another account's, so the stored sign-in's address is not for it.
  const chooseUrl = connected && approved ? githubChooseUrl({ client_id_source: github.client_id_source })
    : view === "choose" ? githubChooseUrl(github) : "";
  for (const [id, url] of [["github-choose", chooseUrl], ["github-add", addUrl]]) {
    $(id).hidden = !url;
    if (url) $(id).href = url;
    else $(id).removeAttribute("href");
  }
  const flowArea = $("github-flow");
  if (waiting) {
    const key = JSON.stringify([flow.user_code, flow.verification_uri, flow.expires_at]);
    if (flowArea.dataset.key !== key) {
      flowArea.dataset.key = key;
      flowArea.replaceChildren(githubFlowCard(flow));
    } else if (reached) {
      followCodeTime("github", flow.expires_in);
    }
  } else {
    flowArea.dataset.key = "";
    // A failed new sign-in also shows its reason, and says that the stored sign-in did not change.
    // With no stored sign-in, the three lines already say that an approved one still needs a repository.
    const ended = connected
      ? { needs_install: "GitHub approved the new sign-in, but shared no repository with Codex. Choose one on GitHub. The new sign-in then completes by itself.",
        expired: "The new GitHub code expired before it was entered.",
        canceled: "The new GitHub sign-in was canceled.", failed: "The new GitHub sign-in failed." }[flow.status]
      : { expired: "The GitHub code expired before it was entered. Get a new code to sign in.",
        canceled: "The GitHub sign-in was canceled.", failed: "The GitHub sign-in failed." }[flow.status];
    const why = flow.status === "failed" && flow.error ? ` ${flow.error}` : "";
    const kept = connected ? " Your previous sign-in has not changed." : "";
    flowArea.replaceChildren(...(ended ? [textNode("p", `${ended}${why}${kept}`, "muted")] : []));
  }
  const install = approved && !connected;
  const retry = !connected && ["expired", "failed"].includes(flow.status);
  $("github-connect").textContent = connected ? "Sign in" : retry ? "Get a new code" : "Connect GitHub";
  // Nothing to sign in to again while the sign-in works, or while GitHub's yes waits for a repository.
  $("github-connect").hidden = waiting || install || (state === "ok" && ["working", "reading"].includes(view));
  // One main action at a time: on GitHub's page when a repository is missing, else the sign-in.
  $("github-connect").classList.toggle("subtle", Boolean(chooseUrl));
  $("github-test").hidden = waiting || !(connected || install);
  $("github-section").classList.toggle("signing-in", waiting);
  $("github-cancel").hidden = !waiting && !approved;
  $("github-disconnect").hidden = !connected;
  // The worker says when Accept has something to do; an older one leaves it to the state.
  $("github-accept").hidden = !(github.can_accept
    ?? ((state === "access_changed" || github.extra?.length > 0) && !github.permission_problem));
  const usable = ["ok", "near_expiry", "access_changed"].includes(state);
  // Clone and Link offer only accepted repositories: the worker refuses one added on GitHub until Accept.
  const accepted = new Set((github.expected_repositories || []).map((name) => String(name).toLowerCase()));
  // A repository whose last push GitHub refused stays usable: it still pulls, and the next push tests it again.
  const inUse = new Set(github.usable_repositories || []);
  const names = usable ? (github.repositories || []).filter((repo) => typeof repo?.full_name === "string"
    && (repo.push || inUse.has(repo.full_name)) && accepted.has(repo.full_name.toLowerCase())).map((repo) => repo.full_name) : [];
  for (const id of ["github-clone-repository", "github-link-repository"]) {
    const select = $(id);
    const chosen = select.value;
    select.replaceChildren(...names.map((name) => { const option = textNode("option", name); option.value = name; return option; }));
    if (names.includes(chosen)) select.value = chosen;
  }
  $("github-local").hidden = !names.length;
  githubDefaultFolder();
  const bad = GITHUB_BAD_STATES.includes(state);
  const needsOwner = bad || install || retry; // As in renderLogin, a code that waits is no trouble.
  const [header, word, ...foot] = githubWords(github, { view, waiting, connected, bad, install, retry });
  setSectionStatus("github-section", header, needsOwner);
  setAccountPart("github-section", word, needsOwner);
  setFootRow("github-status-row", ...foot);
  $("github-banner-text").textContent = `The add-on's GitHub sign-in needs attention: ${githubStateText(state, kind).replace(/\.$/, "")}.`;
  $("github-banner").hidden = !bad;
  return needsOwner;
}
/** The status could not be read: the last known card without its claims. A fault known before keeps its mark. */
function githubNotReached() {
  githubReached = false;
  const needsOwner = githubStatus ? renderGithub(githubStatus, false) : false;
  const time = dayAndTime(githubReadAt);
  showTextOrHide("github-headline", "Not reached");
  $("github-status").textContent = `This page does not reach the app now.${time && ` The state shown here was read ${time}.`}`;
  setSectionStatus("github-section", "Not reached", needsOwner);
  setAccountPart("github-section", "not reached", needsOwner);
  setFootRow("github-status-row", "error", "Unavailable");
}
/** Show that this worker has no GitHub sign-in (an add-on before 0.3). */
function githubUnavailable() {
  githubStatus = null;
  githubReached = true;
  githubReadAt = null;
  noteAttention("github", "");
  $("github-status").textContent = "Not available in this version of the add-on.";
  for (const id of ["github-headline", "github-steps", "github-choose", "github-add", "github-test",
    "github-connect", "github-cancel", "github-accept", "github-disconnect", "github-details",
    "github-repositories", "github-local", "github-add-repositories", "github-token", "github-banner"]) $(id).hidden = true;
  setSectionStatus("github-section", "Not available in this version");
  setAccountPart("github-section", "not available");
  setFootRow("github-status-row", "off", "Not available");
}
const GITHUB_READ_LIMIT = 10000;
/** GET /github, ended after 10 seconds: a read that hangs, or its session renewal, must not stop the repeats. */
async function readGithub() {
  const limit = new AbortController();
  let timer = 0;
  const late = new Promise((_, reject) => {
    timer = setTimeout(() => {
      reject(workerError("The worker did not answer in 10 seconds."));
      limit.abort();
    }, GITHUB_READ_LIMIT);
  });
  try {
    return await Promise.race([githubApi("github", undefined, limit.signal), late]);
  } finally {
    clearTimeout(timer);
  }
}
/**
 * Read and show the GitHub status. polls.github reads it every 5 seconds while the last known sign-in waits for the
 * code or for the App's installation, also after a failed read; else every 30 seconds after a failed read, and every
 * 5 minutes after a good one, so a lost sign-in shows.
 */
async function loadGithub() {
  const order = githubSent + 1; // The number that githubApi gives this read.
  try {
    const data = await readGithub();
    if (!data.github) throw workerError("The worker returned no GitHub status.");
    $("github-token").hidden = false;
  } catch (error) {
    // A worker without the GitHub feature answers 404.
    if (error.status === 404) return githubUnavailable();
    // A newer request was answered while this read waited: the card is already true.
    if (githubShown <= order) githubNotReached();
    throw error;
  }
}
poll("github", loadGithub,
  () => (["waiting_for_user", "needs_install"].includes(githubStatus?.flow?.status) ? 5000 : githubReached ? 300000 : 30000),
  { whileHidden: true });
let githubReturning = false;
// The owner comes back from GitHub's page: a phone may have stopped the timers, so read at once.
// A return can fire both events below, and asks only once.
async function readGithubOnReturn() {
  if (document.hidden || githubReturning) return;
  githubReturning = true;
  await polls.github.run().catch(() => {});
  githubReturning = false;
}
document.addEventListener("visibilitychange", readGithubOnReturn);
window.addEventListener("pageshow", readGithubOnReturn);
function githubResult(text, isError) {
  const result = $("github-result");
  result.textContent = text || "";
  result.classList.toggle("error", Boolean(isError));
}
/** Run one GitHub button: disable it while the worker works, then show the outcome on the card. */
async function githubAction(button, path, body, done) {
  githubResult("");
  await busyAction(button, async () => {
    const data = await githubApi(path, body);
    if (done) done(data);
  }, (error) => githubResult(String(error.message || error), true));
  polls.github.run().catch(() => {});
}
$("github-connect").onclick = () => githubAction($("github-connect"), "github/connect", {});
$("github-test").onclick = () => githubAction($("github-test"), "github/check", {}, (data) => {
  if (data.github && githubView(data.github) === "choose")
    githubResult("Nothing has changed yet. Choose a repository on GitHub, then test again.");
});
$("github-cancel").onclick = () => githubAction($("github-cancel"), "github/cancel", {});
$("github-accept").onclick = () => githubAction($("github-accept"), "github/accept", {}, () =>
  githubResult("The current repositories are now the ones the check expects."));
$("github-disconnect").onclick = () => {
  const revoke = githubRevokeUrl || githubStatus?.revoke_url || "";
  if (!window.confirm("Sign out of GitHub? The assistant can no longer fetch, pull or push until you sign in again.")) return;
  githubAction($("github-disconnect"), "github/disconnect", {}, () => {
    githubResult("Sign out forgets the sign-in on this box. To revoke it on GitHub, open this link: ");
    if (githubUrl(revoke)) $("github-result").append(outsideLink(revoke.replace(/^https:\/\//, ""), githubUrl(revoke)));
  });
};
$("github-token-form").onsubmit = (event) => {
  event.preventDefault();
  const field = $("github-token-value");
  const token = field.value;
  // The token leaves the page once, in this request body, and is not kept anywhere on the page.
  field.value = "";
  githubAction($("github-token-save"), "github/token",
    { token, repository: $("github-token-repository").value.trim() },
    (data) => {
      $("github-token").open = false;
      // A saved token that can write nowhere: the card says so and names the step.
      githubResult(data.github?.state === "access_changed" ? "" : "Token accepted.");
    });
};
/** Clone goes to /share/<repository name> unless the owner typed another folder name. */
function githubDefaultFolder() {
  const field = $("github-clone-folder");
  if (field.dataset.edited) return;
  const name = ($("github-clone-repository").value || "").split("/")[1] || "";
  field.value = name.replace(/[^A-Za-z0-9_-]/g, "-").replace(/^[^A-Za-z0-9]+/, "").slice(0, 100);
}
$("github-clone-repository").onchange = githubDefaultFolder;
$("github-clone-folder").oninput = () => { $("github-clone-folder").dataset.edited = "1"; };
$("github-clone-form").onsubmit = (event) => {
  event.preventDefault();
  githubAction($("github-clone"), "github/repos/clone",
    { repository: $("github-clone-repository").value, folder: $("github-clone-folder").value.trim() },
    (data) => { githubResult(data.path ? `Cloned into ${data.path}.` : data.text || "Cloned."); loadGithubLocal(); });
};
/**
 * Offer the git folders on this box in the list of Link's path field. The worker reads them when the owner opens
 * "Repositories on this box"; typing a path still works, and a failed read leaves the field as it was.
 */
let githubLocalRepositories = [];
async function loadGithubLocal() {
  const data = await githubApi("github/repos/local").catch(() => null);
  if (!data) return;
  githubLocalRepositories = Array.isArray(data.repositories) ? data.repositories : [];
  $("github-link-paths").replaceChildren(...githubLocalRepositories.filter((repo) => typeof repo?.path === "string").map((repo) => {
    const origin = repo.origin_repository ? ` · ${repo.origin_repository}` : " · no GitHub origin";
    return new Option(`${repo.name}${origin}${repo.linked ? " (linked)" : ""}`, repo.path);
  }));
}
$("github-local").addEventListener("toggle", () => { if ($("github-local").open) loadGithubLocal(); });
/** A suggested folder whose origin is a connected repository picks that repository in Link's menu. */
$("github-link-path").addEventListener("change", () => {
  const path = $("github-link-path").value.trim();
  const repo = githubLocalRepositories.find((item) => item?.path === path && item.linked);
  const select = $("github-link-repository");
  if (repo && [...select.options].some((option) => option.value === repo.origin_repository)) select.value = repo.origin_repository;
});
$("github-link-form").onsubmit = (event) => {
  event.preventDefault();
  githubAction($("github-link"), "github/repos/link",
    { repository: $("github-link-repository").value, path: $("github-link-path").value.trim() },
    (data) => { githubResult(data.text || "Linked."); loadGithubLocal(); });
};
$("github-banner-open").onclick = () => openAccountItem("github-section");
let remoteCardKey = "";
/**
 * Show the remote-control state in the settings dialog: on or off, the machine name, the pairing code as large text
 * and a QR code, and the recent messages. polls.remote checks again while the dialog is open: every five seconds
 * while remote control is on, else every 15 seconds. A failed check ends the repeats.
 */
async function loadRemoteControl() {
  if (REMOTE_PAUSED) return;
  const { remote_control: rc } = await api("remote-control");
  renderRemoteControl(rc);
  return rc;
}
poll("remote", loadRemoteControl, (rc) => (!rc || !$("settings").open ? null : rc.enabled ? 5000 : 15000),
  { whileHidden: true, onError: settingsError });
/** Draw one remote-control state; the buttons follow what can be done now. */
function renderRemoteControl(rc) {
  state.remoteAvailable = Boolean(rc.available);
  const name = rc.machine_name || rc.configured_name;
  let status = rc.message || rc.state || "Unknown";
  if (!rc.available) status = rc.blocked_reason;
  else if (!rc.enabled) status = `Off. When on, this Home Assistant shows in the ChatGPT app as “${rc.configured_name}”.`;
  $("remote-control-status").textContent = status;
  const address = rc.core_address;
  $("remote-core-address").textContent = address ? address.url ? `Core address (${address.source}): ${address.url}` : address.error || "Core address unavailable." : "";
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
  $("remote-control-start").disabled = !rc.available;
  $("remote-control-stop").hidden = !rc.enabled;
  $("remote-control-pair").hidden = !rc.enabled;
  $("remote-control-note").hidden = !rc.available;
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
  input.disabled = $("remote-control-name-save").disabled = Boolean(rc.enabled);
  if (rc.enabled) note.textContent = REMOTE_NAME_LOCKED;
  else if (note.textContent === REMOTE_NAME_LOCKED) note.textContent = "";
}
$("remote-control-name").oninput = () => { $("remote-control-name").dataset.edited = "1"; };
/**
 * Save the name in the field to the one add-on option (Remote control machine name) the Configuration tab also
 * sets. True when it is saved; a failed save shows its error under the field.
 */
async function saveRemoteControlName() {
  const input = $("remote-control-name");
  $("remote-control-name-save").disabled = true;
  try {
    const data = await api("remote-control/name", { name: input.value });
    delete input.dataset.edited;
    renderRemoteControl(data.remote_control);
    $("remote-control-name-note").textContent = data.notice
      || `Saved. The ChatGPT app will show “${data.remote_control.configured_name}”.`;
    return true;
  } catch (error) {
    $("remote-control-name-note").textContent = error.message;
    $("remote-control-name-save").disabled = false;
    return false;
  }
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
// Turn on saves a typed name first, since Codex reads the name when it starts; a failed save keeps it off.
for (const [id, action, prepare] of [
  ["remote-control-start", "start", () => !$("remote-control-name").dataset.edited || saveRemoteControlName()],
  ["remote-control-stop", "stop"], ["remote-control-pair", "pair"]]) {
  $(id).onclick = async () => {
    await busyAction($(id), async () => {
      if (prepare && !(await prepare())) return;
      const data = await api(`remote-control/${action}`, {});
      renderRemoteControl(data.remote_control);
      $("settings-result").textContent = "";
    }, settingsError);
    polls.remote.run().catch(settingsError);
  };
}
/**
 * The ChatGPT app pairing part of Accounts and connections: the same state as the remote connection window, a button
 * for a new pairing code while remote control is on, and Turn off.
 */
function renderAppPairing(rc, status) {
  const ready = rc.enabled && ["ready", "pairing"].includes(rc.state);
  const failed = rc.enabled && rc.available && !ready && !["starting", "reconnecting"].includes(rc.state);
  // Neither ready nor failed is "starting" or "reconnecting", which the page shows as it is.
  const word = !rc.available ? "unavailable" : !rc.enabled ? "off" : ready ? "on" : failed ? "connection error" : rc.state;
  $("app-pairing-status").textContent = status;
  $("app-pairing-new").hidden = !ready;
  $("app-pairing-off").hidden = !rc.enabled;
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
  $("agents").disabled = true;
  $("save-agents").disabled = true;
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
for (const [id, path] of [["login", "auth/start"], ["login-cancel", "auth/cancel"], ["logout", "auth/logout"]]) {
  $(id).onclick = () => busyAction($(id), async () => {
    await api(path, {});
    await polls.login.run();
    $("settings-result").textContent = "";
  }, chatgptSignInError);
}
