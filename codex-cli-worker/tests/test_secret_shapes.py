"""The app recognizes more kinds of keys when it hides them."""

import hashlib
import time
from pathlib import Path

from test_server import server


def test_shared_file_digest():
    path = Path(__file__).resolve().parents[1] / "secret_shapes.py"
    assert hashlib.sha256(path.read_bytes()).digest() == bytes.fromhex(
        "5787ef63 29a8a549 d5a55801 e2290ddc 0da6fab3 58b7e53a f3820b06 492c194c"
    )


def test_provider_values_in_logs_and_chat_steps():
    edges = ("log ", r"log\n", r"log\u000a", "log [31m")
    adjoining = edges + ("log",)
    for prefix, size, contexts in (
        ("ghp_", 30, edges), ("gho_", 30, edges), ("ghu_", 30, edges), ("ghs_", 30, edges), ("ghr_", 30, edges),
        ("github_pat_", 20, edges), ("glpat-", 20, edges), ("xoxb-", 10, edges), ("sk-ant-", 20, edges),
        ("sk-proj-", 20, edges), ("sk-", 32, edges), ("AIza", 32, edges),
        ("AKIA", 16, edges), ("ASIA", 16, edges),
        ("sk_live_", 24, edges), ("rk_live_", 24, edges), ("npm_", 30, edges),
        ("pypi-", 32, edges), ("hf_", 30, edges),
        ("eyJ", 40, edges), ("ghs_" + "1" * 8 + "_eyJ", 40, edges),
        ("ghp_" + "A" * 36 + "_", 12, edges), ("ghp_", 36, adjoining), ("ghs_", 36, adjoining),
        ("github_pat_", 21, adjoining),
        ("github_pat_" + "A" * 22 + "_", 59, adjoining),
    ):
        value = prefix + "X" * size
        if prefix.endswith("eyJ"):
            value += ".eyJ" + "Y" * 16 + "." + "Z" * 16
        for before in contexts:
            line = before + value + " done"
            step = server.activity_step_from_item({"type": "agent_message", "text": line})
            for result in (server.redact(line), step["text"]):
                assert result.startswith(before) and result.endswith(" done")
                assert prefix not in result and not set("AXYZ").intersection(result)


def test_readable_text():
    for line in (
        "The light is on.", "sensor.kitchen_temperature", "switch.outside_lights",
        "sha256 " + hashlib.sha256(b"file").hexdigest(),
        "commit " + hashlib.sha1(b"commit").hexdigest(),
        "service: !secret local_name", "sensor.glpat-" + "a" * 19,
        "sensor.task-" + "a" * 40,
        "sensor.aglpat-" + "a" * 30,
        "sensor.ghp_" + "a" * 29,
    ):
        assert server.redact(line) == line
        assert server.share_redact(line) == line


def test_long_line_with_repeated_incomplete_headers():
    line = "-eyJ" * 100_000
    start = time.monotonic()
    assert server.redact(line) == line
    assert time.monotonic() - start < 3
