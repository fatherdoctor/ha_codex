"""Enforce the per-file line ceiling across the repository.

Every counted source file has at most 999 counted lines unless listed in line-ceilings.txt at the
repository root, and a listed file has at most its listed ceiling. A line counts unless it is blank,
only a comment, or part of a docstring.
"""
from __future__ import annotations

import ast
import io
import os
import re
import tempfile
import textwrap
import tokenize
import unittest
from pathlib import Path

MAX_UNLISTED_LINES = 999
SOURCE_SUFFIXES = frozenset({".py", ".js", ".cjs", ".mjs", ".sh", ".css", ".html"})
SKIP_DIRS = frozenset({"__pycache__", "node_modules", "vendor"})

_JS_TOKEN_RE = re.compile(
    r'"(?:\\[\s\S]|[^"\\\n])*"'
    r"|'(?:\\[\s\S]|[^'\\\n])*'"
    r"|`(?:\\[\s\S]|[^`\\])*`"
    r"|(?:(?<=^)|(?<=[(\[,=:!&|?{};\n])|(?<==>)|\b(?:return|case|throw|typeof|void|delete|in|of))"
    r"[ \t]*/(?![/*])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\[\n])+/[a-zA-Z]*"
    r"|//[^\n]*"
    r"|/\*[\s\S]*?(?:\*/|\Z)",
    re.MULTILINE,
)
_CSS_TOKEN_RE = re.compile(
    r'"(?:\\[\s\S]|[^"\\\n])*"'
    r"|'(?:\\[\s\S]|[^'\\\n])*'"
    r"|/\*[\s\S]*?(?:\*/|\Z)"
)
_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?(?:-->|\Z)")
_PYTHON_SKIP_TOKENS = frozenset({
    tokenize.NL,
    tokenize.NEWLINE,
    tokenize.INDENT,
    tokenize.DEDENT,
    tokenize.COMMENT,
    tokenize.ENCODING,
    tokenize.ENDMARKER,
})


def find_repo_root(start: Path | None = None) -> Path:
    """Walk up from this test to the repository root holding codex-cli-worker/ and scripts/."""
    origin = (start or Path(__file__)).resolve()
    for candidate in (origin, *origin.parents):
        if (candidate / "codex-cli-worker").is_dir() and (candidate / "scripts").is_dir():
            return candidate
    raise RuntimeError(f"Could not locate repository root above {origin}")


def _python_docstring_lines(tree: ast.AST) -> set[int]:
    """Return 1-based line numbers belonging to module, class, or function docstrings."""
    lines: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not node.body:
            continue
        first = node.body[0]
        if (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
        ):
            end = first.end_lineno or first.lineno
            lines.update(range(first.lineno, end + 1))
    return lines


def _python_code_lines(text: str) -> set[int]:
    """Return 1-based line numbers containing at least one non-comment, non-whitespace token."""
    code_lines: set[int] = set()
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type in _PYTHON_SKIP_TOKENS:
            continue
        code_lines.update(range(tok.start[0], tok.end[0] + 1))
    return code_lines


def _has_multiline_non_docstring_string(tree: ast.AST, docstring_lines: set[int]) -> bool:
    """Return True when tree contains a multi-line string literal outside docstrings."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            end = node.end_lineno or node.lineno
            if end > node.lineno and node.lineno not in docstring_lines:
                return True
        elif isinstance(node, ast.JoinedStr):
            end = node.end_lineno or node.lineno
            if end > node.lineno:
                return True
    return False


def _count_python(text: str) -> int:
    """Count Python lines using ast docstrings, falling back to plain # comment skipping if unparseable."""
    lines = text.splitlines()
    try:
        tree = ast.parse(text)
        docstring_lines = _python_docstring_lines(tree)
        code_lines = _python_code_lines(text) if _has_multiline_non_docstring_string(tree, docstring_lines) else None
    except (SyntaxError, ValueError, tokenize.TokenError):
        return sum(1 for line in lines if (stripped := line.strip()) and not stripped.startswith("#"))
    count = 0
    for lineno, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped or lineno in docstring_lines:
            continue
        if code_lines is not None:
            if lineno not in code_lines:
                continue
        elif stripped.startswith("#"):
            continue
        count += 1
    return count


def _count_c_style(text: str, pattern: re.Pattern[str]) -> int:
    """Strip comments matched by pattern while preserving strings and line structure, then count non-blank lines."""
    cleaned = pattern.sub(
        lambda m: "\n" * m.group(0).count("\n") if m.group(0).startswith(("//", "/*")) else m.group(0),
        text,
    )
    return sum(1 for line in cleaned.splitlines() if line.strip())


def _count_html(text: str) -> int:
    """Strip <!-- ... --> comments while preserving line structure, then count non-blank lines."""
    cleaned = _HTML_COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), text)
    return sum(1 for line in cleaned.splitlines() if line.strip())


def _count_shell(text: str) -> int:
    """Count non-blank, non-#-comment lines."""
    return sum(1 for line in text.splitlines() if (stripped := line.strip()) and not stripped.startswith("#"))


def count_source_lines(path: Path) -> int:
    """Read path once and return its counted lines according to its file type."""
    text = path.read_text(encoding="utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    suffix = path.suffix.lower()
    if suffix == ".py":
        return _count_python(text)
    if suffix in {".js", ".cjs", ".mjs"}:
        return _count_c_style(text, _JS_TOKEN_RE)
    if suffix == ".css":
        return _count_c_style(text, _CSS_TOKEN_RE)
    if suffix == ".html":
        return _count_html(text)
    return _count_shell(text)


def iter_source_files(root: Path):
    """Yield (relative posix path, absolute path) for regular counted source files under root."""
    for folder, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(
            d for d in dirs
            if not d.startswith(".") and d not in SKIP_DIRS and not (Path(folder) / d).is_symlink()
        )
        for name in sorted(files):
            path = Path(folder) / name
            if path.is_symlink() or not path.is_file():
                continue
            suffix = path.suffix.lower()
            if suffix in SOURCE_SUFFIXES:
                yield path.relative_to(root).as_posix(), path
            elif not suffix:
                try:
                    with path.open("rb") as handle:
                        if handle.read(2) == b"#!":
                            yield path.relative_to(root).as_posix(), path
                except OSError:
                    continue


def read_ceilings(path: Path) -> dict[str, int]:
    """Read line-ceilings.txt into {relative_path: ceiling}."""
    ceilings: dict[str, int] = {}
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.rstrip("\r\n")
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split(" ")
        if len(parts) != 2 or not parts[0] or not parts[1].isdigit():
            raise ValueError(f"{path}:{lineno}: expected '<path> <count>', got {raw!r}")
        ceilings[parts[0]] = int(parts[1])
    return ceilings


def check_repo_sizes(root: Path, ceilings_path: Path | None = None) -> list[str]:
    """Check every counted source file under root against MAX_UNLISTED_LINES or line-ceilings.txt."""
    ceilings = read_ceilings(ceilings_path or (root / "line-ceilings.txt"))
    failures: list[str] = []
    for rel, path in iter_source_files(root):
        count = count_source_lines(path)
        limit = ceilings.get(rel, MAX_UNLISTED_LINES)
        if count > limit:
            failures.append(
                f"{rel}: {count} counted lines exceeds limit {limit}; "
                "move a part into its own file; do not raise the number"
            )
    return failures


class CountingTests(unittest.TestCase):
    """The counting rule matches every language rule and skips excluded endings and folders."""

    def test_counting_rules_by_file_type(self) -> None:
        cases = (
            ("python blank line", "sample.py", "\n   \n\t\nx = 1\n", 1),
            ("python comment", "sample.py", "# header\nx = 1\n    # indented\n", 1),
            ("python code and comment", "sample.py", "x = 1  # inline\n", 1),
            (
                "python module class function docstrings",
                "sample.py",
                textwrap.dedent('''\
                    """Module docstring."""
                    class Box:
                        """Class docstring."""
                        def run(self):
                            """Function docstring."""
                            return 1
                '''),
                3,
            ),
            (
                "python three-line docstring",
                "sample.py",
                textwrap.dedent('''\
                    def run():
                        """Line one.
                        Line two.
                        Line three."""
                        return 1
                '''),
                2,
            ),
            (
                "python non-docstring string",
                "sample.py",
                textwrap.dedent('''\
                    x = 1
                    "not a docstring"
                    def run():
                        a = 2
                        "also counts"
                        return a
                '''),
                6,
            ),
            (
                "python unparseable without docstring rule",
                "broken.py",
                textwrap.dedent('''\
                    # comment still skipped
                    """looks like docstring"""

                    def broken(:
                        pass
                '''),
                3,
            ),
            ("shell file", "run.sh", "#!/bin/sh\n# comment\n\necho hi\n", 1),
            ("js file with two slashes", "app.js", "// line\n/* block\nstill block */\nconst x = 1; // tail\n", 1),
            ("cjs file with two slashes", "app.cjs", "// line\nconst a = 'https://example.invalid';\n", 1),
            ("mjs file with two slashes", "app.mjs", "// line\nexport const x = 1;\n", 1),
            ("css file with #id selector", "app.css", "/* comment */\n#main {\n  color: red;\n}\n", 3),
            ("html file", "page.html", "<!-- comment\nline 2 -->\n<div>hi</div>\n", 1),
            ("extensionless shebang", "helper", "#!/usr/bin/env sh\n# comment\n\necho ok\n", 1),
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for label, name, content, expected in cases:
                with self.subTest(case=label):
                    target = root / name
                    target.write_text(content, encoding="utf-8")
                    self.assertEqual(count_source_lines(target), expected)

    def test_excluded_endings_directories_and_symlinks_are_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "notes.md").write_text("# heading\n", encoding="utf-8")
            (root / "list.txt").write_text("line\n", encoding="utf-8")
            (root / "data.json").write_text("{}\n", encoding="utf-8")
            (root / "plain").write_text("not a shebang\n", encoding="utf-8")
            for hidden in (".git", ".hidden", "__pycache__", "node_modules", "vendor"):
                folder = root / hidden
                folder.mkdir()
                (folder / "skip.py").write_text("x = 1\n", encoding="utf-8")
            real = root / "kept.py"
            real.write_text("x = 1\n", encoding="utf-8")
            (root / "alias.py").symlink_to(real)

            found = [rel for rel, _ in iter_source_files(root)]
            self.assertEqual(found, ["kept.py"])


class RuleTests(unittest.TestCase):
    """The ceiling list rule in a temporary directory."""

    def test_ceiling_rule_table(self) -> None:
        cases = (
            ("999 unlisted passes", {"a.py": 999}, "# head\n", True, ()),
            ("1000 unlisted fails", {"a.py": 1000}, "# head\n", False, ("a.py", "1000", "999")),
            ("over unlisted fails", {"a.py": 1005}, "# head\n", False, ("a.py", "1005", "999")),
            ("at ceiling passes", {"a.py": 1200}, "# head\na.py 1200\n", True, ()),
            ("one over ceiling fails", {"a.py": 1201}, "# head\na.py 1200\n", False, ("a.py", "1201", "1200")),
            ("listed name with no file passes", {"small.py": 10}, "# head\ngone.py 1200\n", True, ()),
        )
        for label, files, ceilings_text, should_pass, expected_parts in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                for rel, line_total in files.items():
                    target = root / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text("".join(f"x_{i} = {i}\n" for i in range(line_total)), encoding="utf-8")
                ceilings_file = root / "line-ceilings.txt"
                ceilings_file.write_text(ceilings_text, encoding="utf-8")
                failures = check_repo_sizes(root, ceilings_file)
                if should_pass:
                    self.assertEqual(failures, [])
                else:
                    self.assertEqual(len(failures), 1)
                    message = failures[0]
                    for part in expected_parts:
                        self.assertIn(part, message)
                    self.assertIn("move a part into its own file", message)
                    self.assertIn("do not raise the number", message)


class RepoFileSizeTests(unittest.TestCase):
    """Every counted source file in the repository stays within its limit."""

    def test_all_repository_files_stay_within_ceilings(self) -> None:
        root = find_repo_root()
        failures = check_repo_sizes(root)
        self.assertEqual(failures, [], "\n".join(failures))


if __name__ == "__main__":
    unittest.main()
