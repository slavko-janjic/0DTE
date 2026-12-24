"""The frontend's pure helpers (webui/api.js), run in node. Skipped where node
isn't installed; GitHub's runners have it."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
API_JS = Path(__file__).parent.parent / "webui" / "api.js"

pytestmark = pytest.mark.skipif(NODE is None, reason="node isn't installed")


def run_js(expression: str):
    """Evaluate `expression` with webui/api.js loaded as `A`."""
    script = ("global.window = global;" + API_JS.read_text(encoding="utf-8")
              + f"\nvar A = window.API; process.stdout.write(JSON.stringify({expression}));")
    done = subprocess.run([NODE, "-"], input=script.encode("utf-8"), capture_output=True,
                          timeout=30, check=True)
    return json.loads(done.stdout.decode("utf-8"))


def test_exit_choices_always_include_the_value_in_force():
    assert run_js("A.exitChoices([null, 5, 10, 50], 35)") == [None, 5, 10, 35, 50]
    assert run_js("A.exitChoices([null, 5, 10, 50], 10)") == [None, 5, 10, 50]
    assert run_js("A.exitChoices([null, 5, 10, 50], null)") == [None, 5, 10, 50]


def test_a_result_of_zero_has_no_plus_sign():
    """An untouched bot showed "+$0" and "+0.0%", which reads like a small gain."""
    assert run_js("[A.signedMoney(0), A.signedPct(0, 1), A.signedPct(0.04, 1), A.signedMoney(-0.2)]") == [
        "$0", "0.0%", "0.0%", "$0"]
    assert run_js("[A.signedMoney(6), A.signedPct(-1.52, 1), A.signedMoney(null)]") == ["+$6", "\u22121.5%", "\u2014"]
