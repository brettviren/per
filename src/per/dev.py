"""Dev clones: when a package's clone on this account is used instead of its source."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from per.config import Package


@dataclass(frozen=True)
class Clone:
    path: Path
    modified: int = 0  # changed tracked files; untracked ones do not count
    unpushed: int = 0  # commits on the current branch that no remote has
    problem: str | None = None  # git could not tell

    @property
    def in_use(self) -> bool:
        """Whether it holds work its source lacks.  If git cannot tell, assume so."""
        return bool(self.modified or self.unpushed or self.problem)

    def __str__(self) -> str:
        parts = [self.problem] if self.problem else []
        parts += [f"{self.modified} modified"] if self.modified else []
        parts += [f"{self.unpushed} unpushed"] if self.unpushed else []
        return f"{self.path} ({', '.join(parts) or 'clean'})"


def look(pkg: Package) -> Clone | None:
    """The package's dev clone, if this account has one.  Does not fetch."""
    if not pkg.dev or not (pkg.dev / ".git").exists():
        return None

    def git(*args: str) -> str:
        r = subprocess.run(["git", "-C", str(pkg.dev), *args], capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError((r.stderr.strip().splitlines() or ["git failed"])[0])
        return r.stdout

    try:
        modified = len(git("status", "--porcelain", "--untracked-files=no").splitlines())
        unpushed = int(git("rev-list", "--count", "HEAD", "--not", "--remotes"))
    except (OSError, RuntimeError) as e:
        return Clone(pkg.dev, problem=str(e))
    return Clone(pkg.dev, modified, unpushed)


def in_use(pkg: Package) -> Clone | None:
    clone = look(pkg)
    return clone if clone and clone.in_use else None
