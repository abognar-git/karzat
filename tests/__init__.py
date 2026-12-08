"""Shared helpers for the test suite.

`node_bin()` is here because the nightly runs under launchd, whose PATH is `/usr/bin:/bin:/usr/sbin:/sbin`
and nothing else. `shutil.which("node")` therefore answers None every night on a machine that has node
installed, and thirty-six tests skipped themselves — including the one that parses the shipped JavaScript
bundle, whose node-less fallback then reported a false failure on a correct bundle. A gate that is weaker
when nobody is watching is not a gate, so the lookup goes where a person would look rather than trusting
the environment it was launched in.
"""

from __future__ import annotations

import functools
import re
import shutil
from pathlib import Path

# How the freshness sentence opens, on every day of every month. The first of a month takes "-jéig"; a
# pattern that knew only "-ig" passed for five months and then stopped six nights of publishing in
# December 2026. It lives here so the page test and the property test (which tries every date, not just
# today's) hold the one pattern between them.
FRESHNESS_HEAD = re.compile(r"^Szavazások \d{4}\. \w+ (1-jéig|\d+-ig)\.")


def advisory(obj):
    """Mark a test as one that warns and does not stop the nightly publish.

    For checks of wording that follows the calendar or the House's schedule, where a failure means a
    sentence reads oddly, not that a number is wrong. Four times in two weeks a test of this kind kept
    correct data off the site for days. The nightly runs these after the gate, and a failure sends the
    same alert with the test's name, but the data still goes out. Anything that checks a count, a rule
    or a person stays a gate: never mark one of those.
    """
    try:
        import pytest
    except ImportError:                 # the stdlib runner has no markers: there every test is a gate
        return obj
    return pytest.mark.advisory(obj)


@functools.lru_cache(maxsize=1)
def node_bin() -> str | None:
    """The node executable, or None when the machine genuinely has none."""
    found = shutil.which("node")
    if found:
        return found
    fixed = [Path("/opt/homebrew/bin/node"), Path("/usr/local/bin/node"), Path("/usr/bin/node")]
    # nvm keeps one directory per version; take the highest that actually runs
    nvm = Path.home() / ".nvm" / "versions" / "node"
    if nvm.is_dir():
        fixed += sorted((d / "bin" / "node" for d in nvm.iterdir() if d.is_dir()), reverse=True)
    for p in fixed:
        if p.is_file() and p.stat().st_mode & 0o111:
            return str(p)
    return None


def require_node(case) -> str:
    """The node executable, or skip this test.

    Two separate bugs came out of doing this by hand. First `shutil.which("node")` answered None under
    launchd and thirty-six tests skipped themselves nightly; then the lookup was fixed but four call sites
    still spawned the literal string "node", so they stopped skipping and started dying with
    FileNotFoundError instead — a worse failure, introduced by half a fix. One function now both finds it
    and decides what to do when it is absent, so a call site cannot get one half without the other."""
    found = node_bin()
    if not found:
        case.skipTest("node is not installed")
    return found
