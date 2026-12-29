"""The chat page's own scripts in load order, for the tests that read the page as text.

The page script is cut into several files (CX-RF-JS); a test that looks for a line, or for its absence,
reads all of them joined, so a line that moves between them does not change what the test proves.
"""
from pathlib import Path

ASSETS = Path(__file__).resolve().parents[1] / "web" / "assets"
CHAT_SCRIPTS = ("chat-core.js", "chat-connection.js", "chat-thread.js", "chat-activity.js", "chat-helpers.js",
                "chat-settings.js", "chat-settings_parts.js", "chat-connections.js", "chat-connections_parts.js",
                "chat-compose.js", "chat-commands.js", "chat-select.js", "chat-unread.js", "chat-shell.js")

# The helper lines of the page scripts: the lifecycle hooks and mounts of the Helpers group, which the browser suite
# (tests/browser_helpers.cjs) calls in a real page. They are listed here, like the line checks of test_cx_ui.py and
# test_no_checks.py, so that any test reading chat_source() turns red when one is taken out or changed; the joined
# text holds them byte for byte, a line that moves between the files does not.
HELPER_LINES = (
    # chat-activity.js, drawHeld: the groups take the latest snapshot when a held selection ends.
    "  redrawHelpers(); // The holds waited for this: the groups take the latest snapshot now.",
    # chat-activity.js: the Stop of one helper is a press that shows its result at once, also with text selected.
    '  if (event.target.closest?.(".permission-action, #cancel, .helper-stop")) textHold.over = true;',
    # chat-activity.js, resetActivity: a chat that opens starts its helper rows from its own task read.
    "  forgetHelpers(id); // The helper rows of the chat that opens start from its own task read.",
    # chat-activity.js, ensureActivity: a helper that still runs or stops keeps the reads going, beside the parent's.
    "  // A helper that still runs or stops keeps the reads going, beside the parent's own flag.\n"
    '  if (!activity.loaded || activity.running || taskActive() || helperActive() || connectionLost("steps")) polls.activity.run();',
    # chat-activity.js, pollActivity: the full snapshot merges inside the steps read, even with zero new steps.
    "    if (generation === state.generation && state.activity === activity) {\n"
    "      // The helpers ride along with the steps read: the full snapshot, even when the read brings no new step.\n"
    "      if (data.helpers) applyHelperSnapshot(activity.id, data.helpers);\n"
    "      restart = mergeActivity(activity, data);\n"
    "    }",
    # chat-activity.js, activityDelay: the reads go on while a helper runs or stops, whatever the parent's flag says.
    "  // The reads go on while a helper runs or stops, whatever the parent's flag says; they end when the parent and\n"
    "  // every child have settled.\n"
    "  return polled.activity.running || taskActive() || helperActive() ? 1000 : null;",
    # chat-activity.js, fetchSelected: the task read seeds the helper group.
    "  if (data.task?.helpers) applyHelperSnapshot(id, data.task.helpers); // Seed the helper group from the task read.",
    # chat-thread.js, tickElapsed: the children's clocks tick beside the parent's, each from its own start.
    "  tickHelpers(); // The children's clocks tick beside the parent's, each from its own start.",
    # chat-thread.js, the latest answered exchange: the mount stands above its activity line. The line before it
    # pins this mount, because the same append also stands in the running exchange below.
    "        state.latestChecks = evidence;\n"
    "        exchange.append(helperMount(turn.turn_id), activityBlock(), activityText());",
    # chat-thread.js, the working exchange: the mount stands above the waiting line, before any answer text.
    '      if (latest) exchange.append(helperMount(turn.turn_id), activityBlock(), activityText());',
    # chat-thread.js, an earlier answered exchange: the mount stands above its \"Worked for\" line and answer text.
    '        exchange.append(helperMount(turn.turn_id)); // Above the "Worked for" line, and above the answer text too.',
)


def chat_source() -> str:
    """Return the text of every chat script, joined in load order."""
    source = "\n".join((ASSETS / name).read_text(encoding="utf-8") for name in CHAT_SCRIPTS)
    missing = [line for line in HELPER_LINES if line not in source]
    if missing:
        raise AssertionError("the chat scripts lost a helper line: " + "; ".join(m.splitlines()[0] for m in missing))
    return source
