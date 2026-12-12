"""Optionally sign the built Windows artifacts with signtool.

Credentials come from the arguments or, when omitted, from
``TPC_SIGN_PFX`` / ``TPC_SIGN_PFX_PASSWORD``. Without them signing is skipped
and the build continues.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def sign(
    exe: Path,
    *,
    pfx: str | None = None,
    password: str | None = None,
    timestamp_url: str = "http://timestamp.digicert.com",
) -> bool:
    pfx = pfx or os.environ.get("TPC_SIGN_PFX")
    password = password or os.environ.get("TPC_SIGN_PFX_PASSWORD")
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


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv if argv is None else argv)[1:]
    if len(args) != 1:
        print("usage: sign_windows.py EXE", file=sys.stderr)
        return 2
    if not (os.environ.get("TPC_SIGN_PFX") and os.environ.get("TPC_SIGN_PFX_PASSWORD")):
        print("TPC_SIGN_PFX / TPC_SIGN_PFX_PASSWORD not set; skipping signing",
              file=sys.stderr)
        return 2
    if not sign(Path(args[0])):
        print("signing failed", file=sys.stderr)
        return 1
    print("signed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
