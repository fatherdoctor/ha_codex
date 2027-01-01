"use strict";
/**
 * Two banners above the chat, from the worker's /update-status:
 * - "Version X is installed. The chat works now; restart Home Assistant when it suits you to load the integration.
 *   Its new sensors and actions appear only after that restart."
 *   while Home Assistant runs another version of the integration than the one on disk (or none, after the first
 *   install), but only once the sign-in is done: a first install finishes on the sign-in pages first. The reply does
 *   not tell a first install from an update, so the page decides from the sign-in page's showing, and the sentence
 *   holds for both;
 * - "Update available: version X" while Supervisor offers a newer app, with a link to the app's Info page.
 * The app never updates or restarts anything itself. Dismiss hides a banner for that version only, in this
 * browser; a newer version shows it again.
 */
const UPDATE_DISMISSED_KEY = "codex-update-banners-dismissed";
// The last read of /update-status; the restart banner is redrawn from it when the sign-in page changes.
let updateStatus = null;

/** Return the dismissed version of each banner, as {restart: "x", update: "y"}; empty when storage is blocked. */
function dismissedUpdateBanners() {
  try {
    const saved = JSON.parse(localStorage.getItem(UPDATE_DISMISSED_KEY) || "{}");
    return saved && typeof saved === "object" ? saved : {};
  } catch {
    return {};
  }
}

/** Remember that the owner dismissed this banner for this version; without storage it stays hidden until reload. */
function rememberDismissedUpdateBanner(kind, version) {
  try {
    localStorage.setItem(UPDATE_DISMISSED_KEY, JSON.stringify({ ...dismissedUpdateBanners(), [kind]: version }));
  } catch {
    // Storage is blocked (a private window): the banner comes back on the next visit.
  }
}

/**
 * Whether the restart banner waits for the sign-in: the sign-in page takes the place of the chat, or the
 * page has not yet said whether the sign-in is done (index.html holds the wait for its first answers).
 */
function restartBannerWaiting() {
  return !$("signin-page").hidden || document.documentElement.hasAttribute("data-signin-wait");
}

/** Show one banner for a version, unless the owner dismissed it for that version. */
function showUpdateBanner(kind, version, text) {
  const banner = $(`${kind}-banner`);
  banner.hidden = !version || dismissedUpdateBanners()[kind] === version
    || (kind === "restart" && restartBannerWaiting());
  if (!version) return;
  $(`${kind}-banner-text`).textContent = text;
  $(`${kind}-banner-dismiss`).onclick = () => {
    banner.hidden = true;
    rememberDismissedUpdateBanner(kind, version);
  };
}

/** Redraw the restart banner from the last read, when the sign-in page starts or ends. */
function refreshRestartBanner() {
  if (updateStatus)
    showUpdateBanner("restart", updateStatus.restart_version, restartWords(updateStatus.restart_version));
}

/** A first install and an update read alike. */
function restartWords(version) {
  return `Version ${version} is installed. The chat works now; restart Home Assistant when it suits you to ` +
    "load the integration. Its new sensors and actions appear only after that restart.";
}

/** The restart banner comes and goes with the sign-in page and with the end of the first wait. */
function followSignInPage() {
  const observer = new MutationObserver(refreshRestartBanner);
  observer.observe($("signin-page"), { attributes: true, attributeFilter: ["hidden"] });
  observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-signin-wait"] });
}

/** Read the worker's update status once, when the page opens. */
async function loadUpdateBanners() {
  const data = await api("update-status").catch(() => null);
  if (!data) return;
  updateStatus = data;
  showUpdateBanner("restart", data.restart_version, restartWords(data.restart_version));
  showUpdateBanner("update", data.update_version, `Update available: version ${data.update_version}`);
  const link = $("update-banner-open");
  const linked = typeof data.info_url === "string" && data.info_url.startsWith("/config/app/");
  link.hidden = !linked;
  if (linked) link.href = data.info_url;
  else link.removeAttribute("href");
  followSignInPage();
}

loadUpdateBanners();
