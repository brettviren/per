"""Dev clones: when a package's clone on this account is used instead of its source."""

from __future__ import annotations

import re
import shlex
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from per.config import Package


@dataclass(frozen=True)
class Clone:
    path: Path
    modified: int = 0  # changed tracked files; untracked ones do not count
    unpushed: int = 0  # commits on the current branch that no remote has
    idle_days: int = 0  # since the clone was made, its last commit or a change to a modified file
    problem: str | None = None  # git could not tell
    # What would be lost with the clone, but does not make per use it:
    untracked: int = 0
    stashes: int = 0
    elsewhere: int = 0  # unpushed commits on other branches

    @property
    def in_use(self) -> bool:
        """Whether it holds work its source lacks.  If git cannot tell, assume so."""
        return bool(self.modified or self.unpushed or self.problem)

    @property
    def work(self) -> str:
        """The work that makes per use it, and how long it has been left."""
        parts = [self.problem] if self.problem else []
        parts += [f"{self.modified} modified"] if self.modified else []
        parts += [f"{self.unpushed} unpushed"] if self.unpushed else []
        parts += [f"idle {self.idle_days}d"] if self.idle_days else []
        return ", ".join(parts)

    @property
    def leftovers(self) -> str:
        """What a clone that is not in use still has that no remote does."""
        found = ((self.untracked, "untracked"), (self.stashes, "stashed"),
                 (self.elsewhere, "unpushed on other branches"))
        return ", ".join(f"{n} {what}" for n, what in found if n)

    def __str__(self) -> str:
        return f"{self.path} ({self.work})"


def git(path: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError((r.stderr.strip().splitlines() or ["git failed"])[0])
    return r.stdout


def look(pkg: Package) -> Clone | None:
    """The package's dev clone, if this account has one.  Does not fetch."""
    return look_at(pkg.dev) if pkg.dev and (pkg.dev / ".git").exists() else None


def look_at(path: Path) -> Clone:
    try:
        changed, untracked = [], 0
        fields = iter(git(path, "status", "--porcelain", "-z", "--untracked-files=normal").split("\0"))
        for f in fields:
            if f.startswith("??"):
                untracked += 1
            elif f:
                changed.append(path / f[3:])
                if f[0] in "RC":  # the next field is the old name
                    next(fields, None)
        head = int(git(path, "rev-list", "--count", "HEAD", "--not", "--remotes"))
        every = int(git(path, "rev-list", "--count", "HEAD", "--branches", "--not", "--remotes"))
        times = [int(git(path, "log", "-1", "--format=%ct")), *(int(c.lstat().st_mtime) for c in changed if c.exists())]
        if (made := path / ".git" / "description").exists():  # git writes it once, on cloning
            times.append(int(made.stat().st_mtime))
        stashes = len(git(path, "stash", "list").splitlines())
    except (OSError, RuntimeError, ValueError) as e:
        return Clone(path, problem=str(e))
    idle = max(0, int((time.time() - max(times)) // 86400))
    return Clone(path, len(changed), head, idle, None, untracked, stashes, every - head)


def in_use(pkg: Package) -> Clone | None:
    clone = look(pkg)
    return clone if clone and clone.in_use else None


def ssh_url(url: str) -> str:
    """The ssh form of an http(s) URL, to push without a password.  Any other is kept.

    So is one with a port, as that tells nothing of ssh's.
    """
    m = re.fullmatch(r"https?://(?:[^@/]+@)?([^:/]+)/(.+?)(?:\.git)?/?", url)
    return f"git@{m[1]}:{m[2]}.git" if m else url


def write_sandbox(directory: Path, names: list[str]) -> Path | None:
    """Have bwrap-cwd let the packages write their ~/.config/NAME when run in ``directory`` or below.

    This only adds lines to .bwrap-cwd, as I may have written others.  bwrap can
    not bind what does not exist, so each line looks when it is run.  Returns the
    file, if it changed.
    """
    file = directory / ".bwrap-cwd"
    old = file.read_text() if file.exists() else ""
    dirs = [f"~/.config/{shlex.quote(n)}" for n in names]
    lines = [f"if [[ -d {d} ]]; then BWRAP_RW+=( {d} ); fi  # per dev" for d in dirs]
    if not (new := [line for line in lines if line not in old.splitlines()]):
        return None
    file.write_text(old + ("\n" if old and not old.endswith("\n") else "") + "\n".join(new) + "\n")
    return file


def write_myrepos(directory: Path, clones: dict[str, str]) -> Path | None:
    """List the clones, as directory name to URL, in the .mrconfig that mr reads in ``directory`` or below.

    This only adds sections, as I may have written or changed others.  Returns
    the file, if it changed.
    """
    file = directory / ".mrconfig"
    old = file.read_text() if file.exists() else ""
    have = {line.strip()[1:-1].strip().rstrip("/") for line in old.splitlines() if re.fullmatch(r"\[.*\]\s*", line)}
    new = [f"[{name}]\ncheckout = git clone {_quote(url)} {_quote(name)}\n"
           for name, url in clones.items() if name not in have]
    if not new:
        return None
    gap = "" if not old else "\n" if old.endswith("\n") else "\n\n"
    file.write_text(old + gap + "\n".join(new))
    return file


def _quote(word: str) -> str:
    """As `mr register` does, always quoted."""
    return "'" + word.replace("'", "'\\''") + "'"


def since_release(path: Path) -> str:
    """How far the clone's branch is from its last tag."""
    try:
        tag = git(path, "describe", "--tags", "--abbrev=0").strip()
    except (OSError, RuntimeError):
        return "never tagged"
    n = int(git(path, "rev-list", "--count", f"{tag}..HEAD"))
    return f"{n} commits since {tag}" if n else f"released as {tag}"
