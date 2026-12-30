"""The project links of the guide (DOCS.md) and of the app page (README.md) name the tag of the version.

A tag never moves, so the page behind a link stays the page of that version; a branch takes later changes, and
main holds whatever came last. The version changes only in the release pull request, which sets the links beside
the two version lines (CONTRIBUTING.md, "Releases"), so this test is red when a version change forgets the links,
whether it is a release or a merge from main that brings a new version. The cure is the links, never a weaker
test.

After a rollback the links of the good version are the right ones: the rollback record in release/lab-passes/
names the good version in its field rollback_of, and the test takes the version from it. The tree check of the
links is then left out: the links open the older tag, whose own release passed them, and docs/ of this tree is
newer than that tag. Links to other sites, to the issue form, and links inside the page are not project links
and stay as they are.
The file also holds the guide's own consistency tests: the commands of the chat page, the README links into the
guide, the order of the install steps, the note of the integration step, the names of the permission modes, and
the pages that never name the beta store entry.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORKER = ROOT / "codex-cli-worker"
DOCS = WORKER / "DOCS.md"
APP_PAGE = WORKER / "README.md"
ROOT_PAGE = ROOT / "README.md"
INTEGRATION_PAGE = ROOT / "custom_components" / "codex_cli" / "README.md"

# A link of this repository that names a ref: a page or folder on github.com (blob/<ref>/<path>, and the tree, raw,
# edit and blame forms) or a picture on raw.githubusercontent.com (<ref>/<path>). Links to other sites, the issue
# form, and the repository itself (https://github.com/fatherdoctor/ha_codex without a ref) are not project links.
PROJECT_URL = re.compile(
    r"https?://(?:(?:www\.)?github\.com/fatherdoctor/ha_codex/(?:blob|tree|raw|edit|blame)/"
    r"|raw\.githubusercontent\.com/fatherdoctor/ha_codex/)"
    r"(?P<ref>[^/\s)\"#]+)(?:/(?P<path>[^\s)\"#]*))?(?:#(?P<anchor>[^\s)\"#]+))?"
)

# The number of project link rows the two pages hold today: 18 links of the guide, the note's own link, and the
# three pictures of the app page. The guard below keeps the table from passing while empty.
LINK_ROWS_AT_HAND_IN = 22


def config_version(root: Path) -> str:
    """The version of codex-cli-worker/config.yaml, quoted or bare."""
    text = (root / "codex-cli-worker" / "config.yaml").read_text(encoding="utf-8")
    match = re.search(r'^version:\s*"?([^"\n]+)"?\s*$', text, re.MULTILINE)
    if not match:
        raise AssertionError(f"no version line in {root / 'codex-cli-worker' / 'config.yaml'}")
    return match.group(1).strip()


def expected_version(root: Path = ROOT) -> tuple[str, bool]:
    """The version the links must name, and whether the tree is a rollback of an older version.

    A rollback record in release/lab-passes/ names the good version in rollback_of, and the links of the good
    version are then the right ones. Old lab records of another kind change nothing.
    """
    version = config_version(root)
    record = root / "release" / "lab-passes" / f"v{version}.json"
    if record.exists():
        data = json.loads(record.read_text(encoding="utf-8"))
        if data.get("kind") == "rollback":
            good = data.get("rollback_of")
            assert good, f"{record} is a rollback record without rollback_of"
            return str(good), True
    return version, False


def project_links(page: Path) -> list[tuple[int, str, str, str, str | None]]:
    """Each project link of a page, as (line number, url, ref, path, anchor)."""
    found = []
    for number, line in enumerate(page.read_text(encoding="utf-8").splitlines(), start=1):
        for match in PROJECT_URL.finditer(line):
            found.append((number, match.group(0), match.group("ref"),
                          match.group("path") or "", match.group("anchor")))
    return found


def heading_anchors(page: Path) -> set[str]:
    """The GitHub anchors of the headings of a markdown page, fenced code blocks aside."""
    anchors = set()
    fenced = False
    for line in page.read_text(encoding="utf-8").splitlines():
        if line.startswith("```"):
            fenced = not fenced
            continue
        if fenced:
            continue
        match = re.match(r"#{1,6}\s+(.*?)\s*$", line)
        if not match:
            continue
        slug = re.sub(r"[^\w\s-]", "", match.group(1).lower())
        anchors.add(re.sub(r"\s", "-", slug))  # GitHub turns each space into its own dash
    return anchors


def _cases() -> list[dict]:
    cases = []
    for page in (DOCS, APP_PAGE):
        per_line: dict[int, int] = {}
        for number, url, ref, path, anchor in project_links(page):
            # A line can hold more than one project link (the app page has a line with two pictures);
            # every parameter id stays unique.
            per_line[number] = per_line.get(number, 0) + 1
            suffix = f"-{per_line[number]}" if per_line[number] > 1 else ""
            cases.append({"id": f"{page.name}-{number}{suffix}", "kind": "link", "page": page,
                          "number": number, "url": url, "ref": ref, "path": path, "anchor": anchor})
    cases.append({"id": "note-at-the-top-of-the-guide", "kind": "note"})
    return cases


CASES = _cases()
EXPECTED_VERSION, ROLLED_BACK = expected_version()


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_project_links_name_the_version_tag(case):
    if case["kind"] == "note":
        top = " ".join(DOCS.read_text(encoding="utf-8").partition("\n## ")[0].split())
        assert f"This guide belongs to version {EXPECTED_VERSION}." in top, (
            f"the note at the top of the guide must name version {EXPECTED_VERSION}, the version of "
            f"codex-cli-worker/config.yaml (or the good version of a rollback)"
        )
        assert "The app's **Info** tab shows the version you have." in top
        assert "If yours is older, open" in top
        assert (f"the guide of your version](https://github.com/fatherdoctor/ha_codex/"
                f"blob/v{EXPECTED_VERSION}/codex-cli-worker/DOCS.md)") in top
        assert "put your version in place of the number after `/v`" in top
        return

    page, number, ref, path, anchor = (case["page"], case["number"], case["ref"],
                                       case["path"], case["anchor"])
    assert ref == f"v{EXPECTED_VERSION}", (
        f"{page.name} line {number} names the ref {ref!r}; every project link must name the tag "
        f"v{EXPECTED_VERSION} (/blob/v{EXPECTED_VERSION}/ for a page, /v{EXPECTED_VERSION}/ for a picture). "
        f"The release pull request that set the version sets the links too (CONTRIBUTING.md, \"Releases\"); "
        f"a version change that forgets them is fixed by the links, not by this test."
    )
    if ROLLED_BACK:
        # The links open the older tag, whose own release passed them; docs/ of this tree is newer.
        return
    target = ROOT / path
    assert target.exists(), f"{page.name} line {number} links to {path}, which is not in the tree"
    if anchor:
        assert anchor in heading_anchors(target), (
            f"{page.name} line {number} links to #{anchor}, which is no heading of {path}"
        )


def test_the_table_finds_the_project_links():
    """The guard: the table stays a real table when a page changes shape."""
    links = [case for case in CASES if case["kind"] == "link"]
    assert len(links) >= LINK_ROWS_AT_HAND_IN, (
        f"the scan found {len(links)} project links, fewer than the {LINK_ROWS_AT_HAND_IN} of the hand-in; "
        f"the URL shape of the pages may have changed, and an empty table would pass without checking"
    )
    for page in (DOCS, APP_PAGE):
        assert any(case["page"] == page for case in links), f"{page.name} holds no project link"
    ids = [case["id"] for case in CASES]
    assert len(set(ids)) == len(ids), "the parameter ids must be unique, so every case names one node"


def test_a_rollback_record_sets_the_expected_version_and_another_kind_does_not(tmp_path):
    """Made-up records in a temporary folder prove both: the rollback rule, and the old lab records."""
    repo = tmp_path / "repo"
    (repo / "codex-cli-worker").mkdir(parents=True)
    (repo / "codex-cli-worker" / "config.yaml").write_text('name: Test\nversion: "0.9.0"\n', encoding="utf-8")
    lab = repo / "release" / "lab-passes"
    lab.mkdir(parents=True)
    (lab / "v0.9.0.json").write_text(
        json.dumps({"version": "0.9.0", "kind": "rollback", "rollback_of": "0.8.1", "result": "pass"}),
        encoding="utf-8",
    )
    assert expected_version(repo) == ("0.8.1", True)
    # A record of another kind, as the old lab records of release/lab-passes/ are, changes nothing.
    (lab / "v0.9.0.json").write_text(
        json.dumps({"version": "0.9.0", "kind": "lab-pass", "result": "pass"}), encoding="utf-8"
    )
    assert expected_version(repo) == ("0.9.0", False)
    # No record at all changes nothing.
    (lab / "v0.9.0.json").unlink()
    assert expected_version(repo) == ("0.9.0", False)


def test_the_guide_names_the_commands_of_the_page():
    """The guide's slash-command table names exactly the commands the chat page offers."""
    script = (WORKER / "web" / "assets" / "chat-commands.js").read_text(encoding="utf-8")
    block = script.split("const SLASH_COMMANDS = [", 1)[1].split("\n];", 1)[0]
    page_names = set(re.findall(r'name:\s*"(\w+)"', block))
    assert page_names, "no commands parsed from the page's SLASH_COMMANDS; the test would pass empty"
    guide = DOCS.read_text(encoding="utf-8")
    section = guide.split("## Slash commands", 1)[1].split("\n## ", 1)[0]
    guide_names = set()
    for line in section.splitlines():
        if line.startswith("|"):
            guide_names.update(re.findall(r"`/(\w+)[^`]*`", line.split("|")[1]))
    assert guide_names == page_names, (
        f"the guide's table names {sorted(guide_names)}, the page offers {sorted(page_names)}"
    )


def test_the_readme_links_reach_a_heading_of_the_guide():
    """Every link of the two READMEs into the guide reaches a heading of the guide."""
    anchors = heading_anchors(DOCS)
    link = re.compile(r"\]\((?P<target>[^)#\s]+\.md)(?:#(?P<anchor>[^)\s]+))?\)")
    found = 0
    for page in (APP_PAGE, ROOT_PAGE):
        for match in link.finditer(page.read_text(encoding="utf-8")):
            target = page.parent / match.group("target")
            if target.resolve() != DOCS.resolve():
                continue  # a link to another page
            found += 1
            anchor = match.group("anchor")
            assert anchor is None or anchor in anchors, (
                f"{page.name} links to {match.group('target')}#{anchor}, which is no heading of the guide"
            )
    assert found >= 10, f"only {found} links into the guide found; the scan may have broken"


def test_web_ui_before_restart_before_discovered():
    """The guide lets the reader open the web page and chat before it asks for the restart and the Discovered
    entry, so a first chat never waits on Home Assistant. The install steps of the root page and of the
    integration's page keep the same order. The whole root page does not: its first paragraph mentions
    restarting Home Assistant in the permissions note, so the check is per install section there."""
    text = DOCS.read_text(encoding="utf-8")
    web_ui = text.index("Open Web UI")
    restart = re.search(r"\brestart", text, re.IGNORECASE).start()
    discovered = text.index("Discovered")
    assert web_ui < restart < discovered, (
        "the guide must let the reader choose Open Web UI before the first restart, and the restart before "
        "the Discovered entry"
    )
    sections = ((ROOT_PAGE, "## Quick start"), (ROOT_PAGE, "## Installation"),
                (INTEGRATION_PAGE, "## Installation"))
    for page, heading in sections:
        section = page.read_text(encoding="utf-8").split(heading, 1)[1].split("\n## ", 1)[0]
        web_ui = section.index("Open Web UI")
        restart = re.search(r"\brestart", section, re.IGNORECASE).start()
        discovered = section.index("Discovered")
        assert web_ui < restart < discovered, (
            f"{page.name}, {heading}: the install steps must reach Open Web UI before the first restart, and "
            f"the restart before the Discovered entry"
        )


def test_the_rollback_skip_leaves_the_tree_check_out(monkeypatch):
    """After a rollback the tree check is left out: the links open the older tag, whose own release passed
    them, and docs/ of this tree is newer. This is the skip itself, called with the flag both ways: a link to
    a path this tree does not hold passes with the flag set and fails the tree check with it unset. Take the
    skip out of the test body and the first call below fails."""
    case = {"id": "rollback-skip", "kind": "link", "page": APP_PAGE, "number": 1,
            "url": f"https://github.com/fatherdoctor/ha_codex/blob/v{EXPECTED_VERSION}/docs/x.md",
            "ref": f"v{EXPECTED_VERSION}", "path": "docs/only-in-the-older-tag.md", "anchor": None}
    monkeypatch.setitem(globals(), "ROLLED_BACK", True)
    test_project_links_name_the_version_tag(case)  # the skip returns before the tree check
    monkeypatch.setitem(globals(), "ROLLED_BACK", False)
    with pytest.raises(AssertionError):
        test_project_links_name_the_version_tag(case)


def test_the_note_names_the_step_that_adds_the_integration():
    """The step that adds the integration opens with the note that the chat works without it, so a reader
    knows the step is optional before reading it."""
    lines = DOCS.read_text(encoding="utf-8").splitlines()
    step = next(i for i, line in enumerate(lines)
                if line.startswith("### ") and "Add the integration" in line)
    note = next(line for line in lines[step + 1:] if line.strip())
    assert note.startswith("The chat works without the integration.")


def test_no_document_names_the_other_addon():
    """The user-facing pages never name the beta store entry. The beta is a separate app for the maintainer
    only (docs/updates-and-rollback.md: never point users at the beta repository URL), so the guide and the
    two READMEs must not name it."""
    for page in (DOCS, APP_PAGE, ROOT_PAGE):
        text = page.read_text(encoding="utf-8")
        assert "(beta)" not in text, f"{page.name} names the beta store entry"
        assert "beta repository" not in text, f"{page.name} names the beta repository"


def test_each_place_says_the_new_rule_and_not_the_old_one():
    """Every user-facing page names the four permission modes by their names (Ask for approval, Approve for
    me, Read only, Full access) and never by the retired mode names that internal notes still use
    (Auto-review, **Default**)."""
    new_names = ("Ask for approval", "Approve for me", "Read only", "Full access")
    old_names = ("Auto-review", "**Default**")
    for page in (DOCS, APP_PAGE, ROOT_PAGE):
        text = page.read_text(encoding="utf-8")
        for name in new_names:
            assert name in text, f"{page.name} does not name the mode {name}"
        for name in old_names:
            assert name not in text, f"{page.name} still uses the retired mode name {name}"
