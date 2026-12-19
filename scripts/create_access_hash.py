"""Generate an scrypt access-password hash for a secret manager."""

from getpass import getpass
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from careerops.auth import make_password_hash

password = getpass("Choose the CareerOps access password (minimum 16 characters): ")
if len(password) < 16:
    raise SystemExit("Password must be at least 16 characters.")
print("CAREEROPS_ACCESS_PASSWORD_HASH=" + make_password_hash(password))
