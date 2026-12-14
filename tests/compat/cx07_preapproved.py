#!/usr/bin/env python3
"""cx-07 pre-approved action: an action the owner allowed ahead runs without a permission request.

The app has no way yet to allow an action ahead: Home Assistant actions ask the person before each call (cx-06).
Until that feature ships, this step is NOT RUN, so a runner never counts it as a pass. When it ships, the step turns
one allowed group on and checks that an action inside the group runs with no request and an action outside it still
asks.
"""

from __future__ import annotations

import argparse

import lab as compat


def step(lab: compat.Lab, args: argparse.Namespace) -> str:
    """Report NOT RUN: there is no pre-approved action to check yet."""
    raise compat.not_run("the app has no pre-approved actions yet; this step waits for that feature")


if __name__ == "__main__":
    compat.run_step("cx-07 pre-approved action", step)
