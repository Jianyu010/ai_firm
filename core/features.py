import os

_web_fetch_override: bool | None = None
_mnemonic_os_override: bool | None = None


def _flag_enabled(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def set_web_fetch_enabled(enabled: bool | None) -> None:
    """Set or clear the in-process override for URL fetching."""
    global _web_fetch_override
    _web_fetch_override = enabled


def set_mnemonic_os_enabled(enabled: bool | None) -> None:
    """Set or clear the in-process override for MnemonicOS integration."""
    global _mnemonic_os_override
    _mnemonic_os_override = enabled


def web_fetch_enabled() -> bool:
    """Global switch for any network-backed URL fetching by AI Firm roles."""
    if _web_fetch_override is not None:
        return _web_fetch_override
    return _flag_enabled("AIFIRM_ENABLE_WEB_FETCH", default=False)


def mnemonic_os_enabled() -> bool:
    """Firm-side switch for MnemonicOS integration during this app session."""
    if _mnemonic_os_override is not None:
        return _mnemonic_os_override
    return _flag_enabled("AIFIRM_ENABLE_MNEMONIC_OS", default=True)
