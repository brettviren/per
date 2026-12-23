"""The uv backend: Python tools."""

from __future__ import annotations

from per.config import Package
from per.dev import Clone


def install_command(pkg: Package, clone: Clone | None = None, force: bool = False) -> list[str]:
    """Install from ``clone``, editable, or else from the source.

    uv switches a tool over when this names another source than before.
    """
    cmd = ["uv", "tool", "install", *(f"--with={w}" for w in pkg.with_)]
    if pkg.python:
        cmd.append(f"--python={pkg.python}")
    if force:
        cmd.append("--force")
    if clone:
        return [*cmd, "--editable", str(clone.path) + (f"[{','.join(pkg.extras)}]" if pkg.extras else "")]
    return [*cmd, pkg.spec]


def upgrade_command(pkg: Package) -> list[str]:
    return ["uv", "tool", "upgrade", pkg.name]
