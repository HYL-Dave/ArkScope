"""SDK eligibility is distinct from exact execution and verification identity."""

import warnings
import logging
import threading

from packaging.version import InvalidVersion, Version


# Release evidence is documented in SA_SDK_COMPATIBILITY_E_20261115.md.
MINIMUM_VERSIONS = {
    "openai": "3.50.0", "openai-agents": "0.24.0", "anthropic": "2.8.0",
    "claude-agent-sdk": "0.2.181", "claude-cli": "2.1.323", "openai-codex": "0.167.2",
}
VERIFIED_VERSIONS = {
    "openai": frozenset({"3.50.0"}), "openai-agents": frozenset({"0.24.0"}),
    "anthropic": frozenset({"2.8.0"}), "claude-agent-sdk": frozenset({"0.2.181"}),
    "claude-cli": frozenset({"2.1.323"}), "openai-codex": frozenset({"0.167.2"}),
}
# Add only demonstrated incompatibilities, with a bounded diagnostic code.
INCOMPATIBLE_VERSIONS: dict[tuple[str, str], str] = {}
_logged_packages: set[str] = set()
_log_lock = threading.Lock()


class SdkCompatibilityError(ValueError):
    pass


class SdkUnverifiedWarning(UserWarning):
    pass


def assess_sdk(package: str, version: str, *, emit_warning: bool = False, log_warning: bool = False) -> dict:
    if package not in MINIMUM_VERSIONS:
        raise SdkCompatibilityError("sdk_package_unsupported")
    if type(version) is not str or not 0 < len(version) <= 64:
        raise SdkCompatibilityError("sdk_version_invalid")
    try:
        parsed = Version(version)
    except InvalidVersion:
        raise SdkCompatibilityError("sdk_version_invalid") from None
    if parsed < Version(MINIMUM_VERSIONS[package]):
        raise SdkCompatibilityError("sdk_version_too_old")
    if (package, str(parsed)) in INCOMPATIBLE_VERSIONS:
        raise SdkCompatibilityError("sdk_known_incompatible")
    verified = str(parsed) in VERIFIED_VERSIONS[package]
    if emit_warning and not verified:
        warnings.warn(f"sdk_unverified: {package} {parsed}; run compatibility checks before approval",
                      SdkUnverifiedWarning, stacklevel=2)
    if log_warning and not verified:
        with _log_lock:
            if package not in _logged_packages:
                logging.getLogger(__name__).warning(
                    "sdk_unverified: %s %s has not been compatibility-tested; execution is allowed", package, parsed)
                _logged_packages.add(package)
    return dict(package=package, version=version, minimum=MINIMUM_VERSIONS[package],
                status="verified" if verified else "unverified")


def forward_sdk_evidence(package: str, previous: str, current: str) -> bool:
    """Historical capability evidence is not a verification of the new SDK."""
    try:
        assess_sdk(package, previous)
        assess_sdk(package, current)
        return Version(previous) <= Version(current)
    except SdkCompatibilityError:
        return False
