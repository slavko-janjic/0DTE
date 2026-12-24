"""The frontend's pure helpers (webui/api.js, webui/charts.js), run in node. Skipped where node
isn't installed; GitHub's runners have it."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
WEBUI = Path(__file__).parent.parent / "webui"

pytestmark = pytest.mark.skipif(NODE is None, reason="node isn't installed")


def run_js(expression: str):
    """Evaluate `expression` with webui/api.js loaded as `A` and charts.js as `C`."""
    script = ("global.window = global;" + "".join((WEBUI / name).read_text(encoding="utf-8")
                                                 for name in ("api.js", "charts.js"))
              + f"\nvar A = window.API, C = window.Charts; process.stdout.write(JSON.stringify({expression}));")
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


def test_every_date_reads_the_same_way():
    """The API sends "12-22", "2026-12-22" and "07-06 16:30"; the page showed all three."""
    now = "new Date(2026, 11, 24)"
    assert run_js(f"['12-22', '2026-12-22', '2025-12-22', '07-06 16:30', '2026-12-23T20:15:02'].map("
                  f"function (d) {{ return A.day(d, {now}); }})") == [
        "Dec 22", "Dec 22", "Dec 22, 2025", "Jul 6, 16:30", "Dec 23, 20:15"]
    assert run_js("[A.day('09:45'), A.day(null), A.day('never')]") == ["09:45", "\u2014", "never"]


def test_axis_steps_are_round_numbers_inside_the_range():
    assert run_js("C.ticks(-480, 230, 4)") == [-400, -200, 0, 200]
    assert run_js("C.ticks(604.2, 607.9, 4)") == [605, 606, 607]
    assert run_js("C.ticks(0, 0.3, 3)") == [0, 0.1, 0.2, 0.3]
    assert run_js("C.ticks(5, 5, 3)") == [5]


def test_axis_labels_never_round_a_step_away():
    """A $2.50 step was labelled $668, $670, $673."""
    assert run_js("[C.places([667.5, 670, 672.5]), C.places([0, 200]), C.places([0, 0.25, 0.5])]") == [1, 0, 2]


def test_a_trend_line_needs_two_days_and_says_what_it_shows():
    assert run_js("C.spark([])") == "" and run_js("C.spark([['2026-12-23', 0]])") == ""
    svg = run_js("C.spark([['2026-10-20', 0], ['2026-12-22', -3.1], ['2026-12-23', 6.48]])")
    assert "since Oct 20" in svg and "low \u22123.1%" in svg and "now +6.5%" in svg
    assert "NaN" not in run_js("C.spark([['2026-12-22', 0], ['2026-12-23', 0]])")
