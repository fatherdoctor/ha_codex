"""The Codex device sign-in: the `codex login --device-auth` flow, the sign-in state the page reads, the
cancel and the sign-out, and the checks that record what OpenAI last said about the sign-in.

This code was moved out of server.py. Each function here takes the worker's names as its first argument, a
`WorkerNames` that server.py builds once for itself, and reads them at the moment of the call: every reader of that
object reads the name in server.py then, so a test that replaces a name on server reaches the moved code too. The
state (the sign-in state and its lock, the sign-in process through the one getter and the one setter, the check of
OpenAI's last answer with its lock) and the mark of an automatic sign-in stay in server.py, and this module never
imports server.py.

The one-time code never reaches a failure notice, and every `codex` output passes `redact` before it is kept.
"""
from __future__ import annotations

import re
import subprocess
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import remote_host
from account_access import rejected_sign_in_error
from worker_constants import AUTH_NOTIFY_ID, CODE_LIFETIME_RE, DEVICE_CODE_RE, SIGN_IN_ERROR_LINE_RE, URL_RE
from worker_state import WorkerPaths, WorkerState


# `codex login status` only reads the local auth.json, so a sign-in that OpenAI has revoked
# still reads as signed in. Task failures share the explicit passive sign-in
# markers; retain only this exact additional phrase observed on a revoked sign-in.
# A generic HTTP 401 from the task's own work is not a ChatGPT sign-in signal.
SIGN_IN_REJECTED_RE = re.compile(
    r"\bworkspace routing discovery unauthorized \(401\)(?!\w)",
    re.IGNORECASE,
)
# The sentence a failed turn leaves in the chat. It names the place a person knows (the Codex app, the name the
# start-up notice below uses) and never a name of the worker's own: "the worker page" is on no screen.
SIGN_IN_EXPIRED_SUMMARY = "Your ChatGPT sign-in has expired or was revoked. Sign in again in the Codex app."
SIGN_IN_EXPIRED_MESSAGE = "Signed out: OpenAI no longer accepts this sign-in (it expired or was revoked). Sign in again."

# Why a sign-out was refused or did not count as done.
SIGN_OUT_BUSY = "Wait for the working chats to finish before signing out."
SIGN_OUT_UNFINISHED = "The sign-out did not finish. You are still signed in. Try again."

# Sign-in states during which the page keeps the code on screen and offers Cancel.
SIGN_IN_PENDING = {"queued", "starting", "waiting_for_user"}

# The sign-in state fields that hold a code, its link and its lifetime, cleared when a sign-in ends.
CLEARED_SIGN_IN_CODE = {
    "verification_url": "", "user_code": "", "qr_url": "", "output": "", "error": "", "expires_at": "",
    "code_deadline": None,
}

_SIGNATURE_NOW = object()


class WorkerNames:
    """The names of server.py that the moved sign-in code reads.

    Each one is a small function that reads the name in server.py at the moment of the call, so a test that
    replaces a name on server reaches the moved code too. They are the sign-in state with its lock, the sign-in
    process through the one getter and the one setter, the check of OpenAI's last answer with its lock, the mark of
    an automatic sign-in, Codex and the worker around it, the log's clock with the rules that read `codex login`
    output, the three notifications with the id they are posted under, and the functions tests replace.
    """

    def __init__(self, paths: WorkerPaths, state: WorkerState,
                 codex_binary: Callable[[], str],
                 codex_binary_path: Callable[[], str | None], codex_env: Callable[[], dict[str, str]],
                 codex_workdir: Callable[[], str], redact: Callable[[str], str],
                 write_task_log: Callable[[str, str, str], None], active_task_id: Callable[[], str | None],
                 stop_remote_control_for_sign_out: Callable[[], None], forget_default_model: Callable[[], None],
                 refresh_usage_status_async: Callable[..., None],
                 utc_now: Callable[[], str], clean_cli_text: Callable[[str], str],
                 notify: Callable[..., None], create_persistent_notification: Callable[[str, str, str], bool],
                 dismiss_persistent_notification: Callable[[str], None],
                 auth_signature: Callable[[], Any], codex_login_status: Callable[[], dict[str, Any]],
                 codex_local_login_status: Callable[[], dict[str, Any]],
                 start_codex_login_flow: Callable[..., dict[str, Any]],
                 update_auth_state: Callable[..., None], auth_status_payload: Callable[[], dict[str, Any]]) -> None:
        """Keep the readers; each reads the name in server.py at the moment of the call."""
        self.paths = paths
        self.state = state
        self.codex_binary = codex_binary
        self.codex_binary_path = codex_binary_path
        self.codex_env = codex_env
        self.codex_workdir = codex_workdir
        self.redact = redact
        self.write_task_log = write_task_log
        self.active_task_id = active_task_id
        self.stop_remote_control_for_sign_out = stop_remote_control_for_sign_out
        self.forget_default_model = forget_default_model
        self.refresh_usage_status_async = refresh_usage_status_async
        self.utc_now = utc_now
        self.clean_cli_text = clean_cli_text
        self.notify = notify
        self.create_persistent_notification = create_persistent_notification
        self.dismiss_persistent_notification = dismiss_persistent_notification
        self.auth_signature = auth_signature
        self.codex_login_status = codex_login_status
        self.codex_local_login_status = codex_local_login_status
        self.start_codex_login_flow = start_codex_login_flow
        self.update_auth_state = update_auth_state
        self.auth_status_payload = auth_status_payload


def sign_in_rejected(text: Any) -> bool:
    """Return True when an error text says OpenAI refused the sign-in (revoked or expired), not a network fault."""
    return rejected_sign_in_error(text) or bool(SIGN_IN_REJECTED_RE.search(str(text or "")))


def _auth_signature(worker: WorkerNames) -> tuple[int, int] | None:
    """Return the size and change time of auth.json, or None when it does not exist."""
    try:
        info = (worker.paths.codex_home / "auth.json").stat()
    except OSError:
        return None
    return (info.st_size, info.st_mtime_ns)


def record_sign_in_check(worker: WorkerNames, result: str, signature: Any = _SIGNATURE_NOW) -> bool:
    """Remember what OpenAI said about a sign-in: "ok" or "rejected".

    `signature` is the auth.json signature taken when the request that got the answer started.
    When the file has changed since (the user signed in again or out while it ran), the answer
    was about the old sign-in and is dropped. Returns whether the answer was kept.
    """
    with worker.state.sign_in_check_lock:
        current = worker.auth_signature()
        if signature is not _SIGNATURE_NOW and signature != current:
            return False
        worker.state.sign_in_check.update(result=result, auth_signature=current, checked_at=worker.utc_now())
        return True


def sign_in_server_state(worker: WorkerNames) -> dict[str, str]:
    """Return OpenAI's last answer for the current auth.json ("ok", "rejected" or "unchecked") and when it came."""
    with worker.state.sign_in_check_lock:
        check = worker.state.sign_in_check
        current = check["auth_signature"] is not None and check["auth_signature"] == worker.auth_signature()
        if not current or not check["result"]:
            return {"result": "unchecked", "checked_at": ""}
        return {"result": str(check["result"]), "checked_at": str(check["checked_at"])}


def codex_login_status(worker: WorkerNames) -> dict[str, Any]:
    """Return whether Codex is signed in: the CLI's local check, overruled when OpenAI last refused this sign-in.

    `server_check` says what OpenAI last answered for the current auth.json: "ok", "rejected" or
    "unchecked". The answer comes from the usage read and from task errors, so this never calls out.
    A refusal by OpenAI is an answer too, so it stands also when the local check did not finish.
    """
    result = worker.codex_local_login_status()
    server = sign_in_server_state(worker)
    result["server_check"] = server["result"]
    result["server_checked_at"] = server["checked_at"]
    if server["result"] == "rejected" and (result["status_ok"] or sign_in_unknown(result)):
        result["status_ok"] = False
        result["status_known"] = True
        result["message"] = SIGN_IN_EXPIRED_MESSAGE
    return result


def sign_in_unknown(login: dict[str, Any]) -> bool:
    """Return True when the sign-in check did not finish, so its `status_ok` of false does not mean signed out."""
    return login.get("status_known") is False


def codex_local_login_status(worker: WorkerNames) -> dict[str, Any]:
    """Ask the Codex CLI whether it is logged in; return that, whether auth.json exists, and the CLI's message.

    `status_known` says whether the check finished. It is false after a timeout, an error or a check that a
    signal stopped; `status_ok` is false then too, but it says nothing about the sign-in.
    """
    auth_file = worker.paths.codex_home / "auth.json"
    result = {"has_auth_file": auth_file.exists(), "status_ok": False, "status_known": False, "message": ""}
    codex = worker.codex_binary_path()
    if not codex:
        result["message"] = "codex binary not found"
        return result
    try:
        proc = subprocess.run(
            [codex, "login", "status"],
            cwd=worker.codex_workdir(),
            env=worker.codex_env(),
            text=True,
            capture_output=True,
            timeout=20,
        )
        result["status_ok"] = proc.returncode == 0
        result["status_known"] = proc.returncode >= 0
        result["message"] = worker.redact((proc.stdout or proc.stderr or "").strip())
    except Exception as exc:
        result["message"] = str(exc)
    return result


def auth_status_payload(worker: WorkerNames) -> dict[str, Any]:
    """Return the sign-in flow's state for the API, with whether its process is running and the Codex login status."""
    with worker.state.auth_lock:
        state = dict(worker.state.auth_state)
        proc = worker.state.auth_process
        if proc is not None and proc.poll() is None:
            state["process_running"] = True
        else:
            state["process_running"] = False
    if state.get("output"):
        parsed = parse_login_output(worker, str(state["output"]))
        if parsed["url"] and not state.get("verification_url"):
            state["verification_url"] = parsed["url"]
        if parsed["code"] and not state.get("user_code"):
            state["user_code"] = parsed["code"]
    state["qr_path"] = (
        f"auth/qr.svg?login={state.get('login_id') or ''}" if state.get("verification_url") else ""
    )
    state["pending"] = bool(state["process_running"]) and state.get("status") in SIGN_IN_PENDING
    # Seconds the shown code still works, counted by the worker so the browser's clock does not matter.
    deadline = state.pop("code_deadline", None)
    state["expires_in"] = (
        max(0, int(deadline - time.monotonic())) if state["pending"] and isinstance(deadline, float) else None
    )
    state["codex_login"] = worker.codex_login_status()
    if state["codex_login"].get("server_check") == "rejected" and not state["process_running"]:
        state["status"] = "expired"
        state["message"] = SIGN_IN_EXPIRED_MESSAGE
    return state


def login_qr_svg(url: str) -> bytes:
    """Return a QR code of the sign-in URL as SVG bytes with a white background, for the page to show inline."""
    from qrcode import QRCode
    from qrcode.image.svg import SvgPathImage

    qr = QRCode(border=2)
    qr.add_data(url)
    qr.make(fit=True)
    image = qr.make_image(image_factory=SvgPathImage)
    root = image.get_image()
    namespace = root.tag.removesuffix("svg")
    root.insert(0, ET.Element(f"{namespace}rect", {"width": "100%", "height": "100%", "fill": "#fff"}))
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def cancel_codex_login(worker: WorkerNames) -> dict[str, Any]:
    """Stop a running sign-in, clear its code and link, and return the sign-in state.

    The sign-in is marked canceled before its process stops. The sign-in thread wakes when the process
    exits, and it must already see the cancel, or it reports a failure that did not happen.
    """
    with worker.state.auth_lock:
        current = worker.state.auth_process
        proc = current if current is not None and current.poll() is None else None
        worker.state.auth_process = None
        worker.state.auth_state.update(
            status="canceled", canceled_login_id=worker.state.auth_state.get("login_id"), completed_at=worker.utc_now(),
            updated_at=worker.utc_now(), **CLEARED_SIGN_IN_CODE,
        )
    if proc is not None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    worker.dismiss_persistent_notification(AUTH_NOTIFY_ID)
    return worker.auth_status_payload()


def parse_login_output(worker: WorkerNames, text: str) -> dict[str, str]:
    """Return the first URL, device code and code lifetime in minutes in `codex login` output, each empty when not found."""
    cleaned = worker.clean_cli_text(text)
    urls = [url.rstrip(".,;") for url in URL_RE.findall(cleaned)]
    codes = DEVICE_CODE_RE.findall(cleaned)
    lifetime = CODE_LIFETIME_RE.search(cleaned)
    return {
        "url": urls[0] if urls else "",
        "code": codes[0] if codes else "",
        "minutes": lifetime.group(1) if lifetime else "",
    }


def code_expiry_updates(minutes: str) -> dict[str, Any]:
    """Return the sign-in state fields for a code that works for this many minutes from now; none when unknown.

    The deadline is kept on the monotonic clock, so a change of the system clock cannot stretch or cut it;
    expires_at is only for people to read.
    """
    if not minutes or int(minutes) <= 0:
        return {}
    seconds = int(minutes) * 60
    return {
        "code_deadline": time.monotonic() + seconds,
        "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(timespec="seconds"),
    }


def sign_in_failure_reason(worker: WorkerNames, returncode: int) -> str:
    """Say why a sign-in stopped without signing in: the code expired, or the error line Codex printed."""
    with worker.state.auth_lock:
        deadline = worker.state.auth_state.get("code_deadline")
        output = str(worker.state.auth_state.get("output") or "")
    if isinstance(deadline, float) and time.monotonic() >= deadline:
        return "The code expired before the sign-in was approved. Get a new code and enter it within its time."
    error_lines = [line.strip() for line in worker.clean_cli_text(output).splitlines()
                   if SIGN_IN_ERROR_LINE_RE.search(line)]
    if error_lines:
        # The code in a failed sign-in no longer works, but it is still not repeated in a notice.
        reason = DEVICE_CODE_RE.sub("[code]", error_lines[-1])[:300]
        return f"Codex stopped the sign-in: {reason}"
    return f"Codex stopped the sign-in (exit code {returncode}) without saying why. Get a new code to try again."


def update_auth_state(worker: WorkerNames, **updates: Any) -> None:
    """Store new values in the sign-in flow's state and note when it was updated."""
    with worker.state.auth_lock:
        worker.state.auth_state.update(updates)
        worker.state.auth_state["updated_at"] = worker.utc_now()


def notify_codex_login_ready(worker: WorkerNames, login_id: str, url: str, code: str) -> str:
    """Show a persistent notification with the sign-in link and the code if known; return the QR URL ("").

    The QR code is shown only on the app's own page (auth/qr.svg, behind the Home Assistant sign-in). The
    notification has no image: an image there would need a file under www/, which Home Assistant serves to
    anyone who can reach it. The empty return keeps the qr_url field that older integrations read.
    """
    code_line = (
        f"\n\nOpenAI will ask for this code:\n\n**`{code}`**"
        if code
        else "\n\nWaiting for Codex CLI to print the one-time code. This notification will update automatically."
    )
    message = (
        "Open the sign-in link to authorize Codex CLI for the Home Assistant worker, or scan the QR code on "
        "the app's page in Home Assistant. Type the code from this notification into the sign-in page.\n\n"
        f"[Open sign-in page]({url})"
        f"{code_line}\n\n"
        "After you approve it, the worker will detect completion automatically."
    )
    title = "Codex CLI sign-in code" if code else "Codex CLI sign-in"
    worker.create_persistent_notification(title, message, AUTH_NOTIFY_ID)
    return ""


def _reader_active(worker: WorkerNames, login_id: str | None) -> bool:
    """Return True while this reader's login_id has not been canceled or replaced. Call with auth_lock held."""
    if login_id is None:
        return True
    state = worker.state.auth_state
    return state.get("login_id") == login_id and state.get("canceled_login_id") != login_id


def auth_reader_thread(worker: WorkerNames, handle, login_id: str | None = None) -> None:
    """Follow `codex login` output: log it, update the sign-in state, and notify the user when the link or code appears.

    With a login_id, the reader stops once another sign-in has canceled or replaced that one, so the output of a
    canceled sign-in never lands in the state of the next or restores cleared codes.
    """
    buffer = ""
    notified = False
    notified_code = ""
    for line in iter(handle.readline, ""):
        if not line:
            break
        with worker.state.auth_lock:
            if not _reader_active(worker, login_id):
                return
        cleaned = worker.clean_cli_text(line)
        buffer += cleaned
        worker.write_task_log("auth", "codex-login", cleaned)
        parsed = parse_login_output(worker, buffer)
        if parsed["url"] and (not notified or (parsed["code"] and not notified_code)):
            with worker.state.auth_lock:
                if not _reader_active(worker, login_id):
                    return
                active_id = login_id if login_id is not None else str(
                    worker.state.auth_state.get("login_id") or uuid.uuid4().hex[:8]
                )
            qr_url = notify_codex_login_ready(worker, active_id, parsed["url"], parsed["code"])
            output_text = worker.redact(buffer)[-4000:]
            canceled_during_notify = False
            stopped = False
            with worker.state.auth_lock:
                if not _reader_active(worker, login_id):
                    state = worker.state.auth_state
                    canceled_during_notify = (
                        login_id is not None
                        and state.get("login_id") == login_id
                        and state.get("canceled_login_id") == login_id
                    )
                    stopped = True
                else:
                    worker.update_auth_state(
                        status="waiting_for_user",
                        login_id=active_id,
                        verification_url=parsed["url"],
                        user_code=parsed["code"],
                        qr_url=qr_url,
                        output=output_text,
                        **(code_expiry_updates(parsed["minutes"]) if parsed["code"] else {}),
                    )
            if canceled_during_notify:
                worker.dismiss_persistent_notification(AUTH_NOTIFY_ID)
            if stopped:
                return
            notified = True
            notified_code = parsed["code"]
        else:
            output_text = worker.redact(buffer)[-4000:]
            with worker.state.auth_lock:
                if not _reader_active(worker, login_id):
                    return
                updates: dict[str, Any] = {"output": output_text}
                # The code and link shown for a sign-in stay as first shown until it
                # ends or is canceled; only a missing one is filled in.
                shown_url = str(worker.state.auth_state.get("verification_url") or "")
                shown_code = str(worker.state.auth_state.get("user_code") or "")
                if parsed["url"] and not shown_url:
                    updates["verification_url"] = parsed["url"]
                if parsed["code"] and not shown_code:
                    updates["user_code"] = parsed["code"]
                    updates.update(code_expiry_updates(parsed["minutes"]))
                worker.update_auth_state(**updates)


def run_codex_device_login(worker: WorkerNames, login_id: str) -> None:
    """Run `codex login --device-auth` until it exits, then record and announce whether the sign-in worked.

    A sign-in that was canceled or replaced before this runs starts no process.
    """
    codex = worker.codex_binary()
    proc = None
    # The lock is held from the look at the cancel mark until the process is stored. A Cancel in that time
    # waits, then finds the process and stops it.
    with worker.state.auth_lock:
        if (worker.state.auth_state.get("login_id") != login_id
                or worker.state.auth_state.get("canceled_login_id") == login_id):
            return
        worker.update_auth_state(status="starting", started_at=worker.utc_now(), **CLEARED_SIGN_IN_CODE)
        try:
            proc = subprocess.Popen(
                [codex, "login", "--device-auth"],
                cwd=worker.codex_workdir(),
                env=worker.codex_env(),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            worker.state.auth_process = proc
        except Exception as exc:
            start_error = str(exc)
            worker.update_auth_state(status="failed", error=start_error, completed_at=worker.utc_now())
    if proc is None:
        worker.notify("Codex sign-in failed", start_error)
        return

    assert proc.stdout is not None
    reader = threading.Thread(target=auth_reader_thread, args=(worker, proc.stdout, login_id), daemon=True)
    reader.start()
    returncode = proc.wait()
    reader.join(timeout=5)
    signed_in = False
    if returncode == 0:
        # Codex reported success. Only a check that finished can say otherwise.
        login = worker.codex_login_status()
        signed_in = bool(login.get("status_ok")) or sign_in_unknown(login)
    # Decide and record the outcome under one lock, so a Cancel or a new sign-in cannot slip in between.
    with worker.state.auth_lock:
        # "Get a new code" cancels this sign-in and starts the next at once; that one's process and
        # state are left alone.
        if worker.state.auth_process is proc:
            worker.state.auth_process = None
        if worker.state.auth_state.get("login_id") != login_id:
            return
        if worker.state.auth_state.get("canceled_login_id") == login_id:
            # The user pressed Cancel or signed out; that is not a failure to report. A line the reader wrote just
            # before the cancel may have put the code back, so it is cleared again.
            if worker.state.auth_state.get("status") in SIGN_IN_PENDING:
                worker.state.auth_state.update(status="canceled", updated_at=worker.utc_now(), **CLEARED_SIGN_IN_CODE)
            return
        if signed_in:
            worker.state.auth_state.update(status="completed", completed_at=worker.utc_now(),
                                       updated_at=worker.utc_now(), returncode=returncode)
        else:
            reason = sign_in_failure_reason(worker, returncode)
            worker.state.auth_state.update(
                status="failed", completed_at=worker.utc_now(), updated_at=worker.utc_now(), returncode=returncode,
                error=reason,
            )

    if signed_in:
        worker.dismiss_persistent_notification(AUTH_NOTIFY_ID)
        worker.forget_default_model()
        worker.notify("Codex sign-in complete", "Codex CLI is now authenticated for the Home Assistant worker.")
        worker.refresh_usage_status_async(force=True)
    else:
        worker.notify("Codex sign-in failed", reason)


def start_codex_login_flow(worker: WorkerNames, force: bool = False) -> dict[str, Any]:
    """Start the device-code sign-in in a background thread and return the sign-in state.

    Nothing is started when Codex is already logged in, unless forced, or when
    a sign-in is already running.
    """
    current = worker.codex_login_status()
    if current.get("status_ok") and not force:
        worker.update_auth_state(status="already_logged_in")
        return worker.auth_status_payload()
    with worker.state.auth_lock:
        running = worker.state.auth_process
        if running is not None and running.poll() is None:
            return worker.auth_status_payload()
        login_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:8]
        worker.state.auth_state.update(
            {
                "status": "queued",
                "login_id": login_id,
                "updated_at": worker.utc_now(),
                "verification_url": "",
                "user_code": "",
                "qr_url": "",
                "output": "",
                "error": "",
                "expires_at": "",
                "code_deadline": None,
            }
        )
    thread = threading.Thread(target=run_codex_device_login, args=(worker, login_id), daemon=True)
    thread.start()
    return worker.auth_status_payload()


def _signed_out_here(worker: WorkerNames) -> bool:
    """Return True when the CLI's local check finished and says "not signed in".

    OpenAI's last answer is not asked: a sign-in that OpenAI refused is still saved here until `codex logout` removes it.
    """
    login = worker.codex_local_login_status()
    return (not login.get("status_ok") and not sign_in_unknown(login)
            and login.get("message", "").strip().casefold() == "not logged in")


def logout_codex(worker: WorkerNames) -> dict[str, Any]:
    """Stop any running sign-in, run `codex logout`, then stop the Remote Control host, and return the outcome.

    Refused while a chat works. The sign-out is done when `codex logout` succeeded, or when a check that finished
    says "not signed in". A sign-out that is not done leaves Remote Control as it was. After one that is done, a host
    that was on is looked at once, so its state says why the phone is cut off. The owner's choice for Remote Control
    stays in every case.
    """
    if worker.active_task_id():
        return {"ok": False, "error": SIGN_OUT_BUSY, "status": worker.auth_status_payload()}
    proc_to_stop: subprocess.Popen | None = None
    with worker.state.auth_lock:
        # Marked before its process stops, as in cancel_codex_login, so its thread reports no failure.
        worker.state.auth_state["canceled_login_id"] = worker.state.auth_state.get("login_id")
        current = worker.state.auth_process
        if current is not None and current.poll() is None:
            proc_to_stop = current
            worker.state.auth_process = None
    if proc_to_stop is not None:
        proc_to_stop.terminate()
        try:
            proc_to_stop.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc_to_stop.kill()
    codex = worker.codex_binary()
    returncode: int | None = None
    message = ""
    try:
        proc = subprocess.run(
            [codex, "logout"],
            cwd=worker.codex_workdir(),
            env=worker.codex_env(),
            text=True,
            capture_output=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        error = SIGN_OUT_UNFINISHED
    except Exception as exc:
        error = worker.redact(str(exc))
    else:
        returncode = proc.returncode
        message = worker.redact((proc.stdout or proc.stderr or "").strip())
        error = message or f"codex logout exited with code {returncode}"
    if returncode == 0 or _signed_out_here(worker):
        # Only now: a sign-out that fails must not cut off the phone. The look after the stop makes the state say
        # "signed out" at once, and the host's watch then looks each hour.
        with remote_host.check_after_sign_out():
            worker.stop_remote_control_for_sign_out()
        worker.dismiss_persistent_notification(AUTH_NOTIFY_ID)
        worker.update_auth_state(
            status="logged_out",
            completed_at=worker.utc_now(),
            returncode=returncode,
            message=message,
            verification_url="",
            user_code="",
            qr_url="",
            output="",
            error="",
        )
        worker.forget_default_model()
        worker.notify("Codex signed out", "Codex CLI credentials were removed from the Home Assistant worker.")
        worker.refresh_usage_status_async(force=True)
        return {"ok": True, "message": message, "status": worker.auth_status_payload()}
    worker.update_auth_state(status="logout_failed", completed_at=worker.utc_now(), returncode=returncode, error=error)
    return {"ok": False, "error": error, "status": worker.auth_status_payload()}


def auto_start_login_if_needed(worker: WorkerNames) -> None:
    """At start, refresh the usage status when signed in; otherwise point to the sign-in steps without starting one.

    A one-time code works for a few minutes and only while the sign-in that printed it runs, so a code made
    at start was often stale before anyone opened the app. The owner starts a sign-in when ready. A check that
    did not finish posts no notice, because the owner may well be signed in.
    """
    try:
        worker.paths.auto_sign_in_mark.unlink(missing_ok=True)
    except OSError as exc:
        # The old mark no longer changes anything; a file that cannot be removed only stays.
        print(f"Could not remove the old automatic sign-in mark: {exc}", flush=True)
    status = worker.codex_login_status()
    if status.get("status_ok"):
        worker.update_auth_state(status="authenticated", message=status.get("message", ""))
        worker.refresh_usage_status_async(force=False)
        return
    if sign_in_unknown(status):
        print("The Codex sign-in check did not finish; whether Codex is signed in is not known yet.", flush=True)
        return
    print("Codex is not authenticated; waiting for the owner to start a sign-in.", flush=True)
    # The sign-in page starts with the ChatGPT setting, not a code, so the notice points to the page and
    # its on-screen steps, and to the two other ways in. It never asks for a code at startup.
    worker.create_persistent_notification(
        "Codex CLI is not signed in",
        "Codex is not signed in. Open the Codex app and choose **Open Web UI**; the page shows each step "
        "on screen. An existing account signs in from **Settings**, and saved chats offer **Sign in again** "
        "above the message box. The app never asks for a code until you start a sign-in.",
        AUTH_NOTIFY_ID,
    )
