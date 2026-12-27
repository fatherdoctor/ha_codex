"use strict";
// The page's shared base, loaded first: the element helper, labels, state, the session and fetch helpers,
// poll() and busyAction(), text and date helpers, the duration and checks helpers, the icons and the theme.
// It uses no name of the later files.
/** Return the page element with the given id. */
const $ = (id) => document.getElementById(id);
// Remote Control is paused in this version: the worker marks the page root (server.mark_remote_paused), the page
// hides every part of it and sends no remote-control request.
const REMOTE_PAUSED = document.documentElement.hasAttribute("data-remote-paused");
const labels = {
  queued: "Starting",
  in_queue: "In queue",
  running: "Working",
  waiting_for_input: "Needs your reply",
  completed: "Completed",
  failed: "Failed",
  cancelled: "Stopped",
};
// Mirrors the worker's limits for images attached to a message.
const UPLOAD_MAX_BYTES = 10 * 1024 * 1024;
const UPLOADS_PER_MESSAGE = 6;
const UPLOAD_TYPES = ["image/png", "image/jpeg", "image/gif", "image/webp"];
const UPLOAD_MAX_EDGE = 2048;
const DRAFT_PREFIX = "codex-draft:";
/**
 * The typed text of each chat by its id, null for a new chat. A copy in the tab's sessionStorage outlives a
 * reload; when that storage is full or blocked, the text is kept on this page only, as the files always are.
 */
class DraftMap extends Map {
  get(id) {
    if (this.has(id)) return super.get(id);
    try {
      return sessionStorage.getItem(DRAFT_PREFIX + (id || "")) || "";
    } catch (_) {
      return "";
    }
  }
  set(id, text) {
    if (super.get(id) === text) return this;
    super.set(id, text);
    try {
      if (text) sessionStorage.setItem(DRAFT_PREFIX + (id || ""), text);
      else sessionStorage.removeItem(DRAFT_PREFIX + (id || ""));
    } catch (_) {
      /* Storage may be full or disabled. */
    }
    return this;
  }
  delete(id) {
    this.set(id, "");
    return super.delete(id);
  }
}
const state = {
  id: null,
  task: null,
  chats: [],
  queue: [],
  edit: null,
  files: [],
  draftFiles: new Map(),
  next: null,
  active: null,
  busy: false,
  loading: false,
  generation: 0,
  drafts: new DraftMap(),
  signature: "",
  approvalsShown: new Set(),
  listSignature: "",
  catalog: null,
  chatSettings: new Map(),
  settingsBusy: false,
  activity: null,
  permissionModes: new Map(),
  // Checks whose retry the owner started on this page. Their result shows open; a reload forgets them.
  // Earlier answers whose "Worked for" line the owner opened. The latest answer keeps this in state.activity.
  workedOpen: new Set(),
  // The saved steps of earlier answers, by "<chat id>/<turn id>", loaded the first time their line opens.
  earlierSteps: new Map(),
  // The checks block of the latest answer. renderActivity puts it inside that answer's "Worked for" line.
  latestChecks: null,
};
const effortLabels = {
  low: "Low",
  medium: "Medium",
  high: "High",
  xhigh: "Extra High",
  max: "Max",
  ultra: "Ultra",
  minimal: "Minimal",
};
const effortDescriptions = {
  low: "Fast responses with lighter reasoning.",
  medium: "Balances speed and reasoning depth.",
  high: "More reasoning for complex problems.",
  xhigh: "Extra reasoning for demanding tasks.",
  max: "Maximum reasoning for the hardest problems.",
  ultra: "Maximum reasoning with automatic task delegation.",
};
/** Every repeating check of the page, by the name given to poll(). */
const polls = {};
/**
 * Register a check that repeats. run() calls fn now, unless the page is
 * hidden, and then waits delayFn(result) milliseconds before the next run;
 * null from delayFn ends the repeats until the next run() or after(); a stop()
 * while fn is still working ends them too. result
 * is what fn returned, or undefined when the page was hidden or fn failed.
 * run() returns what fn returns, and a failure of fn reaches its caller; a
 * failure in a run that the timer started goes to onError. whileHidden is for
 * a check that must also run on a hidden page.
 */
function poll(name, fn, delayFn, { whileHidden = false, onError = () => {} } = {}) {
  let timer = 0;
  // Counts the stops, so a run that was in flight when stop() was called does not schedule its repeat.
  let stops = 0;
  const entry = {
    /** Whether a later run is scheduled. */
    get waiting() {
      return timer !== 0;
    },
    stop() {
      clearTimeout(timer);
      timer = 0;
      stops += 1;
    },
    /** Run after this many milliseconds, in place of any run that was scheduled. */
    after(delay) {
      entry.stop();
      timer = setTimeout(() => {
        timer = 0;
        entry.run().catch(onError);
      }, delay);
    },
    async run() {
      entry.stop();
      const started = stops;
      let result;
      try {
        if (whileHidden || !document.hidden) result = await fn();
        return result;
      } finally {
        // A stop() during fn (Settings closed while the reply was in flight) ends the repeats.
        const delay = stops === started ? delayFn(result) : null;
        if (delay !== null) entry.after(delay);
      }
    },
  };
  polls[name] = entry;
  return entry;
}
/**
 * Run one button's action: the button is disabled while fn works and enabled
 * again when it ends. A failure goes to onError; without onError it reaches
 * the caller.
 */
async function busyAction(button, fn, onError) {
  button.disabled = true;
  try {
    await fn();
  } catch (error) {
    if (!onError) throw error;
    onError(error);
  } finally {
    button.disabled = false;
  }
}
/*
 * Home Assistant lets this page reach the worker through an ingress session,
 * a cookie that the Home Assistant tab renews. When the tab sleeps, the
 * session can lapse and every request gets HTTP 401 before it reaches the
 * worker. The page then asks Home Assistant, through the parent window, for a
 * new session and sends the request once more. If that fails too, a banner
 * asks the owner to reload; the HTTP code is never shown.
 */
const SESSION_EXPIRED = "Your Home Assistant session expired. Reload the page to continue.";
let ingressRenewal = null;
/** The app's slug from the Home Assistant address of this panel, or "" when the address does not show it. */
function ingressSlug(parentPath) {
  const match = /^\/(?:app|hassio\/ingress)\/([a-z0-9_]+)\/?$/.exec(parentPath || "");
  return match ? match[1] : "";
}
/**
 * Ask Home Assistant for a new ingress session and store it as the frontend
 * does. Newer Home Assistant has a command for this; older releases pass the
 * request to the Supervisor. True when a new session cookie was set.
 */
async function renewIngressSession() {
  let hass = null;
  let parentPath = "";
  try {
    if (window.parent === window) return false;
    hass = window.parent.document.querySelector("home-assistant")?.hass;
    parentPath = window.parent.location.pathname;
  } catch (_) {
    return false; // Not inside the Home Assistant frontend.
  }
  if (typeof hass?.callWS !== "function") return false;
  const slug = ingressSlug(parentPath);
  const requests = [];
  if (slug) requests.push({ type: "supervisor/ingress/session", slug });
  requests.push({ type: "supervisor/api", endpoint: "/ingress/session", method: "post" });
  for (const request of requests) {
    try {
      const reply = await hass.callWS(request);
      const session = reply?.session ?? reply?.data?.session;
      if (typeof session !== "string" || !session) continue;
      const secure = location.protocol === "https:" ? ";Secure" : "";
      document.cookie = `ingress_session=${session};path=/api/hassio_ingress/;SameSite=Strict${secure}`;
      return true;
    } catch (_) {
      // Try the older request next.
    }
  }
  return false;
}
/** Show or hide the banner that asks the owner to reload the page. */
function showSessionExpired(expired) {
  $("session-banner").hidden = !expired;
}
// Reload the Home Assistant tab, which starts a new session; this page alone when it is not inside one.
$("session-reload").onclick = () => {
  try {
    if (window.parent !== window) return window.parent.location.reload();
  } catch (_) {
    // A parent on another origin: reload this page only.
  }
  location.reload();
};
let sessionGeneration = 0;
// Every request to the worker ends after this many milliseconds when it gets no answer. When the limit
// passes the page is free again, the typed text stays, and a plain line says nobody knows whether the
// request arrived. The page never sends the request again by itself.
const REQUEST_TIMEOUT_MS = 15000;
// Eight requests are known to take longer, each named here. Two get this limit: the download of a file for
// the share sheet (fileForShare), and the message send that carries attached files (chat-compose.js).
const LONG_REQUEST_TIMEOUT_MS = 60000;
// The third is the clone of a repository: the worker answers when git ends, and stops git after 300 seconds.
const CLONE_PATH = "github/repos/clone";
const CLONE_TIMEOUT_MS = 310000;
// The other five are Remote Control requests (remote_host.py): a new pairing code, a stop, Full access, and
// the two a Take back press sends. The worker gives a new pairing code 90 seconds and a stop 30 seconds;
// ending a command that passed its limit takes up to 6 seconds more.
const REMOTE_PAIR_TIMEOUT_MS = 110000;
// A stop takes up to 30 seconds plus cleanup, and two can run back to back. Full access uses this limit
// because changing it restarts Remote Control when it is on; a Take back uses it for the stop its route
// runs and for the start that follows it (chat-thread.js).
const REMOTE_STOP_TIMEOUT_MS = 90000;
/** The plain error of a request that reached its limit: nobody knows whether it arrived. */
function timeoutError(limitMs) {
  return workerError(
    `The worker did not answer within ${Math.round(limitMs / 1000)} seconds. ` +
      "Nobody knows whether it arrived. Nothing was sent again.",
  );
}
/**
 * fetch() for the worker: on HTTP 401 renew the ingress session and send the
 * request once more. Requests that fail together share one renewal, and a
 * request sent before a renewal finished is sent again without a new one.
 * Every request carries a limit (options.limitMs, REQUEST_TIMEOUT_MS by
 * default) for all of it, a session renewal and the whole body included: when
 * it passes the request ends and throws a plain error that says nobody knows
 * whether the request arrived. A signal of the caller ends the request too;
 * that is not a timeout.
 */
async function pageFetch(url, options = {}) {
  const { limitMs = url === CLONE_PATH ? CLONE_TIMEOUT_MS : REQUEST_TIMEOUT_MS, signal, ...rest } = options;
  const generation = sessionGeneration;
  const controller = new AbortController();
  const relayCallerSignal = () => controller.abort();
  signal?.addEventListener("abort", relayCallerSignal, { once: true });
  if (signal?.aborted) controller.abort(); // An already-ended request ends at once, as before.
  const timer = setTimeout(() => controller.abort(), limitMs);
  try {
    const send = async () => {
      const answer = await fetch(url, { ...rest, signal: controller.signal });
      // Wait for the whole body while the limit runs; the caller then reads the kept copy at once.
      await answer.clone().arrayBuffer();
      return answer;
    };
    const response = await send();
    if (response.status !== 401) {
      showSessionExpired(false); // The session works again, for example after a sign-in in another tab.
      return response;
    }
    let renewed = generation !== sessionGeneration;
    if (!renewed) {
      ingressRenewal ||= renewIngressSession()
        .then((ok) => {
          if (ok) sessionGeneration += 1;
          return ok;
        })
        .finally(() => {
          ingressRenewal = null;
        });
      // Home Assistant's answer to the renewal has no limit of its own, so this request's end stops the wait.
      const ended = new Promise((_, reject) => {
        controller.signal.addEventListener("abort", () => reject(controller.signal.reason), { once: true });
      });
      renewed = await Promise.race([ingressRenewal, ended]);
    }
    const retry = renewed ? await send() : response;
    showSessionExpired(retry.status === 401);
    if (retry.status === 401) throw workerError(SESSION_EXPIRED, 401);
    return retry;
  } catch (error) {
    // The limit passed and the caller did not end the request: say nobody knows whether it arrived.
    if (controller.signal.aborted && !signal?.aborted) {
      ingressRenewal = null; // A renewal that never answers must not hold the next request too.
      throw timeoutError(limitMs);
    }
    throw error;
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", relayCallerSignal);
  }
}
/**
 * Send a JSON request to the worker API and return the parsed response. An
 * options object with limitMs sets the request's limit; without it the
 * request carries the default REQUEST_TIMEOUT_MS.
 */
async function api(path, body, method, { limitMs } = {}) {
  const response = await pageFetch(path.replace(/^\//, ""), {
    method: method || (body === undefined ? "GET" : "POST"),
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    ...(limitMs === undefined ? {} : { limitMs }),
  });
  const data = await response.json().catch(() => null);
  if (!data)
    throw workerError(
      `The worker returned HTTP ${response.status}. Try refreshing.`,
      response.status,
    );
  if (!response.ok || !data.ok)
    throw workerError(
      data.error || `The worker returned HTTP ${response.status}.`,
      response.status,
      Boolean(data.error),
    );
  return data;
}

/** Build an error that keeps the HTTP status so callers can tell 404 apart; answered: the words are the worker's own. */
function workerError(message, status, answered = false) {
  const error = new Error(message);
  error.status = status;
  error.answered = answered;
  return error;
}
/** Create an element with the given text and optional class name. */
function textNode(tag, text, className) {
  const node = document.createElement(tag);
  node.textContent = text || "";
  if (className) node.className = className;
  return node;
}
/** Show or clear the error line above the composer. The connection line speaks for a lost read (chat-connection.js). */
function showError(error) {
  if (error?.lostRead) return;
  $("error").textContent = error ? String(error.message || error) : "";
  $("error").hidden = !error;
}
// The Home Assistant app shows this page in a web view (WKWebView on iPhone and iPad, a WebView on Android) that
// ignores the download attribute and Content-Disposition: attachment, so a download link does nothing there. Where
// that web view has the system share sheet, a tap shares the file instead; its Save Image and Save to Files keep it.
const IN_HA_APP = /Home Assistant\/|; wv\)/.test(navigator.userAgent);
// The share sheet refuses or mislabels a file of an unknown type, and the files route always answers
// application/octet-stream, so the type comes from the name for the kinds Codex usually makes.
const SHARE_TYPES = {
  png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg", gif: "image/gif", webp: "image/webp",
  pdf: "application/pdf", txt: "text/plain", md: "text/markdown", csv: "text/csv", json: "application/json",
};
/** Return the file at url, fetched for the share sheet, typed by its name where the server gives no useful type. */
async function fileForShare(url, name) {
  // The download of a file for the share sheet: a large file can need more than the short limit.
  const response = await pageFetch(url, { cache: "no-store", limitMs: LONG_REQUEST_TIMEOUT_MS });
  if (!response.ok) throw new Error("The file could not be loaded. Try again.");
  const blob = await response.blob();
  const extension = name.includes(".") ? name.split(".").pop().toLowerCase() : "";
  return new File([blob], name, { type: SHARE_TYPES[extension] || blob.type || "application/octet-stream" });
}
// One for the page, not for each link: there is one share sheet, and a redraw of the chat makes new links.
let shareBusy = false;
/**
 * In the Home Assistant app, make a tap on a download link open the share sheet with the file. Elsewhere, and
 * where the web view has no share sheet, the link downloads as before. A tap fetches the file; if the web view then
 * refuses the share because the tap is too old, the link asks for a second tap, which shares the kept file at once.
 * In every other case the file is dropped, so the next save gets it as it is then.
 */
function offerAppSave(link, name) {
  if (!IN_HA_APP || typeof navigator.share !== "function" || typeof navigator.canShare !== "function") return;
  const label = link.textContent;
  let kept = null;
  link.addEventListener("click", async (event) => {
    event.preventDefault();
    if (shareBusy) return;
    shareBusy = true;
    showError(null);
    let file = kept;
    kept = null;
    try {
      file ||= await fileForShare(link.href, name);
      if (!navigator.canShare({ files: [file] }))
        throw new Error("This app cannot save this file. Open Home Assistant in a web browser to download it.");
      await navigator.share({ files: [file] });
    } catch (error) {
      if (error?.name === "NotAllowedError" && file) kept = file;
      else if (error?.name !== "AbortError") showError(error); // AbortError: the user closed the share sheet.
    } finally {
      link.textContent = kept ? "Tap again to save" : label;
      shareBusy = false;
    }
  });
}
/**
 * Format a timestamp in the browser's locale as a day and month, or as a full
 * date and time when full is set. Returns "" for a value that is not a date.
 */
function dateLabel(value, full = false) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return full
    ? date.toLocaleString([], { dateStyle: "medium", timeStyle: "short" })
    : date.toLocaleDateString([], { month: "short", day: "numeric" });
}
/** "12s", "1m 05s", or "1h 02m": how long the running exchange has taken so far. */
function elapsedLabel(ms) {
  const total = Math.max(0, Math.floor(ms / 1000));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = String(total % 60);
  if (hours) return `${hours}h ${String(minutes).padStart(2, "0")}m`;
  return minutes ? `${minutes}m ${seconds.padStart(2, "0")}s` : `${seconds}s`;
}
/** A check result that proves something did not work. */
const FAILED_CHECK_STATUSES = new Set(["failed"]);
/** Check results that could not confirm anything either way; they are not a failure. */
const UNCONFIRMED_CHECK_STATUSES = new Set(["issues", "unavailable"]);
/** The words of a row, the same ones the closed line and the line under the answer count. */
const CHECK_LABELS = {passed: "Passed", failed: "Failed", observed: "Readback"};
/** Count an exchange's checks by kind: real failures apart from checks that could not confirm. */
function checkCounts(checks) {
  const count = kinds => checks.filter(check => kinds.has(check.status)).length;
  return {failed: count(FAILED_CHECK_STATUSES), unconfirmed: count(UNCONFIRMED_CHECK_STATUSES)};
}
/** Say "1 failed", "2 not confirmed" or both, for the closed line; "" when there is neither. */
function checkCountText({failed, unconfirmed}) {
  return [failed && `${failed} failed`, unconfirmed && `${unconfirmed} not confirmed`].filter(Boolean).join(", ");
}
/**
 * Build the collapsed checks block of an answer: one expandable row per check with its result and details. It stays
 * closed under the answer. The closed line counts the failed and the not confirmed results apart, so a failed check
 * shows without opening the block; only a failure is red. Returns null when the turn has no checks.
 */
function renderVerification(turn) {
  const checks = turn.verification || [];
  if (!checks.length) return null;
  const section = textNode("details", "", "verification disclosure");
  const counts = checkCounts(checks);
  const title = checks.length === 1 ? "Check and readback" : `Checks and readback (${checks.length})`;
  const counted = checkCountText(counts);
  const summary = textNode("summary", counted ? `${title} · ${counted}` : title);
  if (counts.failed) summary.classList.add("has-failed");
  else if (counts.unconfirmed) summary.classList.add("has-unconfirmed");
  section.append(summary);
  for (const check of checks) {
    const row = textNode("details", "", `verification-result disclosure is-${check.status}`);
    const label = CHECK_LABELS[check.status] || "Not confirmed";
    row.append(textNode("summary", `${label} · ${check.entity_id || check.path || check.target || check.operation}`));
    if (check.message) row.append(textNode("pre", check.message));
    if (check.state !== undefined) row.append(textNode("p", `State: ${check.state}${check.expected_state !== null ? ` · Expected: ${check.expected_state}` : ""}`));
    if (check.attributes && Object.keys(check.attributes).length) row.append(textNode("pre", JSON.stringify(check.attributes, null, 2)));
    if (check.checked_at) row.append(textNode("small", dateLabel(check.checked_at, true)));
    section.append(row);
  }
  return section;
}
/** Format the exchange's duration, or return "" when its start or end was not saved. */
function workedLabel(turn) {
  const started = Date.parse(turn?.started_at || "");
  const completed = Date.parse(turn?.completed_at || "");
  if (!Number.isFinite(started) || !Number.isFinite(completed) || completed < started) return "";
  return `Worked for ${elapsedLabel(completed - started)}`;
}
/** Build the small pin icon shown beside pinned chat titles. */
/** One 24 px Material Design icon, the set Home Assistant uses, filled with the text color. */
function mdiIcon(path, className) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.classList.add("row-icon", className);
  const shape = document.createElementNS("http://www.w3.org/2000/svg", "path");
  shape.setAttribute("d", path);
  svg.append(shape);
  return svg;
}
/** mdiPin: a pinned chat. */
function pinIcon() {
  return mdiIcon("M16,12V4H17V2H7V4H8V12L6,14V16H11.2V22H12.8V16H18V14L16,12Z", "pin-icon");
}
/** mdiClockOutline: a message that waits in the queue. */
function queueIcon() {
  return mdiIcon(
    "M12,20A8,8 0 0,0 20,12A8,8 0 0,0 12,4A8,8 0 0,0 4,12A8,8 0 0,0 12,20M12,2A10,10 0 0,1 22,12A10,10 0 0,1 12,22C6.47,22 2,17.5 2,12A10,10 0 0,1 12,2M12.5,7V12.25L17,14.92L16.25,16.15L11,13V7H12.5Z",
    "queue-icon",
  );
}
/** mdiMessageOutline: an ordinary chat. */
function chatIcon() {
  return mdiIcon("M20,2H4A2,2 0 0,0 2,4V22L6,18H20A2,2 0 0,0 22,16V4A2,2 0 0,0 20,2M20,16H5.17L4,17.17V4H20V16Z", "chat-icon");
}
/** A small spinner for a chat that is working now. */
function spinnerIcon() {
  const spinner = textNode("span", "", "row-icon row-spinner");
  spinner.setAttribute("aria-hidden", "true");
  return spinner;
}
/**
 * The Home Assistant theme variables the page reads, by name without the leading "--". Home Assistant sets them on
 * its own document; the page runs in an iframe and does not inherit them, so haTheme() copies them to this page's
 * root. Each use in chat.css and studio.css has a fallback, so a name a frontend version lacks changes nothing.
 */
const haThemeTokens = [
  // Colors: studio.css maps these onto the page's own --bg, --sidebar, --surface, --text, --muted, --line and --accent.
  "primary-color", "primary-background-color", "secondary-background-color", "card-background-color",
  "primary-text-color", "secondary-text-color", "divider-color", "disabled-text-color", "error-color", "warning-color",
  "text-light-primary-color",
  // Filled buttons and filled fields, as on the add-on's Configuration tab.
  "ha-color-fill-primary-loud-resting", "ha-color-on-primary-loud",
  "input-fill-color", "input-ink-color", "input-label-ink-color", "input-idle-line-color",
  // Font and type scale.
  "ha-font-family-body", "ha-font-size-s", "ha-font-size-m",
];
/** The filled colors that carry text, each with the variable of the text on it. */
const haFillTokens = [
  ["primary-color", "text-light-primary-color"],
  ["ha-color-fill-primary-loud-resting", "ha-color-on-primary-loud"],
];
/** The least contrast of white text on a filled color (WCAG 2, level AA). */
const MIN_CONTRAST = 4.5;
// A canvas turns any opaque CSS color into #rrggbb; nothing is drawn on it.
const colorReader = document.createElement("canvas").getContext("2d");
/** The WCAG contrast of white text on a color, given as red, green and blue from 0 to 255. */
function whiteContrast(channels) {
  const [red, green, blue] = channels.map((channel) => {
    const part = channel / 255;
    return part <= 0.04045 ? part / 12.92 : ((part + 0.055) / 1.055) ** 2.4;
  });
  return 1.05 / (0.2126 * red + 0.7152 * green + 0.0722 * blue + 0.05);
}
/**
 * A darker form of a color on which white text is easy to read, or "" when the color can stay: it passes
 * already, or it cannot be read. Home Assistant's own blue has a fixed darker blue; any other color loses 5 %
 * of its light at a time until it passes.
 */
function darkerFill(color) {
  colorReader.fillStyle = "#000000"; // The canvas keeps this black when it cannot read the color; black passes.
  colorReader.fillStyle = color;
  const hex = colorReader.fillStyle;
  if (!/^#[0-9a-f]{6}$/.test(hex)) return "";
  if (hex === "#009ac7") return "#00708f";
  const channels = [1, 3, 5].map((start) => parseInt(hex.slice(start, start + 2), 16));
  let darker = channels;
  for (let percent = 95; whiteContrast(darker) < MIN_CONTRAST; percent -= 5)
    darker = channels.map((channel) => Math.round((channel * percent) / 100));
  return darker === channels ? "" : `rgb(${darker.join(", ")})`;
}
/**
 * Follow Home Assistant's theme: copy its variables to this page's root and set data-theme to light or dark. A
 * variable the theme does not set is removed, so a theme change never leaves an old color behind. In the light
 * theme, a filled color too light for white text is made darker on this page, with white text on it. With no parent
 * window (the standalone preview) or one the page may not read, the page keeps its own palette and the system's
 * light or dark setting.
 */
function haTheme() {
  let dark = matchMedia("(prefers-color-scheme: dark)").matches;
  try {
    if (window.parent !== window) {
      const host = window.parent.document.querySelector("home-assistant") || window.parent.document.documentElement;
      const style = window.parent.getComputedStyle(host);
      if (typeof host.hass?.themes?.darkMode === "boolean") dark = host.hass.themes.darkMode;
      else if (style.colorScheme === "dark") dark = true;
      else if (style.colorScheme === "light") dark = false;
      for (const token of haThemeTokens) {
        const value = style.getPropertyValue("--" + token).trim();
        if (value) document.documentElement.style.setProperty("--" + token, value);
        else document.documentElement.style.removeProperty("--" + token);
      }
      for (const [fill, text] of dark ? [] : haFillTokens) {
        const darker = darkerFill(style.getPropertyValue("--" + fill).trim());
        if (!darker) continue;
        document.documentElement.style.setProperty("--" + fill, darker);
        document.documentElement.style.setProperty("--" + text, "#ffffff");
      }
    }
  } catch (_error) { /* A cross-origin parent: keep the page's own palette. */ }
  document.documentElement.dataset.theme = dark ? "dark" : "light";
}
