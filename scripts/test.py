"""Run all backend tests and check the frontend production build."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
env = os.environ.copy()
env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(ROOT / "backend"), env.get("PYTHONPATH", ""))))
steps = [
    [sys.executable, "-m", "pytest", str(ROOT / "backend" / "tests"), "-q", "-p", "no:cacheprovider"],
    ["npm.cmd" if os.name == "nt" else "npm", "run", "build"],
]
for command in steps:
    result = subprocess.run(command, cwd=ROOT if "pytest" in command else ROOT / "frontend", env=env)
    if result.returncode:
        raise SystemExit(result.returncode)
