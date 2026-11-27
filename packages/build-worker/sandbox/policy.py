"""Sandbox execution policy for TeX compilation (NFR-06 / SEC-01 / SE-01 / SE-02)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SandboxPolicy:
    shell_escape: bool = False
    network_access: bool = False
    timeout_sec: int = 30
    max_output_bytes: int = 50 * 1024 * 1024  # 50 MiB
    max_remote_image_bytes: int = 10 * 1024 * 1024  # 10 MiB per HTTPS image
    remote_timeout_sec: int = 10

    def __post_init__(self) -> None:
        if self.shell_escape:
            raise ValueError("SEC-01 violation: shell_escape cannot be enabled in Litho sandbox policy.")
