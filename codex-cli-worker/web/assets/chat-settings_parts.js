"use strict";
// The sign-in page's own parts, cut from chat-settings.js so that neither file passes the size limit: the page's
// button and the row that holds buttons, the two reads that ask the worker for a code, leaving the page for the
// chat, the three views it draws, and the presses that open and close it. The page must load it with
// chat-settings.js and shares its one scope: that file holds the page's state (signinPage), its drawing
// (renderSigninPage) and the sign-in state (renderLogin), and this file reads nothing of theirs while it loads.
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
 * code whose time is over can still wait at the worker, which must cancel it before it makes another. The worker keeps
 * the code of a failed sign-in, so a failure without one stopped before Codex gave a code.
 */
function signinEndedView(auth) {
  const timeOver = signinCodeEnded(auth);
  const ended = timeOver || auth.status === "failed";
  const reason = timeOver ? "Its time is over. Get a new code to sign in."
    : ended ? auth.error || "The last sign-in did not finish." : "No code is waiting.";
  const endedTitle = auth.user_code ? "This code has ended" : "The sign-in did not start";
  return {
    step: 2, title: ended ? endedTitle : "Get a code for ChatGPT", help: "",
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
