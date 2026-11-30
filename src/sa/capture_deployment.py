"""Per-operation authorization for the guarded deployment runbook, never connect."""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, kw_only=True)
class DeploymentAuthorization:
    operation: str
    source: str
    backup: str
    manifest_sha256: str
    actor: str
    approval_reference: str


def require_authorization(authorization, *, operation, source, backup, manifest_sha256):
    """Bind separately obtained operator authority to one exact cold manifest."""
    if (type(authorization) is not DeploymentAuthorization
            or operation not in {"migrate", "downgrade"}
            or authorization.operation != operation
            or authorization.source != str(Path(source).resolve())
            or authorization.backup != str(Path(backup).resolve())
            or authorization.manifest_sha256 != manifest_sha256
            or not isinstance(authorization.actor, str) or not authorization.actor.strip()
            or not isinstance(authorization.approval_reference, str)
            or not authorization.approval_reference.strip()):
        raise ValueError("deployment authorization mismatch")
