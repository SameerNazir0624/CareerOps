"""OS-backed (Windows DPAPI) local-only credential vault for employer portals.

Credentials are encrypted at rest on the local machine and never stored in Neon,
application databases, frontend state, logs, or API responses.
"""

from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4


def _vault_path() -> Path:
    raw = os.getenv("CAREEROPS_VAULT_PATH", "").strip()
    if raw:
        return Path(raw)
    return Path.home() / ".careerops" / "employer_vault.json"


def _profiles_root() -> Path:
    raw = os.getenv("CAREEROPS_BROWSER_PROFILES_DIR", "").strip()
    if raw:
        return Path(raw)
    return Path.home() / ".careerops" / "browser-profiles"


def browser_profile_dir(owner_id: str, domain: str) -> Path:
    safe_owner = re.sub(r"[^A-Za-z0-9._-]", "_", owner_id)[:64] or "default"
    safe_domain = re.sub(r"[^A-Za-z0-9._-]", "_", domain.lower())[:120] or "default"
    path = _profiles_root() / safe_owner / safe_domain
    path.mkdir(parents=True, exist_ok=True)
    return path


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", ctypes.wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def _encrypt_secret(plaintext: str) -> str:
    raw = plaintext.encode("utf-8")
    if os.name == "nt":
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        in_blob = _DATA_BLOB(len(raw), ctypes.cast(ctypes.create_string_buffer(raw, len(raw)), ctypes.POINTER(ctypes.c_byte)))
        out_blob = _DATA_BLOB()
        if not crypt32.CryptProtectData(ctypes.byref(in_blob), "CareerOpsVault", None, None, None, 0, ctypes.byref(out_blob)):
            raise RuntimeError("Windows DPAPI CryptProtectData failed")
        try:
            encrypted = ctypes.string_at(out_blob.pbData, out_blob.cbData)
            return "dpapi:" + base64.b64encode(encrypted).decode("ascii")
        finally:
            kernel32.LocalFree(out_blob.pbData)
    raise RuntimeError("OS-backed DPAPI encryption is required on Windows.")


def _decrypt_secret(encoded: str) -> str:
    if not encoded.startswith("dpapi:"):
        raise ValueError("Unsupported credential ciphertext format")
    raw = base64.b64decode(encoded[6:])
    if os.name == "nt":
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        in_blob = _DATA_BLOB(len(raw), ctypes.cast(ctypes.create_string_buffer(raw, len(raw)), ctypes.POINTER(ctypes.c_byte)))
        out_blob = _DATA_BLOB()
        if not crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)):
            raise RuntimeError("Windows DPAPI CryptUnprotectData failed")
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData).decode("utf-8")
        finally:
            kernel32.LocalFree(out_blob.pbData)
    raise RuntimeError("OS-backed DPAPI decryption is required on Windows.")


def _load_vault() -> list[dict[str, Any]]:
    path = _vault_path()
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (ValueError, OSError):
        return []


def _save_vault(items: list[dict[str, Any]]) -> None:
    path = _vault_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")


def _mask_username(username: str) -> str:
    u = username.strip()
    if "@" in u:
        local, dom = u.split("@", 1)
        return f"{local[:1]}***@{dom}" if local else f"***@{dom}"
    return f"{u[:1]}***" if len(u) > 1 else "***"


def _public_view(entry: dict[str, Any]) -> dict[str, Any]:
    prof = browser_profile_dir(entry["owner_id"], entry["domain"])
    has_profile = any(prof.iterdir()) if prof.exists() else False
    return {
        "id": entry["id"],
        "employer": entry["employer"],
        "domain": entry["domain"],
        "username_masked": _mask_username(entry["username"]),
        "enabled": bool(entry.get("enabled", True)),
        "session_status": entry.get("session_status", "not_authenticated"),
        "last_authenticated_at": entry.get("last_authenticated_at"),
        "updated_at": entry.get("updated_at"),
        "browser_profile_exists": has_profile,
    }


def list_credentials(owner_id: str) -> list[dict[str, Any]]:
    return [_public_view(item) for item in _load_vault() if item.get("owner_id") == owner_id]


def upsert_credential(owner_id: str, *, employer: str, domain: str, username: str, password: str, enabled: bool = True) -> dict[str, Any]:
    now = datetime.now(timezone.utc).isoformat()
    norm_domain = domain.strip().lower()
    items = _load_vault()
    existing = next((i for i in items if i.get("owner_id") == owner_id and i.get("domain") == norm_domain), None)
    enc = _encrypt_secret(password)
    if existing:
        existing["employer"] = employer.strip()
        existing["username"] = username.strip()
        existing["encrypted_password"] = enc
        existing["enabled"] = enabled
        existing["updated_at"] = now
        entry = existing
    else:
        entry = {
            "id": str(uuid4()),
            "owner_id": owner_id,
            "employer": employer.strip(),
            "domain": norm_domain,
            "username": username.strip(),
            "encrypted_password": enc,
            "enabled": enabled,
            "session_status": "not_authenticated",
            "last_authenticated_at": None,
            "updated_at": now,
        }
        items.append(entry)
    _save_vault(items)
    return _public_view(entry)


def update_credential_state(owner_id: str, cred_id: str, *, enabled: bool | None = None, password: str | None = None, username: str | None = None) -> dict[str, Any] | None:
    now = datetime.now(timezone.utc).isoformat()
    items = _load_vault()
    entry = next((i for i in items if i.get("id") == cred_id and i.get("owner_id") == owner_id), None)
    if not entry:
        return None
    if enabled is not None:
        entry["enabled"] = enabled
    if username is not None and username.strip():
        entry["username"] = username.strip()
    if password is not None and password:
        entry["encrypted_password"] = _encrypt_secret(password)
    entry["updated_at"] = now
    _save_vault(items)
    return _public_view(entry)


def delete_credential(owner_id: str, cred_id: str) -> bool:
    items = _load_vault()
    kept = [i for i in items if not (i.get("id") == cred_id and i.get("owner_id") == owner_id)]
    if len(kept) == len(items):
        return False
    _save_vault(kept)
    return True


def record_session_status(owner_id: str, domain: str, status: str) -> None:
    now = datetime.now(timezone.utc).isoformat()
    norm_domain = domain.strip().lower()
    items = _load_vault()
    changed = False
    for entry in items:
        if entry.get("owner_id") == owner_id and (entry.get("domain") == norm_domain or norm_domain.endswith(f".{entry.get('domain')}")):
            entry["session_status"] = status
            if status == "authenticated":
                entry["last_authenticated_at"] = now
            entry["updated_at"] = now
            changed = True
    if changed:
        _save_vault(items)


def get_authorized_credential(owner_id: str, url: str) -> dict[str, str] | None:
    host = (urlsplit(url).hostname or "").lower()
    if not host:
        return None
    for entry in _load_vault():
        if entry.get("owner_id") != owner_id or not entry.get("enabled", True):
            continue
        dom = str(entry.get("domain") or "").lower()
        if host == dom or host.endswith(f".{dom}"):
            return {
                "employer": entry["employer"],
                "domain": dom,
                "username": entry["username"],
                "password": _decrypt_secret(entry["encrypted_password"]),
            }
    return None
