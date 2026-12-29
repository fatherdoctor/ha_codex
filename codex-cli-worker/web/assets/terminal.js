"use strict";
/**
 * The Terminal row above Settings, and the section it opens over the chat.
 * - The row shows only when the worker answers terminal/status with 200: the option is on and an administrator asks.
 * - The first time in a browser, the section says what the terminal can do and waits for "Open the terminal".
 *   Later it opens at once, and the text stays behind "What can the terminal do?".
 * - The terminal is a frame with the address terminal/. Leaving the section removes the frame; the session goes on
 *   in tmux. While the frame has the focus, the browser gives every key to the frame, so no shortcut of this page acts.
 */
(() => {
  const OPENED_MARK = "codex-terminal-opened";
  const row = $("terminal-row");
  const section = $("terminal-section");
  const about = $("terminal-about");
  const help = $("terminal-help");
  // Also right when storage is blocked: the text then comes back only after a reload.
  let opened = false;
  // Counts the tries to open and the exits, so an answer that comes too late changes nothing.
  let attempt = 0;

  /** True when "Open the terminal" was pressed in this browser before. */
  function openedBefore() {
    try {
      return opened || localStorage.getItem(OPENED_MARK) === "1";
    } catch {
      return opened;
    }
  }

  /** Remember that the owner read the text and opened the terminal. */
  function rememberOpened() {
    opened = true;
    try {
      localStorage.setItem(OPENED_MARK, "1");
    } catch {
      // Storage is blocked (a private window): the text shows again on the next visit.
    }
  }

  /** Show one state of the section: "about", "opening", "problem" or "frame". Only "frame" keeps the frame. */
  function show(view) {
    about.hidden = $("terminal-open").hidden = view !== "about";
    help.hidden = view === "about";
    help.setAttribute("aria-expanded", "false");
    $("terminal-opening").hidden = view !== "opening";
    $("terminal-problem").hidden = view !== "problem";
    if (view === "frame") return;
    $("terminal-windows").hidden = true;
    // Remove the element, not only its address: a frame that loads another address first asks ttyd's page, and that
    // page answers with the browser's "Leave site?" window.
    $("terminal-frame").replaceChildren();
  }

  /** The reason in an answer that is not 200: plain text or the "error" of a JSON answer; an HTML page has none. */
  async function reasonOf(response) {
    const type = response.headers.get("Content-Type") || "";
    let reason = "";
    if (type.includes("json")) reason = String((await response.json().catch(() => null))?.error || "");
    else if (type.startsWith("text/plain")) reason = await response.text();
    // The page says this sentence itself.
    reason = reason.replace(/^The terminal is not available\.\s*/, "").trim();
    return reason ? reason[0].toUpperCase() + reason.slice(1) : `The app answered with HTTP ${response.status}.`;
  }

  /** GET an address of the terminal; an answer other than 200 is an error with its reason. */
  async function ask(address) {
    const response = await pageFetch(address, { cache: "no-store" });
    if (response.status !== 200) throw workerError(await reasonOf(response), response.status);
    return response;
  }

  /** Put the terminal's frame in the section, and give it the keyboard once it has loaded. */
  function addFrame() {
    const frame = document.createElement("iframe");
    frame.title = "Terminal";
    frame.src = "terminal/";
    frame.addEventListener("load", () => {
      // A window or the list of chats that was opened meanwhile keeps the focus.
      if (document.querySelector("dialog:modal") || document.querySelector("main").inert) return;
      frame.contentWindow?.focus();
    });
    $("terminal-frame").replaceChildren(frame);
  }

  /** Ask for the status and the page, then show the terminal, or the reason why it is not there. */
  async function connect() {
    const mine = ++attempt;
    show("opening");
    try {
      const status = await (await ask("terminal/status")).json();
      if (mine !== attempt) return;
      // A frame does not tell which status its page came with, so ask for the page once before the frame does.
      const page = await ask("terminal/");
      page.body?.cancel().catch(() => {});
      if (mine !== attempt) return;
      show("frame");
      $("terminal-windows").hidden = !(status.windows > 0);
      addFrame();
    } catch (error) {
      if (mine !== attempt) return;
      $("terminal-reason").textContent = error.status ? error.message : "The app did not answer.";
      show("problem");
      $("terminal-retry").focus();
    }
  }

  /** Open the section in the place of the chat. */
  function enter() {
    sidebar(false);
    if (!section.hidden) return;
    document.body.dataset.terminal = "open";
    row.setAttribute("aria-current", "true");
    section.hidden = false;
    $("terminal-title").focus();
    if (openedBefore()) connect();
    else show("about");
  }

  /** Return to the chat, which kept its place and its work. */
  function leave() {
    if (section.hidden) return;
    attempt += 1;
    show("about");
    section.hidden = true;
    row.removeAttribute("aria-current");
    delete document.body.dataset.terminal;
  }

  row.onclick = enter;
  $("terminal-open").onclick = () => {
    rememberOpened();
    connect();
  };
  $("terminal-retry").onclick = connect;
  help.onclick = () => {
    about.hidden = !about.hidden;
    help.setAttribute("aria-expanded", String(!about.hidden));
  };
  $("terminal-back").onclick = () => {
    leave();
    // On a phone the row is in the closed list of chats, so the focus goes to the button that opens the list.
    ($("sidebar").inert ? $("phone-history") : row).focus();
  };
  $("new-chat").addEventListener("click", leave);
  $("chat-list").addEventListener("click", (event) => {
    if (event.target.closest(".row-main")) leave();
  });
  // The scheduled runs in Settings have links that open a chat (chatLink in schedules.js).
  document.addEventListener("click", (event) => {
    if (event.target.closest?.('dialog a[href="#"]')) leave();
  });

  // No row without the terminal: the option is off (404), the person is not an administrator (403), or no answer.
  pageFetch("terminal/status", { cache: "no-store" })
    .then((response) => {
      row.hidden = response.status !== 200;
    })
    .catch(() => {});
})();
