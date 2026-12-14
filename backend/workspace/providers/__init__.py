"""Cross-platform Provider Hub: encrypted credentials, presets, capability slots, and LLM adapters."""

from __future__ import annotations

from .crypto import decrypt_secret, encrypt_secret, mask_secret
from .registry import (
    CAPABILITY_SLOTS,
    PROVIDER_PRESETS,
    CapabilitySlot,
    ProviderProtocol,
    ProviderRuntimeConfig,
    SlotBinding,
)
from .routes import router

__all__ = [
    "CAPABILITY_SLOTS",
    "PROVIDER_PRESETS",
    "CapabilitySlot",
    "ProviderProtocol",
    "ProviderRuntimeConfig",
    "SlotBinding",
    "decrypt_secret",
    "encrypt_secret",
    "mask_secret",
    "router",
]
