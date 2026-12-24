"""Tiny stand-ins for sketch2vector_v3.py. They need no OpenCV. Not a test module."""

import textwrap
from pathlib import Path

_OK_BODY = """
import json, sys, time
argv = sys.argv[1:]
open("argv.json", "w").write(json.dumps(argv))
out = argv[argv.index("-o") + 1]
for line in (
    "[1/6] Ink        (10x10, working at x1)",
    "[2/6] Centre lines",
    "[3/6] Weights, stitching, details",
    "[4/6] Curves",
    "[5/6] Writing SVG",
    "[6/6] Done -> " + out,
):
    print(line)
{summary}
open(out, "w").write('<svg xmlns="http://www.w3.org/2000/svg"><g id="Garment_1"/></svg>')
"""

_SLOW_STAGES_BODY = """
import sys, time
print("[1/6] Ink        (10x10, working at x1)")
sys.stdout.flush()
time.sleep(30)
"""

_SLOW_OK_BODY = _OK_BODY.replace(
    "    print(line)\n",
    '    print(line)\n    if line.startswith("[2/6]"):\n        sys.stdout.flush()\n        time.sleep(4)\n',
)

_CRASH_MID_BODY = """
import sys
print("[1/6] Ink        (10x10, working at x1)")
print("[2/6] Centre lines")
sys.stdout.flush()
raise RuntimeError("boom at centre lines")
"""

_KILLED_BODY = """
import os, signal, sys
print("[1/6] Ink        (10x10, working at x1)")
sys.stdout.flush()
os.kill(os.getpid(), signal.SIGKILL)
"""

_SUMMARY = """
print("  Outlines: 24  Seams: 126  Fine lines: 58  Stitch rows: 108  Hardware: 6  Zippers: 1  Fills: 0")
print("  Garment outer lines: 2")
"""

_ACCURACY = """
print("  Accuracy (within 1.5px): drawing covered 99.9%, vector on-line 100.0%, F1 99.9%")
"""

_SCRIPTS = {
    "ok": _OK_BODY.format(summary=_SUMMARY + _ACCURACY),
    "no_summary": _OK_BODY.format(summary=""),
    "fail_read": 'import sys\nsys.exit("Could not read image: x")\n',
    "crash": "raise RuntimeError('boom')\n",
    "crash_mid": _CRASH_MID_BODY,
    "killed": _KILLED_BODY,
    "no_output": "print('[1/6] Ink')\n",
    "slow": "import time\ntime.sleep(30)\n",
    "slow_stages": _SLOW_STAGES_BODY,
    "slow_ok": _SLOW_OK_BODY.format(summary=_SUMMARY + _ACCURACY),
}


def write_script(tmp_path: Path, variant: str) -> Path:
    path = tmp_path / f"fake_{variant}.py"
    path.write_text(textwrap.dedent(_SCRIPTS[variant]))
    return path
