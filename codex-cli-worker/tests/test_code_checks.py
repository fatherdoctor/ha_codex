"""scripts/code_checks.py: the file-size limit, the ban on module globals by name, and the server.py patch count.

The real reader of the globals check is Python's own parser (`ast`): the check must agree with what Python runs,
not with how the text looks. The size check counts the lines of code: no blank line, no comment, no docstring.

Corpus families (CASES below; add a case there when a review finds a new shape):
- quotes: string keys written in the code are allowed; keys built from strings are not.
- comments: the pattern inside a comment or a string is not code and is allowed.
- nesting: the lookup inside parentheses, a subscript, a lambda, a nested function or a class.
- wrappers: vars(), locals(), builtins.globals(), .get(), .setdefault(), sys.modules[__name__] with getattr
  or __dict__, and a variable that holds globals().
- line ends and size: CRLF, no final newline, an empty file, exactly the limit, one line over.
- lines that do not count: blank lines, comments of each language, docstrings; code beside a comment counts.
- invisible characters: a byte-order mark at the start of a Python file still parses.
- syntax: a Python file that does not parse fails closed.
- case and form: an upper-case suffix (`.PY`) is still a source file.
- n/a: separators, heredocs, git shapes, time of check and template readers (the input is a file tree that the
  check reads once; no shell, git or template engine reads it).
"""

from __future__ import annotations

import importlib.util
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("code_checks", ROOT / "scripts" / "code_checks.py")
code_checks = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(code_checks)

# (id, family, Python source, expected: "allow" or "refuse")
CASES = [
    ("Q1", "quotes", 'x = globals()["CONFIG_ROOT"]\n', "allow"),
    ("Q2", "quotes", "x = globals()['CONFIG_' + suffix]\n", "refuse"),
    ("Q3", "quotes", 'x = globals()[f"{name}"]\n', "refuse"),
    ("Q4", "quotes", 'x = globals().get("CONFIG_ROOT")\n', "allow"),
    ("C1", "comments", "# return globals()[name]\nx = 1\n", "allow"),
    ("C2", "comments", 'doc = "return globals()[name]"\n', "allow"),
    ("C3", "comments", '"""\nglobals()[name]\n"""\n', "allow"),
    ("N1", "nesting", "x = (globals())[name]\n", "refuse"),
    ("N2", "nesting", "x = globals()[names[0]]\n", "refuse"),
    ("N3", "nesting", "f = lambda n: globals()[n]\n", "refuse"),
    ("N4", "nesting", "class A:\n    def __getattr__(self, n):\n        return globals()[n]\n", "refuse"),
    ("N5", "nesting", "def f():\n    def g(n):\n        return globals()[n]\n    return g\n", "refuse"),
    ("W1", "wrappers", "x = vars()[name]\n", "refuse"),
    ("W2", "wrappers", "x = locals()[name]\n", "refuse"),
    ("W3", "wrappers", "import builtins\nx = builtins.globals()[name]\n", "refuse"),
    ("W4", "wrappers", "x = globals().get(name)\n", "refuse"),
    ("W5", "wrappers", "globals().setdefault(name, 1)\n", "refuse"),
    ("W6", "wrappers", "import sys\nx = getattr(sys.modules[__name__], name)\n", "refuse"),
    ("W7", "wrappers", "import sys\nx = sys.modules[__name__].__dict__[name]\n", "refuse"),
    ("W8", "wrappers", "g = globals()\nx = g[name]\n", "refuse"),
    ("W9", "wrappers", "def f(n):\n    g = globals()\n    return g.get(n)\n", "refuse"),
    ("W10", "wrappers", "globals()[name] = value\n", "refuse"),
    ("W11", "wrappers", "import sys\nsetattr(sys.modules[__name__], name, 1)\n", "refuse"),
    ("W12", "wrappers", "x = vars(obj)[name]\n", "allow"),
    ("W13", "wrappers", "from unittest.mock import patch\nwith patch.dict(globals(), {'A': 1}):\n    pass\n",
     "allow"),
    ("W14", "wrappers", "import sys\nx = getattr(sys.modules[__name__], 'CONFIG_ROOT')\n", "allow"),
    ("W15", "wrappers", "x = getattr(obj, name)\n", "allow"),
    ("W16", "wrappers", "x = settings[name]\n", "allow"),
    ("W17", "wrappers", "globals().update(values)\n", "refuse"),
]


class GlobalsCorpusTests(unittest.TestCase):
    def test_corpus(self):
        wrong = []
        for case_id, _family, source, expected in CASES:
            got = "refuse" if code_checks.globals_by_name(source) else "allow"
            if got != expected:
                wrong.append(f"{case_id}: expected {expected}, got {got}")
        self.assertEqual(wrong, [], "corpus cases with the wrong answer")

    def test_corpus_has_two_cases_a_family_and_hostile_looking_allows(self):
        families = {}
        for _id, family, _source, expected in CASES:
            families.setdefault(family, set()).add(expected)
        for family in ("quotes", "comments", "nesting", "wrappers"):
            self.assertGreaterEqual(sum(1 for c in CASES if c[1] == family), 2, family)
        self.assertIn("allow", families["wrappers"])

    def test_reports_the_enclosing_function(self):
        source = "class A:\n    def __getattr__(self, n):\n        return globals()[n]\n"
        self.assertEqual(code_checks.globals_by_name(source), [(3, "A.__getattr__")])

    def test_syntax_error_raises(self):
        with self.assertRaises(SyntaxError):
            code_checks.globals_by_name("def broken(:\n")


class TreeTests(unittest.TestCase):
    """A small invented file tree for each test."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, relative: str, text: str | bytes):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, bytes):
            path.write_bytes(text)
        else:
            path.write_text(text, encoding="utf-8")
        return path

    def test_exactly_the_limit_passes_and_one_more_fails(self):
        self.write("a.py", "x = 1\n" * code_checks.SIZE_LIMIT)
        self.assertEqual(code_checks.check_sizes(self.root, exempt={}), [])
        self.write("b.js", "x;\n" * (code_checks.SIZE_LIMIT + 1))
        failures = code_checks.check_sizes(self.root, exempt={})
        self.assertEqual(len(failures), 1)
        self.assertIn("b.js has 1001 lines", failures[0])

    def test_last_line_without_newline_counts(self):
        self.write("a.css", "a{}\n" * code_checks.SIZE_LIMIT + "b{}")
        self.assertEqual(len(code_checks.check_sizes(self.root, exempt={})), 1)

    def test_crlf_lines_count_once(self):
        self.write("a.sh", b"echo\r\n" * code_checks.SIZE_LIMIT)
        self.assertEqual(code_checks.check_sizes(self.root, exempt={}), [])

    def test_only_lines_of_code_count(self):
        for name, text, count in (
            ("doc.py", '"""One.\n\nTwo.\n"""\n\n# three\ndef a():\n    """Four."""\n    return 1  # five\n', 2),
            ("text.py", 'A = """\n# no comment\n\nB\n"""\n', 4),
            ("broken.py", "# one\ndef broken(:\n", 2),
            ("a.js", "// one\n\n/* two\n   three */\nx; // four\n/* five */ y;\n/* six */ /* seven */\n/* eight */ // nine\n", 2),
            ("b.js", "/**\n * one\n */\nconst a = 1;\nconst b = '/*';\nconst c = 2;\n", 3),
            ("c.js", 's.replace(/\\/*$/, "");\nx = /[/*]/;\ny;\n// why\n', 3),
            ("a.css", "/* one */\na {\n}\n/*\n\n*/ b {}\n", 3),
            ("a.sh", "#!/bin/sh\n# one\necho '#'\n", 1),
            ("a.html", "<!-- one\n two -->\n<p>\n<!-- three --></p>\n", 2),
        ):
            with self.subTest(name):
                self.assertEqual(code_checks.line_count(self.write(name, text)), count)

    def test_a_long_explanation_never_fails_a_file(self):
        self.write("a.js", "x;\n" * code_checks.SIZE_LIMIT + "// why\n\n" * 500)
        self.assertEqual(code_checks.check_sizes(self.root, exempt={}), [])

    def test_javascript_hashbang_does_not_count_at_the_limit(self):
        self.write("a.mjs", "#!/usr/bin/env node\n" + "x;\n" * code_checks.SIZE_LIMIT)
        self.assertEqual(code_checks.check_sizes(self.root, exempt={}), [])

    def test_docstring_does_not_hide_code_at_the_limit(self):
        for source in ('def f(): "doc"\n', '"""doc\nend"""; x = 1\n'):
            with self.subTest(source):
                self.write("a.py", source + "x = 1\n" * code_checks.SIZE_LIMIT)
                self.assertEqual(len(code_checks.check_sizes(self.root, exempt={})), 1)

    def test_a_comment_mark_behind_code_hides_nothing(self):
        for first in ("const r = /a[/*]/;", r's.replace(/\/*$/, "");', "const g = 'src/*';", "x; /* why"):
            with self.subTest(first):
                self.write("a.js", first + "\n" + "x;\n" * code_checks.SIZE_LIMIT)
                self.assertEqual(len(code_checks.check_sizes(self.root, exempt={})), 1)

    def test_empty_file_passes(self):
        self.write("empty.py", "")
        self.assertEqual(code_checks.check_sizes(self.root, exempt={}), [])
        self.assertEqual(code_checks.check_globals(self.root, exempt={}), [])

    def test_upper_case_suffix_is_source(self):
        self.write("BIG.PY", "x = 1\n" * (code_checks.SIZE_LIMIT + 1))
        self.assertEqual(len(code_checks.check_sizes(self.root, exempt={})), 1)

    def test_vendor_and_non_source_files_are_skipped(self):
        self.write("web/assets/vendor/lib.js", "x;\n" * 5000)
        self.write("DOCS.md", "line\n" * 5000)
        self.assertEqual(code_checks.check_sizes(self.root, exempt={}), [])

    def test_exempt_file_passes_and_stale_exemption_fails(self):
        self.write("big.py", "x = 1\n" * 1500)
        self.write("small.py", "x = 1\n")
        failures = code_checks.check_sizes(self.root, exempt={"big.py": "r", "small.py": "r", "gone.py": "r"})
        self.assertEqual(len(failures), 2)
        self.assertTrue(any("small.py is listed" in f for f in failures))
        self.assertTrue(any("gone.py is listed" in f for f in failures))

    def test_globals_exemption_is_by_file_and_function(self):
        source = "class W:\n    def __getattr__(self, n):\n        return globals()[n]\n"
        self.write("server.py", source)
        self.write("other.py", source)
        failures = code_checks.check_globals(self.root, exempt={("server.py", "W.__getattr__"): "r"})
        self.assertEqual(len(failures), 1)
        self.assertIn("other.py:3", failures[0])

    def test_unparsable_python_fails_closed(self):
        self.write("broken.py", "def broken(:\n")
        failures = code_checks.check_globals(self.root, exempt={})
        self.assertEqual(len(failures), 1)
        self.assertIn("could not be parsed", failures[0])

    def test_byte_order_mark_still_parses(self):
        self.write("bom.py", "\ufeffx = globals()[name]\n".encode("utf-8"))
        self.assertEqual(len(code_checks.check_globals(self.root, exempt={})), 1)

    def test_server_patch_count_is_a_warning_only(self):
        self.write("codex-cli-worker/tests/test_a.py",
                   'patch("server.DATA_ROOT", x)\npatch.object(server, "run", y)\n'
                   'monkeypatch.setattr(server, "X", 1)\npatch("other.X")\n')
        self.write("elsewhere/test_b.py", 'patch("server.DATA_ROOT", x)\n')
        self.assertEqual(code_checks.count_server_patches(self.root), {"codex-cli-worker/tests/test_a.py": 3})
        out = io.StringIO()
        with redirect_stdout(out):
            result = code_checks.main(["--root", str(self.root)])
        self.assertIn("warning: tests patch names inside server.py 3 times", out.getvalue())
        # The real exemption lists name files this invented tree lacks, so the run fails on them, not on the count.
        self.assertNotIn("test_a.py", "".join(l for l in out.getvalue().splitlines() if l.startswith("FAIL")))
        self.assertEqual(result, 1)


if __name__ == "__main__":
    unittest.main()
