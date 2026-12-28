"use strict";
// The Settings window and the account lines: usage, attention notes, the integration line, the sections,
// text size and the ChatGPT sign-in. Loads after chat-core.js; chat-connections.js follows with the connections.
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
/** The plan line, for example "Pro plan · Weekly resets Mon 9:00 AM"; a reset shows only for a reported window. */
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
// The three rows at the foot of the side bar: Codex (the ChatGPT sign-in), GitHub and Remote (the ChatGPT app
// connection). Each shows one word or two and a dot: ready, starting, needs-owner, error or off.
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
/** Show a line at the top of the chat while the Codex integration is not installed, too old or not connected. */
function renderIntegration(integration) {
  const notice = $("integration-notice");
  const state = integration?.state;
  const minimum = integration?.minimum_version;
  let reason = "";
  if (state === "not_installed") reason = "is not installed.";
  else if (state === "outdated")
    reason = `is out of date. Update it${minimum ? ` to ${minimum} or newer` : ""}, then restart Home Assistant.`;
  // Read every minute: an unchanged line is left alone, so that a screen reader does not announce it again.
  const signature = reason ? `${state} ${minimum || ""}` : `${state}`;
  if (notice.dataset.shown !== signature) {
    notice.dataset.shown = signature;
    notice.replaceChildren();
    if (state === "not_connected") {
      // Chat works while the integration is not in touch, which covers a first setup and a lost contact
      // alike. First setup adds it under Settings > Devices & services after one restart; an entry that
      // is already set up shows its status there, so nobody is told to add it twice.
      notice.append(
        "You can chat now. To let automations use Codex, restart Home Assistant once, then add Codex " +
        "under Settings > Devices & services. An entry that is already set up shows its status there."
      );
    } else if (reason) {
      notice.append(`Some features are not available because the Codex integration ${reason}`);
      if (state === "not_installed") notice.append(" ", outsideLink("How to install it", INTEGRATION_INSTALL_URL));
    }
  }
  notice.hidden = !(reason || state === "not_connected");
}
/**
 * Fetch the worker status every minute, show its quota and the integration line, and reload the chat options. A failed
 * check shows the quota as unavailable. A reply from before a change of ChatGPT sign-in is dropped and read again.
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
 * While the open chat works, the worker refuses a model, level or Fast choice, so saveSelection (chat-compose.js) only
 * holds it on the page. It is saved here once the chat is free; if that fails, the chip shows the worker's choice again.
 */
const heldChoices = new Set(); // The ids of the chats with a held choice.
let choiceSaving = false; // state.settingsBusy at the last chat-view event, to see a save start.
/** Whether two chat settings hold the same choice; a missing value follows the add-on, as null does. */
const sameChoice = (one, other) =>
  ["model", "reasoning_effort", "fast"].every((key) => (one?.[key] ?? null) === (other?.[key] ?? null));
/** Hold a choice made here while the chat works, and save it after. A choice from another tab is not overwritten. */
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
// The list says which chat works: read it when the answer ends, so that a choice made right after is saved at once.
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
/** Open or close one settings section. A part opens its section too; a top-level section closes the others. */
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
// Accounts and connections holds three parts. Its header joins a few words for each part, for example "ChatGPT signed
// in · GitHub not connected · app off". When a part needs the owner, the header is marked and names only those parts.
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
// The time left on a sign-in code. The page counts down the worker's seconds from when the reply arrived, so a wrong
// clock on a phone does no harm. One poll, codeTimes, serves every countdown and ends when the last card is gone.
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
/** Correct the shown codes of one kind from the worker's reply: the page's count can stop while a phone sleeps. */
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
// What the sign-in card shows now. The card is rebuilt only when this changes, so a code being read never jumps.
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
/** Build the sign-in card: the link first, so that a phone shows it without a scroll, then the code and the QR code. */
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
/** Ask the worker once for a saved chat, unless the list shows one; after a failed read the next check asks again. */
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
  return /\bAPI key\b/i.test(message || "") ? "API key" : "";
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
// A sign-out or a new sign-in clears the plan and quota of the account before it and reads them again. A read already
// running for the earlier account is dropped (see loadUsage), so one account's plan never shows beside another's sign-in.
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
