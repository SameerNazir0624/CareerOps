"""Start the local API and frontend together; Ctrl+C stops both."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON = sys.executable
NPM = "npm.cmd" if os.name == "nt" else "npm"
ENV = os.environ.copy()
ENV.setdefault("CAREEROPS_ENV", "development")
ENV.setdefault("CAREEROPS_SEED_FIXTURES", "true")

processes = [
    subprocess.Popen([PYTHON, "-m", "uvicorn", "careerops.main:app", "--app-dir", str(ROOT / "backend")], cwd=ROOT, env=ENV),
    subprocess.Popen([NPM, "run", "dev"], cwd=ROOT / "frontend", env=ENV),
]
try:
    while all(process.poll() is None for process in processes):
        time.sleep(0.4)
except KeyboardInterrupt:
    pass
finally:
    for process in processes:
        if process.poll() is None:
            process.terminate()
    for process in processes:
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
