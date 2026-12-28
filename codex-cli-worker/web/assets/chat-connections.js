"use strict";
// The connection controls of the Settings window: GitHub, remote control, the app configuration, pairing, and the
// opening and closing of the window itself. Loads right after chat-settings.js, whose sections and sign-in it uses.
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
// One map from the codes the worker keeps in its state (a last check's reason, a permission problem) to the
// sentence the card shows for them under Reason, Access and Last check. A code the map does not know shows on
// the card as it is, so a worker's own sentences reach the card unchanged.
const GITHUB_CODE_WORDS = {
  "read only": "This sign-in is read only and cannot change a repository",
  "no Contents access": "GitHub gave the sign-in no access to Contents; change it on GitHub",
  "no Metadata read": "GitHub gave the sign-in no read of Metadata; change it on GitHub",
  "no repo scope": "The token has no repo scope; add it on GitHub",
  "the App is not installed on any repository": "The App is not installed on any repository; install it on GitHub",
  "no repository is reached": "GitHub shared no repository with the sign-in; choose one on GitHub",
  "repositories removed": "A repository in use is no longer reached by this sign-in",
  "unreachable": "The last check did not reach GitHub",
};
/** The sentence for one code in the worker's state; a code the map does not know shows as it is. */
function githubCodeWords(code, state) {
  const text = String(code ?? "");
  // In a state that still works, "read only" is about one repository in use, not about the whole sign-in.
  if (text === "read only" && state === "ok") return "A repository in use is now read only";
  return GITHUB_CODE_WORDS[text] || text;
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
    const reason = githubCodeWords(github.last_check.reason).replace(/\.$/, "");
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
/** The repository list: those in use here, those no longer reached, the others the sign-in opens, and their number. */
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
      ? githubCodeWords(github.permission_problem)
      : github.permissions ? "At least Contents read and write, Metadata read"
        : kind === "token" ? "Shown for each repository" : "Unknown"]);
    if (github.last_check?.at)
      rows.push(["Last check", `${dateLabel(github.last_check.at, true)}${github.last_check.reason ? `: ${githubCodeWords(github.last_check.reason, github.last_check.state)}` : ""}`]);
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
/** Whether the last stop failed: the owner's choice is off, but the host may still run. */
function remoteStopFailed(rc) {
  return Boolean(rc.available && !rc.enabled && rc.state === "error");
}
/** Draw one remote-control state; the buttons follow what can be done now. */
function renderRemoteControl(rc) {
  state.remoteAvailable = Boolean(rc.available);
  const name = rc.machine_name || rc.configured_name;
  let status = rc.message || rc.state || "Unknown";
  if (!rc.available) status = rc.blocked_reason;
  else if (!rc.enabled && !remoteStopFailed(rc)) status = `Off. When on, this Home Assistant shows in the ChatGPT app as “${rc.configured_name}”.`;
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
  $("remote-control-stop").hidden = !rc.enabled && !remoteStopFailed(rc);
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
/** Save the name to the add-on option that the Configuration tab also sets. False, with an error shown, on failure. */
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
// The worker answers these two when Codex's own command ends; a start answers at once and keeps the default limit.
const REMOTE_ACTION_LIMITS = { pair: REMOTE_PAIR_TIMEOUT_MS, stop: REMOTE_STOP_TIMEOUT_MS };
// Turn on saves a typed name first, since Codex reads the name when it starts; a failed save keeps it off.
for (const [id, action, prepare] of [
  ["remote-control-start", "start", () => !$("remote-control-name").dataset.edited || saveRemoteControlName()],
  ["remote-control-stop", "stop"], ["remote-control-pair", "pair"]]) {
  $(id).onclick = async () => {
    await busyAction($(id), async () => {
      if (prepare && !(await prepare())) return;
      const data = await api(`remote-control/${action}`, {}, "POST", { limitMs: REMOTE_ACTION_LIMITS[action] });
      renderRemoteControl(data.remote_control);
      $("settings-result").textContent = "";
    }, settingsError);
    polls.remote.run().catch(settingsError);
  };
}
/** The ChatGPT app pairing part of Accounts and connections: the remote state, a new pairing code and Turn off. */
function renderAppPairing(rc, status) {
  const ready = rc.enabled && ["ready", "pairing"].includes(rc.state);
  const stopFailed = remoteStopFailed(rc);
  const failed = stopFailed ||
    (rc.enabled && rc.available && !ready && !["starting", "reconnecting"].includes(rc.state));
  // Neither ready nor failed is "starting" or "reconnecting", which the page shows as it is.
  const word = !rc.available ? "unavailable" : stopFailed ? "not stopped" : !rc.enabled ? "off" : ready ? "on"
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
