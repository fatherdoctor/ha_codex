"""Pins the fatherdoctor fork keeps (CG-6): base image by digest, packaged Codex CLI by version and checksum,
no self-update, the vendored math files by version and checksum, and one version for the app and the integration."""

import hashlib
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKER = ROOT / "codex-cli-worker"
DOCKERFILE = (WORKER / "Dockerfile").read_text(encoding="utf-8")

CODEX_VERSION = "0.180.0"

VENDOR = WORKER / "web" / "assets" / "vendor"
# KaTeX 0.19.1 from npm (dist/katex.min.js, MIT) and Noto Sans Math from @fontsource/noto-sans-math 5.3.0
# (files/noto-sans-math-latin-400-normal.woff2, OFL 1.1; the whole font, MATH table included). Check a KaTeX
# version against its security advisories before moving it; moving a pin is its own pull request.
KATEX_VERSION = "0.19.1"
VENDORED_SHA256 = {
    "katex.min.js": "fa140498b8cfc8302cbe5e7cb1bdbc1f952bc38b3fa258ede09e73edbf9a74bc",
    "katex.LICENSE.txt": "766ccc1f306c885aa45542a9846bbd0a505b27a0374f146778171c2254ce18e3",
    "noto-sans-math.woff2": "c39a9444f95747345dcbde1032ec0ea2af1db63dccf53a31b38a957bdcf4a01f",
    "noto-sans-math.LICENSE.txt": "14526a1947ee905c1d4e9d8f4bbd1356d2c19362e62e1387ae35a8c797efe5e0",
}


def arg(name: str) -> str:
    match = re.search(rf"^ARG {name}=(\S+)$", DOCKERFILE, re.MULTILINE)
    if not match:
        raise AssertionError(f"Dockerfile has no ARG {name}=...")
    return match.group(1)


def yaml_field(text: str, key: str) -> str:
    match = re.search(rf"^{key}:\s*\"?([^\"\n]+)\"?\s*$", text, re.MULTILINE)
    if not match:
        raise AssertionError(f"no {key}: field")
    return match.group(1).strip()


class ForkPinTests(unittest.TestCase):
    def test_base_image_is_pinned_by_digest(self) -> None:
        self.assertRegex(arg("BUILD_FROM"), r"^ghcr\.io/home-assistant/base(:[\w.-]+)?@sha256:[0-9a-f]{64}$")

    def test_codex_cli_is_the_pinned_packaged_build(self) -> None:
        self.assertEqual(arg("CODEX_VERSION"), CODEX_VERSION)
        for name in ("CODEX_SHA256_AMD64", "CODEX_SHA256_AARCH64"):
            self.assertRegex(arg(name), r"^[0-9a-f]{64}$", name)
        self.assertNotEqual(arg("CODEX_SHA256_AMD64"), arg("CODEX_SHA256_AARCH64"))
        self.assertIn("codex-package-${triple}.tar.gz", DOCKERFILE)
        self.assertIn("sha256sum -c -", DOCKERFILE)
        self.assertNotIn("@openai/codex", DOCKERFILE, "the npm build cannot run remote control")

    def test_live_proofs_expect_the_pinned_cli(self) -> None:
        # The proofs skip a CLI of any other version; a pin move must move their constant too (SANDBOX_TESTING.md).
        source = (WORKER / "tests" / "test_live_proofs.py").read_text(encoding="utf-8")
        self.assertIn(f'PINNED_VERSION = "{CODEX_VERSION}"', source)

    def test_verification_workflow_installs_the_pinned_cli(self) -> None:
        # The staged file: the maintainer copies it into .github/workflows/. An install without a version fails too.
        workflow = (ROOT / "ci" / "verification.yaml").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"@openai/codex(\S*)", workflow), [f"@{arg('CODEX_VERSION')}"])

    def test_cli_cannot_replace_itself(self) -> None:
        self.assertIn('chmod -R a-w "/opt/codex/${CODEX_VERSION}"', DOCKERFILE)
        self.assertIn('ln -s "${CODEX_VERSION}" /opt/codex/current', DOCKERFILE, "current must be a relative link")
        start_files = (WORKER / "start_files.py").read_text(encoding="utf-8")
        self.assertIn('"check_for_update_on_startup = false",', start_files)

    def test_packaged_sandbox_goes_through_the_wrapper(self) -> None:
        # A copy, not a link: Codex refuses to start its Remote Control host from a package with a link that leaves it.
        self.assertIn('cp --remove-destination /opt/codex-sandbox/bwrap "/opt/codex/${CODEX_VERSION}/codex-resources/bwrap"',
                      DOCKERFILE)

    def test_terminal_programs_come_from_alpine_only(self) -> None:
        # Named without a version: Alpine deletes an old package when a new one comes, so a fixed version would
        # break the build one day.
        code = re.sub(r"^\s*#.*\n", "", DOCKERFILE, flags=re.MULTILINE)
        instructions = code.replace("\\\n", " ").splitlines()
        lists = [line for line in instructions if line.startswith("RUN apk add --no-cache ")]
        self.assertEqual(len(lists), 1, "the image has one list of Alpine packages")
        packages = lists[0].split()[4:]
        fetch = re.compile(r"^(ADD|FROM)\b|--from=|://|\b(apk|curl|git|npm|pip3?|wget)\b")
        for name in ("tmux", "ttyd", "py3-pillow"):
            with self.subTest(name):
                self.assertIn(name, packages)
                elsewhere = [line for line in instructions
                             if line != lists[0] and name in line.lower() and fetch.search(line)]
                self.assertEqual(elsewhere, [], f"{name} is fetched from another place")

    def test_vendored_math_files_are_the_pinned_ones(self) -> None:
        for name, digest in VENDORED_SHA256.items():
            self.assertEqual(hashlib.sha256((VENDOR / name).read_bytes()).hexdigest(), digest, name)
        self.assertIn(f'version:"{KATEX_VERSION}"', (VENDOR / "katex.min.js").read_text(encoding="utf-8"))

    def test_math_typesetting_builds_elements_not_markup(self) -> None:
        # The page never turns message text into markup; KaTeX's render must build DOM nodes only.
        katex = (VENDOR / "katex.min.js").read_text(encoding="utf-8")
        for call in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
            self.assertNotIn(call, katex)

    def test_app_and_integration_carry_one_version_and_point_at_the_fork(self) -> None:
        config = (WORKER / "config.yaml").read_text(encoding="utf-8")
        manifest = json.loads((ROOT / "custom_components/codex_cli/manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(yaml_field(config, "version"), manifest["version"])
        self.assertEqual(yaml_field(config, "url"), "https://github.com/fatherdoctor/ha_codex")
        self.assertEqual(yaml_field(config, "image"), "ghcr.io/fatherdoctor/codex-cli-worker")
        self.assertEqual(manifest["codeowners"], ["@fatherdoctor"])
        repository = (ROOT / "repository.yaml").read_text(encoding="utf-8")
        self.assertEqual(yaml_field(repository, "maintainer"), "The Backshop")


if __name__ == "__main__":
    unittest.main()
