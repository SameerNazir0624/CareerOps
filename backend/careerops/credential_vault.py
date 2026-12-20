"""OS-backed (Windows DPAPI) local-only credential vault for employer portals.

Credentials are encrypted at rest on the local machine and never stored in Neon,
application databases, frontend state, logs, or API responses.
"""

from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes
import hashlib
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


ALLOWED_CREDENTIAL_DOMAINS = (
    "amazon.jobs",
    "amazon.work",
    "atoz-login.amazon.work",
    "account.amazon.jobs",
    "greenhouse.io",
    "boards.greenhouse.io",
    "job-boards.greenhouse.io",
    "lever.co",
    "jobs.lever.co",
    "ashbyhq.com",
    "jobs.ashbyhq.com",
    "myworkdayjobs.com",
    "127.0.0.1",
    "localhost",
)


def validate_credential_domain(domain: str) -> str:
    norm = domain.strip().lower().lstrip(".")
    if not norm or "/" in norm or ":" in norm or " " in norm:
        raise ValueError("Invalid employer domain format.")
    if any(norm == allowed or norm.endswith(f".{allowed}") for allowed in ALLOWED_CREDENTIAL_DOMAINS):
        return norm
    raise ValueError(f"Domain '{norm}' is not in the authorized employer credential allowlist.")


def _device_token_path() -> Path:
    raw = os.getenv("CAREEROPS_AGENT_TOKEN_PATH", "").strip()
    if raw:
        return Path(raw)
    return Path.home() / ".careerops" / "agent_token.json"


def save_device_token(api_base: str, device_id: int, device_token: str) -> None:
    path = _device_token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (ValueError, OSError):
            data = {}
    data[api_base.rstrip("/")] = {
        "device_id": device_id,
        "encrypted_token": _encrypt_secret(device_token),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def load_device_token(api_base: str) -> tuple[int, str] | None:
    path = _device_token_path()
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        entry = data.get(api_base.rstrip("/")) if isinstance(data, dict) else None
        if not isinstance(entry, dict) or not entry.get("encrypted_token"):
            return None
        return int(entry["device_id"]), _decrypt_secret(str(entry["encrypted_token"]))
    except (ValueError, OSError, RuntimeError):
        return None


def _device_keys_path() -> Path:
    raw = os.getenv("CAREEROPS_AGENT_KEYS_PATH", "").strip()
    if raw:
        return Path(raw)
    return Path.home() / ".careerops" / "agent_keys.json"


_SEEN_AGENT_NONCES: dict[str, float] = {}


def ensure_device_keypair(device_id: int) -> dict[str, str]:
    """Ensure a 2048-bit RSA-OAEP keypair exists locally for this device; private key is DPAPI-encrypted."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    path = _device_keys_path()
    data: dict[str, Any] = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (ValueError, OSError):
            data = {}
    key = str(device_id)
    existing = data.get(key)
    if isinstance(existing, dict) and existing.get("encrypted_private_key") and existing.get("public_key_spki"):
        return {
            "public_key_spki": str(existing["public_key_spki"]),
            "key_fingerprint": str(existing["key_fingerprint"]),
        }

    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv_pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    pub_der = priv.public_key().public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    pub_b64 = base64.b64encode(pub_der).decode("ascii")
    fingerprint = hashlib.sha256(pub_der).hexdigest()
    data[key] = {
        "encrypted_private_key": _encrypt_secret(priv_pem),
        "public_key_spki": pub_b64,
        "key_fingerprint": fingerprint,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return {"public_key_spki": pub_b64, "key_fingerprint": fingerprint}


def decrypt_sealed_credential(
    device_id: int,
    owner_id: str,
    ciphertext_b64: str,
    *,
    expected_nonce: str | None = None,
    expected_domain: str | None = None,
) -> dict[str, Any]:
    """Decrypt a browser-sealed RSA-OAEP (SHA-256) credential envelope locally using the DPAPI private key."""
    import time
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    path = _device_keys_path()
    if not path.exists():
        raise RuntimeError("Local device private key not found.")
    data = json.loads(path.read_text(encoding="utf-8"))
    entry = data.get(str(device_id)) if isinstance(data, dict) else None
    if not isinstance(entry, dict) or not entry.get("encrypted_private_key"):
        raise RuntimeError("Local device private key entry missing.")

    priv_pem = _decrypt_secret(str(entry["encrypted_private_key"])).encode("ascii")
    priv = serialization.load_pem_private_key(priv_pem, password=None)
    envelope = json.loads(base64.b64decode(ciphertext_b64).decode("utf-8"))
    if not isinstance(envelope, dict) or envelope.get("v") != 1:
        raise ValueError("Unsupported sealed credential envelope format.")
    aes_key = priv.decrypt(
        base64.b64decode(envelope["ek"]),
        padding.OAEP(
            mgf=padding.MGF1(algorithm=hashes.SHA256()),
            algorithm=hashes.SHA256(),
            label=None,
        ),
    )
    iv = base64.b64decode(envelope["iv"])
    ct = base64.b64decode(envelope["ct"])
    plaintext = AESGCM(aes_key).decrypt(iv, ct, None)
    payload = json.loads(plaintext.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Invalid sealed credential payload.")

    # Device binding
    if int(payload.get("device_id", -1)) != int(device_id):
        raise ValueError("Sealed credential device_id mismatch.")
    # Owner binding (allow 'self' from browser when server already verified owner session)
    p_owner = str(payload.get("owner_id") or "")
    if p_owner and p_owner not in ("self", owner_id):
        raise ValueError("Sealed credential owner_id mismatch.")
    # Expiry check
    exp_raw = str(payload.get("expires_at") or "")
    exp_dt = datetime.fromisoformat(exp_raw.replace("Z", "+00:00"))
    if exp_dt <= datetime.now(timezone.utc):
        raise ValueError("Sealed credential envelope has expired.")
    # Replay protection
    nonce = str(payload.get("nonce") or "").strip()
    if not nonce or (expected_nonce and nonce != expected_nonce):
        raise ValueError("Sealed credential nonce missing or mismatched.")
    now_mono = time.monotonic()
    for k, seen_at in list(_SEEN_AGENT_NONCES.items()):
        if now_mono - seen_at > 600:
            _SEEN_AGENT_NONCES.pop(k, None)
    if nonce in _SEEN_AGENT_NONCES:
        raise ValueError("Sealed credential replay detected (nonce already used).")
    _SEEN_AGENT_NONCES[nonce] = now_mono
    # Domain allowlist & envelope binding for upsert
    action = str(payload.get("action") or "upsert")
    if action == "upsert":
        norm_domain = validate_credential_domain(str(payload.get("domain") or ""))
        if expected_domain and norm_domain != expected_domain.strip().lower():
            raise ValueError("Sealed credential domain mismatch.")
        payload["domain"] = norm_domain
    return payload


def list_credentials(owner_id: str) -> list[dict[str, Any]]:
    return [_public_view(item) for item in _load_vault() if item.get("owner_id") == owner_id]


def upsert_credential(owner_id: str, *, employer: str, domain: str, username: str, password: str, enabled: bool = True) -> dict[str, Any]:
    now = datetime.now(timezone.utc).isoformat()
    norm_domain = validate_credential_domain(domain)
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
