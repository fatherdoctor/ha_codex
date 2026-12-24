#!/usr/bin/env python3
"""First day: on a fresh Home Assistant OS, a person gets from the repository link to the ChatGPT sign-in step.

Unlike the cx steps this driver takes no lab: it boots its own virtual machine from --disk, which only this computer can
reach, and throws it away at the end. It reads no COMPAT_HA_URL. It stops at the first ChatGPT link and opens no account.

A pass means that the presses in `walk` were enough: no Core restart, integration setup, console or search. Exit codes
are those of lab.py; a blocked run (no image, another version, no KVM) is NOT RUN. The report, first-day.json in
COMPAT_RUN_DIR, holds stage names, counts and versions only. `sidebar_automatic` is a result of its own: an app cannot
ask for a sidebar entry (the Supervisor keeps `ingress_panel` as the owner's option, off at first), so a manual
switch is counted as an extra stage and never as automatic.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterator
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from typing import Any
from urllib.parse import quote, urlsplit

import lab as compat
import requests

APP_NAME = "Codex for Home Assistant"
IMAGE = "fatherdoctor/codex-cli-worker"
MANIFESTS = "application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json"
FIRMWARE = Path("/usr/share/OVMF")
# Seconds. The first boot downloads Home Assistant; the install downloads the app image.
BOOT_TIMEOUT, INSTALL_TIMEOUT, START_TIMEOUT, UI_TIMEOUT = 1800, 900, 180, 60


class Trace:
    """The stages of one run: the presses in each, and the last one that was completed."""

    def __init__(self) -> None:
        self.report: dict[str, Any] = {"actions": {}, "last_completed": None, "sidebar_automatic": None, "versions": {}}
        self.current = "prepare"

    @contextmanager
    def stage(self, name: str) -> Iterator[None]:
        """Count the actions of one stage, and mark it completed when nothing stopped it."""
        self.current = name
        self.report["actions"][name] = 0
        yield
        self.report["last_completed"] = name

    def act(self, action: Callable[..., Any], *args: Any, timeout: float = UI_TIMEOUT) -> None:
        """Do one thing that a person does (open a link, press a button) and count it."""
        action(*args, timeout=timeout * 1000)
        self.report["actions"][self.current] += 1


def blocked(why: str) -> compat.StepResult:
    """The run says nothing about the first day, so it is no pass and no failure of the app."""
    return compat.not_run(f"blocked: {why}")


def require_image(version: str) -> None:
    """Stop unless the registry has the image of exactly this version."""
    scope = {"scope": f"repository:{IMAGE}:pull"}
    grant = requests.get("https://ghcr.io/token", params=scope, timeout=compat.REQUEST_TIMEOUT).json()
    headers = {"Accept": MANIFESTS, "Authorization": f"Bearer {grant['token']}"}
    url = f"https://ghcr.io/v2/{IMAGE}/manifests/{version}"
    answer = requests.get(url, headers=headers, timeout=compat.REQUEST_TIMEOUT)
    if answer.status_code == 404:
        raise blocked(f"no image is published for {version}")
    answer.raise_for_status()


@contextmanager
def machine(disk: Path, port: int) -> Iterator[subprocess.Popen]:
    """Run a virtual machine on a throwaway overlay of the disk; only 127.0.0.1 reaches its Home Assistant."""
    with tempfile.TemporaryDirectory(prefix="first-day-") as folder:
        overlay, firmware = Path(folder) / "overlay.qcow2", Path(folder) / "vars.fd"
        shutil.copyfile(FIRMWARE / "OVMF_VARS_4M.fd", firmware)
        backing = ["-F", "qcow2", "-b", str(disk.resolve())]
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", *backing, str(overlay)], check=True)
        process = subprocess.Popen([
            "qemu-system-x86_64", "-machine", "q35,accel=kvm", "-cpu", "host", "-m", "4096", "-smp", "2",
            "-display", "none", "-serial", "none", "-monitor", "none",
            "-drive", f"if=pflash,format=raw,readonly=on,file={FIRMWARE / 'OVMF_CODE_4M.fd'}",
            "-drive", f"if=pflash,format=raw,file={firmware}",
            "-device", "virtio-scsi-pci", "-drive", f"if=none,id=os,format=qcow2,file={overlay}",
            "-device", "scsi-hd,drive=os",
            "-netdev", f"user,id=net,hostfwd=tcp:127.0.0.1:{port}-:8123", "-device", "virtio-net-pci,netdev=net",
        ])
        try:
            yield process
        finally:
            process.terminate()
            try:
                process.wait(30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def wait_ready(process: subprocess.Popen, what: str, check: Callable[[], Any]) -> None:
    """Wait for a part of Home Assistant that answers with errors, or not at all, while it starts."""

    def ready() -> Any:
        if process.poll() is not None:
            raise compat.failed("the virtual machine stopped")
        try:
            return check()
        except (*compat.CONNECTION_ERRORS, ValueError, KeyError):
            return False

    if not compat.wait_for(ready, BOOT_TIMEOUT):
        raise compat.failed(f"{what} was not ready within {BOOT_TIMEOUT} seconds")


def create_owner(url: str) -> dict[str, Any]:
    """Finish onboarding with a throwaway owner; return the browser session that the frontend would save."""

    def post(path: str, session: dict[str, Any] | None = None, **body: Any) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {session['access_token']}"} if session else {}
        answer = requests.post(f"{url}{path}", timeout=compat.REQUEST_TIMEOUT, headers=headers, **body)
        answer.raise_for_status()
        return answer.json()

    client = f"{url}/"
    owner = {"name": "Pebble", "username": "pebble", "password": secrets.token_urlsafe(24), "language": "en"}
    code = post("/api/onboarding/users", json={**owner, "client_id": client})["auth_code"]
    session = post("/auth/token", data={"grant_type": "authorization_code", "code": code, "client_id": client})
    post("/api/onboarding/core_config", session, json={})
    post("/api/onboarding/analytics", session, json={})
    post("/api/onboarding/integration", session, json={"client_id": client, "redirect_uri": client})
    expires = int((time.time() + session["expires_in"]) * 1000)
    return {**session, "hassUrl": url, "clientId": client, "expires": expires}


def check_offer(lab: compat.Lab, slug: str, version: str) -> None:
    """The app that was picked comes from the intended repository, and the store offers the intended version."""
    app = lab.supervisor("get", f"/store/addons/{slug}")
    sources = {repo["slug"]: repo["source"] for repo in lab.supervisor("get", "/store")["repositories"]}
    if sources.get(app["repository"], "").rstrip("/") != lab.addon_repo:
        raise compat.failed("the app that was picked is from another repository")
    if app["version_latest"] != version:
        raise blocked(f"the store offers {app['version_latest']}, not {version}")


def require_sign_in(page: Any) -> None:
    """The app's page, inside Home Assistant, shows the link to the ChatGPT settings. It is not opened."""
    link = page.frame_locator(f'iframe[title="{APP_NAME}"]').locator('#signin-page[data-step="1"] a.signin-go')
    link.wait_for(timeout=START_TIMEOUT * 1000)
    if link.get_attribute("href") != "https://chatgpt.com/#settings/Security":
        raise compat.failed("the first sign-in link does not open ChatGPT security settings")


def walk(page: Any, lab: compat.Lab, trace: Trace, version: str) -> None:
    """Go from the repository link to the sign-in step, then come back to it from the sidebar."""

    def button(name: str) -> Any:
        return page.get_by_role("button", name=name, exact=True)

    with trace.stage("repository"):
        link = "/_my_redirect/supervisor_add_addon_repository?repository_url="
        trace.act(page.goto, lab.url + link + quote(lab.addon_repo, safe=""))
        trace.act(page.locator("dialog-box").get_by_role("button", name="Add", exact=True).click)
    with trace.stage("app"):
        card = page.locator("supervisor-apps-card-content").filter(has_text=APP_NAME).first
        trace.act(card.click, timeout=START_TIMEOUT)
        page.wait_for_url("**/config/app/*/info*", timeout=UI_TIMEOUT * 1000)
        app_page = page.url
        slug = urlsplit(app_page).path.split("/")[3]
        check_offer(lab, slug, version)
    with trace.stage("install"):
        trace.act(button("Install").click)
        button("Start").or_(button("Open Web UI")).first.wait_for(timeout=INSTALL_TIMEOUT * 1000)
        installed = lab.addon_info(slug)["version"]
        trace.report["versions"]["app"] = installed
        if installed != version:
            raise blocked(f"version {installed} was installed, not {version}")
    with trace.stage("start"):
        if button("Start").is_visible():
            trace.act(button("Start").click)
        button("Open Web UI").wait_for(timeout=START_TIMEOUT * 1000)
    with trace.stage("sign-in"):
        trace.act(button("Open Web UI").click)
        require_sign_in(page)

    entry = page.locator(f'[id="sidebar-panel-{slug}"]')
    trace.current = "sidebar"
    page.goto(lab.url)
    page.locator('[id^="sidebar-panel-"]').first.wait_for(timeout=UI_TIMEOUT * 1000)
    trace.report["sidebar_automatic"] = entry.is_visible()
    if not trace.report["sidebar_automatic"]:
        with trace.stage("show in sidebar"):
            page.goto(app_page)
            trace.act(page.locator("ha-list-item-switch").filter(has_text="Show in sidebar").click)
            entry.wait_for(timeout=UI_TIMEOUT * 1000)
    with trace.stage("reopen"):
        page.goto(lab.url)
        page.reload()
        trace.act(entry.click)
        require_sign_in(page)


def run(args: argparse.Namespace, trace: Trace) -> str:
    """Boot, onboard and walk; return the PASS line."""
    from playwright.sync_api import sync_playwright  # noqa: PLC0415 - only a real run needs it

    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        raise blocked("this runner has no KVM acceleration, and without it the deadlines say nothing")
    require_image(args.version)
    # A beta has its own repository address (docs/updates-and-rollback.md), so a stable image never stands in for it.
    repository = compat.DEFAULT_ADDON_REPO + ("#beta" if "-beta." in args.version else "")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    with machine(args.disk, port) as process:
        with trace.stage("boot"):
            steps = f"{url}/api/onboarding"
            wait_ready(process, "onboarding", lambda: isinstance(requests.get(steps, timeout=10).json(), list))
            session = create_owner(url)
            lab = compat.Lab(url, session["access_token"], repository, [])
            # The first access ends after 30 minutes, which a slow run can need.
            lab.token = lab.ws("auth/long_lived_access_token", client_name="first day", lifespan=1)
            # The Supervisor updates itself first, and installs nothing until it has.
            wait_ready(process, "the Supervisor",
                       lambda: not lab.supervisor("get", "/supervisor/info")["update_available"])
            info = lab.supervisor("get", "/info")
            trace.report["versions"] = {name: info[name] for name in ("hassos", "homeassistant", "supervisor")}
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 900}, locale="en-US")
                saved = json.dumps(json.dumps(session))
                page.add_init_script(f"localStorage.hassTokens || localStorage.setItem('hassTokens', {saved})")
                walk(page, lab, trace, args.version)
            finally:
                browser.close()
    automatic = "yes" if trace.report["sidebar_automatic"] else "NO, it took an extra press"
    return f"app {args.version} reached the sign-in step; in the sidebar by itself: {automatic}"


def main() -> None:
    """Run once, write the report and exit with the code of lab.py; the last line printed says why."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--disk", type=Path, required=True, help="an unpacked, checksum-verified HAOS qcow2 disk")
    parser.add_argument("--version", required=True, help="the app version whose published image is meant")
    args = parser.parse_args()
    # A canceled job ends the virtual machine too.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    trace = Trace()
    try:
        why, code = run(args, trace), compat.PASS
    except compat.StepResult as result:
        why, code = result.why, result.code
    # A crash is a FAIL with its type; the message can hold an address, so it stays out.
    except Exception as exc:  # noqa: BLE001
        why, code = f"stopped with {type(exc).__name__}", compat.FAIL
    result_name = {compat.PASS: "PASS", compat.NOT_RUN: "NOT RUN"}.get(code, "FAIL")
    report = {"result": result_name, "stopped_at": trace.current if code else None, **trace.report}
    (compat.run_dir() / "first-day.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report))  # noqa: T201
    print(f"{result_name}: {why}" + (f" (stage: {trace.current})" if code else ""), flush=True)  # noqa: T201
    sys.exit(code)


if __name__ == "__main__":
    main()
