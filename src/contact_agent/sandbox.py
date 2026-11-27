"""Clients for the local stack, and a refusal to build clients for anything else.

Every tool in this package that speaks an AWS protocol gets its clients here. The
endpoint must be a loopback address and the credentials must be the literal dummy
pair, both passed explicitly, so nothing is read from ~/.aws, a profile or instance
metadata. scripts/preflight.sh makes the same checks for the Makefile.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import boto3
from botocore.config import Config

from .fixtures import REPO_ROOT

_LOOPBACK = re.compile(r"^http://(localhost|127\.0\.0\.1):\d{2,5}$")
OUTPUTS_FILE = REPO_ROOT / ".run" / "outputs.json"


class SandboxError(RuntimeError):
    pass


def endpoint_url() -> str:
    endpoint = os.environ.get("SELFSERVICE_ENDPOINT_URL", "")
    if not _LOOPBACK.match(endpoint):
        raise SandboxError(
            f"SELFSERVICE_ENDPOINT_URL must be http://localhost:<port> or http://127.0.0.1:<port>, got {endpoint!r}. "
            "Run this through the Makefile."
        )
    if os.environ.get("AWS_ACCESS_KEY_ID") != "test" or os.environ.get("AWS_SECRET_ACCESS_KEY") != "test":
        raise SandboxError("AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY must both be the literal string 'test'")
    for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_SESSION_TOKEN", "AWS_ROLE_ARN"):
        if os.environ.get(name):
            raise SandboxError(f"{name} must be unset")
    return endpoint


@dataclass(frozen=True)
class Sandbox:
    endpoint: str
    region: str = "us-east-1"

    def _session(self) -> Any:
        return boto3.session.Session(
            aws_access_key_id="test",
            aws_secret_access_key="test",  # noqa: S106
            region_name=self.region,
        )

    def client(self, service: str, *, read_timeout: int = 60) -> Any:
        config = Config(retries={"max_attempts": 2, "mode": "standard"}, read_timeout=read_timeout, connect_timeout=5)
        return self._session().client(service, endpoint_url=self.endpoint, config=config)

    def resource(self, service: str) -> Any:
        return self._session().resource(service, endpoint_url=self.endpoint)


def sandbox() -> Sandbox:
    return Sandbox(endpoint=endpoint_url())


def stack_outputs(path: Path = OUTPUTS_FILE) -> dict[str, Any]:
    """Terraform outputs of the local stack, written by `make deploy`."""
    if not path.exists():
        raise SandboxError(f"{path} not found. Run `make up deploy` first.")
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {name: entry["value"] for name, entry in raw.items()}
