"""Optionally sign the built Windows artifacts with signtool."""

from __future__ import annotations

import subprocess
from pathlib import Path


def sign(
    exe: Path,
    *,
    pfx: str | None = None,
    password: str | None = None,
    timestamp_url: str = "http://timestamp.digicert.com",
) -> bool:
    if not pfx or not password:
        return False
    try:
        subprocess.run(
            [
                "signtool",
                "sign",
                "/fd",
                "SHA256",
                "/tr",
                timestamp_url,
                "/td",
                "SHA256",
                "/f",
                pfx,
                "/p",
                password,
                str(exe),
            ],
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return False
    return True
