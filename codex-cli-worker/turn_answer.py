"""One turn's answer: its text, its status, and what the turn's status calls do to it.

parse_final takes the answer of one exchange: the file Codex wrote it to, or the log tail of a run that exited
before writing it. A JSON answer is read as one only on a thread from version 0.3.2 or earlier (answers_in_old_style);
on every other thread the answer is text, whatever it looks like.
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

# What the page says when a run left no answer file.
MISSING_ANSWER = "Codex stopped before it answered."

# The blank lines before the first line with text, without that line's own indentation.
LEADING_BLANK_LINES = re.compile(r"\A(?:[^\S\n]*\n)+")

# One Markdown code fence around the whole answer, with an optional language name such as json.
OLD_ANSWER_FENCE = re.compile(r"```[A-Za-z]*\n(.*)\n```", re.DOTALL)


def answers_in_old_style(task: dict[str, Any]) -> bool:
    """Return whether the chat's thread may still answer with the JSON object of version 0.3.2 or earlier.

    Read the record before the exchange starts. page_instructions is set when the page starts a thread with the
    plain-text rules. told_rules also records that a resumed thread received rules. A chat with no thread yet
    starts a new one.
    """
    return bool(task.get("session_id")) and not (task.get("page_instructions") or task.get("told_rules"))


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


def parse_final(final_file: Path, returncode: int, *, old_style: bool = False) -> dict[str, Any]:
    """Return Codex's final answer from its output file, or a stand-in when the file is missing.

    The answer is plain text. With old_style (answers_in_old_style) it can also be a JSON object that carries its own
    status (old_style_answer). The exit code only sets the status: the page shows the summary and the details, and the
    task keeps the code in a field of its own.
    """
    if not final_file.exists():
        log_tail = ""
        log_file = final_file.parent / "codex.log"
        if log_file.exists():
            log_tail = log_file.read_text(encoding="utf-8", errors="replace")[-2000:].strip()
        return {
            "status": "failed" if returncode else "completed",
            "summary": MISSING_ANSWER,
            "details": log_tail,
        }
    # Blank lines around the answer go. The indentation of its first line stays: in Markdown it can mark code.
    raw = LEADING_BLANK_LINES.sub("", final_file.read_text(encoding="utf-8", errors="replace").rstrip())
    decoded = old_style_answer(raw) if old_style else None
    if decoded is not None:
        return decoded
    return {
        "status": "failed" if returncode else "completed",
        "summary": raw[:ANSWER_MAX_LENGTH] or "Codex finished without an answer.",
        "details": "",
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
