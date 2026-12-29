#!/usr/bin/env python3
"""cx-07 pre-approved action: an action that a user allowed in advance runs without a prompt.

The app has no such feature now, so this step always ends as NOT RUN (77). It attempts no action and does not
contact the lab: a lab that is down must not turn missing coverage into a FAIL. The step keeps its number, so a
runner's results stay comparable when the feature ships and this file gets its real check.
"""

from __future__ import annotations

import argparse
import sys

import lab as compat

WHY = "the app has no pre-approved actions yet; nothing was attempted"


def main() -> None:
    """Take the runner's arguments, say why the step cannot run, and exit with the NOT RUN code."""
    parser = argparse.ArgumentParser(description="Compatibility step: cx-07 pre-approved action")
    parser.add_argument("--core", default="base", help="the Core version the runner moved the lab to (not used)")
    parser.parse_args()
    print(f"NOT RUN: {WHY}", flush=True)  # noqa: T201 - the runner reads the result from stdout
    sys.exit(compat.NOT_RUN)


if __name__ == "__main__":
    main()
