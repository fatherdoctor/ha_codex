"""One turn's answer: its text, its status, and what the turn's status calls do to it.

parse_final takes the answer of one exchange: the file Codex wrote it to, or the log tail of a run that exited
before writing it. An answer of a thread from version 0.3.2 or earlier still reads (old_style_answer).
apply_status_calls sets the answer's status from the turn's ask_owner and report_failure calls, and
end_without_question ends a run whose step was refused. server.py imports the three names it uses.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


# The longest plain-text answer the page keeps.
ANSWER_MAX_LENGTH = 20000

# One Markdown code fence around the whole answer, with an optional language name such as json.
OLD_ANSWER_FENCE = re.compile(r"```[A-Za-z]*\n(.*)\n```", re.DOTALL)

# What the page reads when Codex stopped before it wrote the answer: one plain sentence, and nothing technical.
STOPPED_BEFORE_ANSWER = "Codex stopped before it wrote an answer."


def run_log_tail(final_file: Path) -> str:
    """Return the last 2000 characters of the run's codex.log beside the answer file, or "" without one.

    A log that cannot be read, such as a folder of that name, leaves the details empty as an absent one does.
    """
    log_file = final_file.parent / "codex.log"
    try:
        if log_file.exists():
            return log_file.read_text(encoding="utf-8", errors="replace")[-2000:].strip()
    except OSError:
        pass
    return ""


def old_style_answer(text: str) -> dict[str, Any] | None:
    """Return a JSON answer in the form of FINAL_RESPONSE_SCHEMA, or None for any other text.

    Threads from version 0.3.2 or earlier answer with that object. The object must be the whole
    answer, alone or inside one code fence. A plain-text answer that also contains some JSON, such as an example
    of the old answer, is plain text.
    """
    fenced = OLD_ANSWER_FENCE.fullmatch(text.strip())
    candidate = fenced.group(1) if fenced else text
    try:
        parsed = json.loads(candidate)
    except ValueError:
        return None
    if (isinstance(parsed, dict) and parsed.get("status") in {"completed", "needs_input", "failed"}
            and isinstance(parsed.get("summary"), str)):
        return parsed
    return None


def parse_final(final_file: Path, returncode: int) -> dict[str, Any]:
    """Return Codex's final answer from its output file, or a stand-in when the file is missing.

    The answer is plain text, or for an older thread a JSON object (old_style_answer). Without an answer
    file the summary is one plain sentence (STOPPED_BEFORE_ANSWER) and the details keep the log tail,
    whatever the exit code. A written answer keeps its own text as the summary, and its details keep the
    log tail only when the exit code is not zero.
    """
    if not final_file.exists():
        return {
            "status": "failed" if returncode else "completed",
            "summary": STOPPED_BEFORE_ANSWER,
            "details": run_log_tail(final_file),
        }
    raw = final_file.read_text(encoding="utf-8", errors="replace").strip()
    old_style = old_style_answer(raw)
    if old_style is not None:
        return old_style
    return {
        "status": "failed" if returncode else "completed",
        "summary": raw[:ANSWER_MAX_LENGTH] or "Codex finished without an answer.",
        "details": run_log_tail(final_file) if returncode else "",
    }


def apply_status_calls(final: dict[str, Any], calls: list[dict[str, Any]]) -> tuple[dict[str, Any], str]:
    """Set the answer's status from the turn's status calls; return the answer and a failure reason.

    Order of precedence: a failure the worker found (a missing answer, an exit with an error, and the checks
    in run_task after this), then report_failure, then ask_owner, then completed. Of several calls of one
    tool, the last counts.
    """
    if final.get("status") == "failed" or not calls:
        return final, ""
    failures = [call for call in calls if call["tool"] == "report_failure"]
    questions = [call for call in calls if call["tool"] == "ask_owner"]
    answer = str(final.get("summary") or "")
    if failures:
        reason = failures[-1]["reason"]
        return {"status": "failed", "summary": answer or reason, "question": "", "choices": [],
                "details": "" if reason in answer else reason}, reason
    question = questions[-1]
    return {"status": "needs_input", "summary": answer, "question": question["question"],
            "choices": question["choices"], "details": str(final.get("details") or "")}, ""


def end_without_question(final: dict[str, Any]) -> dict[str, Any]:
    """Return the answer as completed, with its question kept as text.

    A scheduled run with a refused step ends: a run that waits for input would hold back the schedule's next run.
    The chat shows the refused step with its own button, so the offered choices are dropped.
    """
    question, details = str(final.get("question") or ""), str(final.get("details") or "")
    if question and question not in f"{final.get('summary') or ''}\n{details}":
        details = "\n\n".join(part for part in (details, question) if part)
    return {**final, "status": "completed", "question": "", "choices": [], "details": details}
