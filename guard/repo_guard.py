#!/usr/bin/env python3
"""repo_guard.py - this repository's push rules, on top of the copied push guard. Exit 0 = clean, 1 = refused,
2 = could not check.

The pre-push hook runs this file. It first runs guard/push_guard.py (copied unchanged; ORIGINS.md) on the same
hook input, then reads the same commits again for the rules below. push_guard.py stays a plain copy, so an update
from its source is a file copy and a blob id in ORIGINS.md, never a merge.

What it refuses, in every commit a push sends (added lines, commit and tag messages, paths) and in the pushed ref
names (the word list, id and address shapes read all three):
  - a word of the private word list guard/terms.txt (git-ignored; one entry per line, `#` comments as in
    names.txt), matched as whole words, case-insensitive. The list is required: a missing, unreadable, non-UTF-8 or
    empty list refuses the push (exit 2), because a fresh clone without it would publish unchecked text. Where a
    contributor sets `PARLOR_NO_TERMS=1` and `guard/terms.txt` is absent, only the listed-word check is skipped
    with one warning line; every other check still runs, and the maintainer runs the full scan at review;
  - a work-item id: two to five capital letters, a hyphen, three or four digits, not inside a longer word
    (in a ref name, where branches are lower case, either case);
  - a private host address: IPv4 in 10/8, 172.16/12, 192.168/16, 100.64/10 or 169.254/16, IPv6 in fc00::/7 or
    fe80::/10. A network written with its prefix (`10.0.0.0/8`, host bits zero) and the bare base of a range
    (`10.0.0.0`, `fd00::`) name no host and pass. Loopback and the documentation ranges are not private;
  - a link back to an agent session;
  - a household name of guard/names.txt in a pushed ref name (the copied guard reads files, messages and paths);
  - a commit whose message does not end with a `Co-Authored-By: <name> <address>` line;
  - a file that adds a license (`LICENSE*`, `LICENCE*`, `COPYING*`, `UNLICENSE*`) anywhere: no license is chosen
    yet, and third-party notices go in NOTICE;
  - a commit that adds the private lists (`names.txt`, `terms.txt`, or a copy with a suffix such as `.bak`);
  - a push to `main`: changes reach main by pull request;
  - a commit that leaves a copied guard file (COPIED) different from its recorded blob.
A line with `guard: allow <reason>` (the copied guard's marker) is let through for the id and address shapes only;
a listed word and a session link are never allowed.

The real reader is git: the hook lines name the commits, and every commit in each range is read by its id.
Hostile-input cases: CORPUS in tests/test_repo_guard.py.
"""
import argparse
import ipaddress
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import push_guard  # noqa: E402  (the copied guard: its git readers are reused, never changed)

TERMS_FILE = "terms.txt"
TRAILER = re.compile(r"^Co-Authored-By: \S.*<[^<>\s]+>\s*$", re.I)
# Standard names with the same shape as a work-item id (SHA-256, ISO-8601, RFC-1918).
ID_EXEMPT = {"AES", "CVE", "CWE", "HMAC", "IEC", "ISO", "RFC", "RSA", "SHA", "UTF"}
ID_LINE = re.compile(r"(?<![A-Za-z0-9])([A-Z]{2,5})-\d{3,4}(?!\d)")
ID_REF = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{2,5})-\d{3,4}(?!\d)")
IPV4 = re.compile(r"(?<![\w.])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?!\w|\.\d)(/\d{1,2}(?!\d))?")
IPV6 = re.compile(r"(?<![\w:.])([0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7})(?![\w:]|\.\d)(?:%[\w.-]+)?(/\d{1,3}(?!\d))?")
PRIVATE_NETS = tuple(ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16", "fc00::/7", "fe80::/10"))
SESSION_LINK = re.compile(r"claude\.ai/code/session", re.I)
LICENSE_PATH = re.compile(r"(^|/)(un)?(licen[cs]e|copying)[^/]*$", re.I)
LIST_PATH = re.compile(r"(^|/)(names|terms)\.txt[^/]*$", re.I)
MAIN_REF = "refs/heads/main"
# The copied guard files and the first 12 characters of their git blob ids (ORIGINS.md). A commit that leaves one
# of them with another blob is refused: the copies are updated from their source, never edited here.
COPIED = {"guard/push_guard.py": "492fb15b298d", "guard/selftest.py": "a7712506271b",
          "guard/names.example.txt": "6f48fc5eee5f"}
# The copied names example lists an invented street whose last word is a common list entry. Its lines skip the word
# list only; every other rule still reads them, and COPIED holds the file to the exact copy.
TERMS_EXEMPT = {"guard/names.example.txt"}


def load_terms_lines(entries):
    """Whole-word, case-insensitive patterns for list entries; the words of an entry may be split by any space."""
    out = []
    for raw in entries:
        entry = re.sub(r"(^|\s)#.*$", "", raw).strip()
        if entry:
            words = r"\s+".join(re.escape(w) for w in entry.split())
            out.append(re.compile(r"(?<!\w)" + words + r"(?!\w)", re.I))
    return out


class ListError(Exception):
    """The word list cannot be used; the push is refused, never let through unchecked."""


def load_terms(path):
    """The word list as patterns. A byte-order mark at the start is dropped. Raises ListError when the file is
    missing, unreadable, not UTF-8 or holds no entry: each of those would turn the check off without a sign."""
    try:
        with open(path, encoding="utf-8-sig") as fh:
            terms = load_terms_lines(fh.read().splitlines())
    except FileNotFoundError:
        raise ListError(f"no word list at {path}; copy it in from its private source") from None
    except UnicodeDecodeError:
        raise ListError(f"the word list at {path} is not UTF-8") from None
    except OSError as e:
        raise ListError(f"cannot read the word list at {path} ({e.strerror or type(e).__name__})") from None
    if not terms:
        raise ListError(f"the word list at {path} has no entry")
    return terms


def variants(line):
    """The line as written, with escapes turned into characters, each piece a line separator starts, and each of
    those without the characters that print as nothing: the same readings the copied guard judges."""
    out = [line]
    if "\\" in line:
        out.append(push_guard.unescape(line))
    for text in list(out):
        out.extend(p for p in push_guard.LINE_SEPARATORS.split(text) if p)
    out.extend(push_guard.visible(text) for text in list(out))
    return list(dict.fromkeys(out))


def _private_host(addr, prefix):
    """True when the address is in a private range and names a host: not a network with its prefix, not the bare
    base of a range (every bit after the first 16 zero)."""
    if not any(addr in net for net in PRIVATE_NETS):
        return False
    if prefix:
        try:
            ipaddress.ip_network(f"{addr}{prefix}", strict=True)
            return False
        except ValueError:
            return True
    return int(addr) & ((1 << (addr.max_prefixlen - 16)) - 1) != 0


def _addresses(text):
    """The private host addresses in a text, as ipaddress objects."""
    for m in IPV4.finditer(text):
        octets = [int(g) for g in m.groups()[:4]]
        if all(o <= 255 for o in octets):
            addr = ipaddress.IPv4Address(".".join(map(str, octets)))
            if _private_host(addr, m.group(5)):
                yield addr
    for m in IPV6.finditer(text):
        try:
            addr = ipaddress.IPv6Address(m.group(1))
        except ValueError:
            continue
        if _private_host(addr, m.group(2)):
            yield addr


def _ids(rx, text):
    return [m for m in rx.finditer(text) if m.group(1).upper() not in ID_EXEMPT]


def copy_findings(repo, rng):
    """(path, None, kind) for each copied guard file that a commit in the range leaves different from its copy."""
    findings = []
    commits = push_guard.git(repo, "rev-list", *push_guard.range_args(rng), "--", *COPIED).split()
    for commit in commits:
        for path, blob in COPIED.items():
            r = subprocess.run([*push_guard.GIT, "-C", repo, "rev-parse", "-q", "--verify", f"{commit}:{path}"],
                               capture_output=True, text=True)
            if r.returncode == 0 and not r.stdout.strip().startswith(blob):
                findings.append((path, None, "copied guard file changed (update it from its source; ORIGINS.md)"))
    return findings


def trailer_findings(repo, rng):
    """(label, None, kind) for each commit in the range whose message does not end with the co-author line."""
    findings = []
    for commit in push_guard.git(repo, "rev-list", *push_guard.range_args(rng)).split():
        _, _, body = push_guard.git(repo, "cat-file", "commit", commit).partition("\n\n")
        lines = [ln for ln in body.splitlines() if ln.strip()]
        if not lines or not TRAILER.match(lines[-1]):
            findings.append((f"commit {commit[:12]} message", None, "no Co-Authored-By line at the end"))
    return findings


def line_findings(line, terms):
    """The kinds a line of a file or a message carries."""
    kinds = []
    texts = variants(line)
    allowed = push_guard.ALLOW_RX.search(line) and not push_guard.LINE_SEPARATORS.search(line)
    if any(rx.search(t) for rx in terms or () for t in texts):
        kinds.append("listed word")
    if any(SESSION_LINK.search(t) for t in texts):
        kinds.append("agent session link")
    if not allowed:
        if any(_ids(ID_LINE, t) for t in texts):
            kinds.append("work-item id")
        if any(next(_addresses(t), None) for t in texts):
            kinds.append("private host address")
    return kinds


def path_findings(path, terms):
    """The kinds a path a commit adds or changes carries."""
    kinds = []
    if LICENSE_PATH.search(path):
        kinds.append("license file")
    if LIST_PATH.search(path):
        kinds.append("private list file")
    texts = variants(path)
    if any(_ids(ID_LINE, t) for t in texts):
        kinds.append("work-item id in the path")
    if any(next(_addresses(t), None) for t in texts):
        kinds.append("private host address in the path")
    if any(rx.search(t) for rx in terms or () for t in texts):
        kinds.append("listed word in the path")
    return kinds


def ref_findings(ref, terms, names=()):
    """The kinds a pushed (remote) ref name carries. names: the copied guard's household-name patterns, which it
    never sees for a ref name."""
    kinds = []
    texts = variants(ref)
    if ref == MAIN_REF:
        kinds.append("push to main")
    if any(_ids(ID_REF, t) for t in texts):
        kinds.append("work-item id in a ref name")
    if any(next(_addresses(t), None) for t in texts):
        kinds.append("private host address in a ref name")
    if any(rx.search(t) for rx in terms or () for t in texts):
        kinds.append("listed word in a ref name")
    if any(rx.search(t) for rx in names or () for t in texts):
        kinds.append("household name in a ref name")
    return kinds


def scan(items, terms):
    """(where, lineno, kind) for the guard's items: (path, lineno, line), a line of None or BINARY = a path."""
    findings = []
    for path, n, line in items:
        if line is None or line is push_guard.BINARY:
            findings += [(path, None, k) for k in path_findings(path, terms)]
        else:
            findings += [(path, n, k) for k in line_findings(line, None if path in TERMS_EXEMPT else terms)]
    return findings


def check(repo, remote, hook_lines, rng, terms, names=()):
    """Every finding for a push (hook_lines given) or a by-hand check of a range (rng, default @{u}..HEAD)."""
    findings = []
    if hook_lines is not None:
        for line in hook_lines:
            fields = line.split()
            if len(fields) == 4:
                findings += [(fields[2], None, k) for k in ref_findings(fields[2], terms, names)]
        ranges, _refused, tags = push_guard.pushed_ranges(repo, remote, hook_lines)
    else:
        ranges, tags = [push_guard.resolve_range(repo, rng, remote)], []
    for r in ranges:
        findings += scan(push_guard.changes(repo, r), terms)
        findings += copy_findings(repo, r)
        findings += trailer_findings(repo, r if r is not None else "HEAD")
    for tag in tags:
        findings += scan(push_guard.message_lines(repo, tag, "tag"), terms)
    return list(dict.fromkeys(findings))


def run_push_guard(a, stdin_text):
    """The copied guard on the same input and the same names list; its own output goes straight to the terminal."""
    # The copied guard checks files, paths and messages against names; without the list chosen here it would read
    # its own default and could pass a file that holds a name from a list kept outside the clone.
    cmd = [sys.executable, os.path.join(HERE, "push_guard.py"), "--repo", a.repo, "--names", a.names]
    if a.remote:
        cmd += ["--remote", a.remote]
    cmd += ["--pushed-refs"] if a.pushed_refs else (["--range", a.rng] if a.rng else [])
    return subprocess.run(cmd, input=stdin_text, text=True).returncode


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default=".")
    ap.add_argument("--range", dest="rng", default=None, help="git range; default @{u}..HEAD")
    ap.add_argument("--remote", default=None, help="the remote being pushed to (the pre-push hook's $1)")
    ap.add_argument("--pushed-refs", action="store_true", help="read the refs being pushed from standard input")
    default_terms = os.path.join(HERE, TERMS_FILE)
    ap.add_argument("--terms", default=default_terms, help="word list; default terms.txt here")
    ap.add_argument("--names", default=os.path.join(HERE, push_guard.NAMES_FILE),
                    help="household names; default names.txt here (the copied guard's own default)")
    a = ap.parse_args(argv)
    stdin_text = sys.stdin.read() if a.pushed_refs else ""
    try:
        terms = load_terms(a.terms)
    except ListError as e:
        if (os.environ.get("PARLOR_NO_TERMS") == "1" and a.terms == default_terms
                and not os.path.lexists(a.terms)):
            print("repo_guard: PARLOR_NO_TERMS=1; no word list at guard/terms.txt, listed-words check is skipped "
                  "(maintainer runs the full scan at review)", file=sys.stderr)
            terms = ()
        else:
            print(f"repo_guard: {e}; push refused, not checked", file=sys.stderr)
            return 2
    base_rc = run_push_guard(a, stdin_text)
    # The copied guard reads the same names list for files, messages and paths, and says itself when there is none.
    names = push_guard.load_names(a.names) or ()
    try:
        lines = stdin_text.splitlines() if a.pushed_refs else None
        findings = check(a.repo, a.remote, lines, a.rng, terms, names)
    except subprocess.CalledProcessError as e:
        print(f"repo_guard: git failed: {e.stderr.decode('utf-8', 'replace').strip()}", file=sys.stderr)
        return 2
    except ValueError as e:
        print(f"repo_guard: {e}", file=sys.stderr)
        return 2
    for where, n, kind in findings:
        # The place and the kind only, never the matched text: a listed word must not land in a log, so a path or
        # a ref name that holds one is not printed either.
        if kind.startswith(("listed word in", "household name in")):
            where = "(name withheld)"
        print(f"ABORT {kind}: {where}" + (f":{n}" if n else ""))
    if findings:
        print(f"repo_guard: {len(findings)} finding(s); push refused.")
        return 1
    if base_rc:
        return 2 if base_rc == 2 else 1
    print("repo_guard: clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
