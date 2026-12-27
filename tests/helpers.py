"""What the end-to-end tests share."""

import json
import os
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TINY = os.path.join(REPO, "tests", "fixtures", "tiny.csv")
TINY_MULTIPERIOD = os.path.join(REPO, "tests", "fixtures", "tiny_multiperiod.csv")
SAMPLE = os.path.join(REPO, "examples", "sample.csv")
ADVANCED = os.path.join(REPO, "examples", "sample_advanced.csv")

#: A million units, upper-case names, one capped supplier. The event that
#: used to hang or not depending on which supplier's name sorted first.
MCU_EVENT = """\
part,supplier,demand,unit_cost,share_max,dual_source
ABC,infineon,1000000,100,,1
ABC,ti,1000000,89,,
ABC,CNS,1000000,80,20,
"""

BLOCKED = "part,supplier,demand,unit_cost,capacity\np,a,10,1,4\np,b,10,2,3\n"


def write(test, text: str, suffix: str = ".csv") -> str:
    """A temporary file holding `text`, removed when the test ends."""
    fd, path = tempfile.mkstemp(suffix=suffix)
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    test.addCleanup(os.unlink, path)
    return path


def cli(*args, stdin=None, expect=0, env=None) -> subprocess.CompletedProcess:
    """Run the command line, checking how it exits."""
    proc = subprocess.run(
        [sys.executable, "-m", "p2clpfd", *map(str, args)], input=stdin, capture_output=True,
        text=True, encoding="utf-8", cwd=REPO, timeout=120, env={**os.environ, **(env or {})},
    )
    assert proc.returncode == expect, (
        f"expected exit {expect}, got {proc.returncode}\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    )
    return proc


def cli_json(*args, **kwargs):
    return json.loads(cli(*args, "--json", **kwargs).stdout)
