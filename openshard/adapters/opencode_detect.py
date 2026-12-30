"""Is OpenCode installed here, and how to install it when it is not."""

from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass
class OpenCodeAvailability:
    available: bool
    path: str | None
    reason: str | None
    install_guidance: list[str]


_INSTALL_GUIDANCE_WIN32: list[str] = [
    "npm i -g opencode-ai@latest",
    "scoop install opencode",
    "choco install opencode",
]

_INSTALL_GUIDANCE_DARWIN: list[str] = [
    "brew install anomalyco/tap/opencode",
    "brew install opencode",
    "npm i -g opencode-ai@latest",
    "curl -fsSL https://opencode.ai/install | bash",
    "mise use -g opencode",
]

_INSTALL_GUIDANCE_LINUX: list[str] = [
    "curl -fsSL https://opencode.ai/install | bash",
    "npm i -g opencode-ai@latest",
    "mise use -g opencode",
]

_INSTALL_GUIDANCE_ALL: list[str] = [
    "npm i -g opencode-ai@latest",
    "scoop install opencode",
    "choco install opencode",
    "brew install anomalyco/tap/opencode",
    "curl -fsSL https://opencode.ai/install | bash",
    "mise use -g opencode",
]


def detect_opencode() -> OpenCodeAvailability:
    """Detect whether opencode is available. Never raises."""
    found = shutil.which("opencode")
    if found:
        return OpenCodeAvailability(available=True, path=found, reason=None, install_guidance=[])

    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA", "")
        if appdata:
            for name in ("opencode.cmd", "opencode.ps1", "opencode"):
                candidate = Path(appdata) / "npm" / name
                if candidate.is_file():
                    return OpenCodeAvailability(
                        available=True, path=str(candidate), reason=None, install_guidance=[]
                    )

    guidance = get_opencode_install_guidance()
    return OpenCodeAvailability(
        available=False,
        path=None,
        reason="opencode not found on PATH",
        install_guidance=guidance,
    )


def get_opencode_install_guidance(platform: str | None = None) -> list[str]:
    """Return platform-appropriate install options for OpenCode."""
    plat = platform if platform is not None else sys.platform
    if plat == "win32":
        return list(_INSTALL_GUIDANCE_WIN32)
    if plat == "darwin":
        return list(_INSTALL_GUIDANCE_DARWIN)
    if plat.startswith("linux"):
        return list(_INSTALL_GUIDANCE_LINUX)
    return list(_INSTALL_GUIDANCE_ALL)
