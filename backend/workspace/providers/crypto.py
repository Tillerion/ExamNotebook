"""Cross-platform AES-256-GCM secret encryption for Provider Hub and parser API credentials."""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import tempfile
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ..common import WorkspaceError

SECRET_KEY_ENV = "EXAMNOTEBOOK_SECRET_KEY"
CONFIG_DIR_ENV = "EXAMNOTEBOOK_CONFIG_DIR"
_CIPHERTEXT_PREFIX = "enc:v1:"
_NONCE_BYTES = 12
_KEY_BYTES = 32


def _config_dir() -> Path:
    env_dir = os.environ.get(CONFIG_DIR_ENV, "").strip()
    if env_dir:
        return Path(env_dir)
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        base = Path(local_app_data) if local_app_data else Path.home()
        return base / "ExamNotebook"
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg) if xdg else (Path.home() / ".config")
    return base / "ExamNotebook"


def _master_key_path() -> Path:
    return _config_dir() / "master.key"


def _derive_key_from_env(raw: str) -> bytes:
    cleaned = raw.strip()
    try:
        decoded = base64.urlsafe_b64decode(cleaned.encode("ascii"))
        if len(decoded) == _KEY_BYTES:
            return decoded
    except Exception:
        pass
    return hashlib.sha256(cleaned.encode("utf-8")).digest()


_personal_key: bytes | None = None


def pin_personal_key(key: bytes) -> None:
    global _personal_key
    _personal_key = key


def _load_or_create_master_key() -> bytes:
    if os.environ.get("EXAMNOTEBOOK_CLOUD") == "1" and os.environ.get("EXAM_CLOUD_PROFILE") == "personal":
        try:
            if _personal_key and _master_key_path().read_bytes().strip() == base64.urlsafe_b64encode(_personal_key):
                return _personal_key
        except OSError:
            pass
        raise WorkspaceError(503, "secret_key_unavailable", "个人工作区密钥缺失或已更换，请恢复原密钥。")
    env_secret = os.environ.get(SECRET_KEY_ENV, "").strip()
    if env_secret:
        return _derive_key_from_env(env_secret)

    key_path = _master_key_path()
    try:
        if not key_path.exists():
            key_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                dir=key_path.parent, prefix=".master-key-", delete=False,
            ) as handle:
                tmp_path = Path(handle.name)
                handle.write(base64.urlsafe_b64encode(secrets.token_bytes(_KEY_BYTES)))
            try:
                # Publish a complete key without replacing a concurrent worker's key.
                os.link(tmp_path, key_path)
            except FileExistsError:
                pass
            finally:
                tmp_path.unlink(missing_ok=True)
        raw = key_path.read_text(encoding="utf-8").strip()
        if not raw:
            raise ValueError("empty master key")
        return _derive_key_from_env(raw)
    except (OSError, ValueError):
        raise WorkspaceError(
            500, "secret_key_unavailable", "无法读取或初始化主密钥，请检查配置目录。",
        ) from None


def encrypt_secret(plaintext: str) -> str:
    """Encrypt a non-empty secret string using AES-256-GCM; empty strings stay empty."""
    if not plaintext:
        return ""
    cleaned = plaintext.strip()
    if not cleaned:
        return ""
    if "\x00" in cleaned:
        raise WorkspaceError(422, "invalid_input", "密钥包含非法空字符。")
    key = _load_or_create_master_key()
    nonce = secrets.token_bytes(_NONCE_BYTES)
    cipher = AESGCM(key).encrypt(nonce, cleaned.encode("utf-8"), None)
    token = base64.urlsafe_b64encode(nonce + cipher).decode("ascii")
    return f"{_CIPHERTEXT_PREFIX}{token}"


def can_decrypt_locally(ciphertext: str) -> bool:
    """Check the active environment only, without creating or replacing a key."""
    try:
        raw = os.environ.get(SECRET_KEY_ENV, "").strip() or _master_key_path().read_text("utf-8").strip()
        return bool(raw and isinstance(ciphertext, str) and decrypt_secret(ciphertext, key=_derive_key_from_env(raw)))
    except (WorkspaceError, OSError, ValueError):
        return False


def decrypt_secret(ciphertext: str, *, key: bytes | None = None) -> str:
    """Decrypt an AES-256-GCM encrypted secret; returns empty string for empty input."""
    if not ciphertext:
        return ""
    if not ciphertext.startswith(_CIPHERTEXT_PREFIX):
        # Refuse silently returning unencrypted garbage; caller should re-save credentials.
        raise WorkspaceError(500, "secret_decrypt_failed", "已保存的凭据格式无效，请重新填写密钥。")
    encoded = ciphertext[len(_CIPHERTEXT_PREFIX) :]
    try:
        blob = base64.urlsafe_b64decode(encoded.encode("ascii"))
        if len(blob) <= _NONCE_BYTES + 16:
            raise ValueError("ciphertext too short")
        nonce = blob[:_NONCE_BYTES]
        payload = blob[_NONCE_BYTES:]
        key = key or _load_or_create_master_key()
        plain_bytes = AESGCM(key).decrypt(nonce, payload, None)
        return plain_bytes.decode("utf-8")
    except (InvalidTag, ValueError, UnicodeDecodeError) as exc:
        raise WorkspaceError(
            500,
            "secret_decrypt_failed",
            "无法解密已保存的密钥（可能更换了主密钥或运行环境），请在设置中重新保存该密钥。",
        ) from exc


def mask_secret(plaintext: str) -> str:
    """Return a display-safe masked preview (never exposing full credentials)."""
    cleaned = (plaintext or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 6:
        return "••••••"
    if len(cleaned) <= 10:
        return f"{cleaned[:2]}••••{cleaned[-2:]}"
    return f"{cleaned[:4]}••••{cleaned[-4:]}"
