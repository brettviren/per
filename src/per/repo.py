"""The git backend (plain checkouts) and the build backend (forks to compile).

A git package is a checkout at a path of its own, such as ~/scripts.  per makes
it and fast-forwards it, and never commits, merges or pushes.

A build package is built in its dev clone while that has work, like any other
package.  Otherwise it is built in a checkout of per's own, in ~/.cache/per/src,
as a clone in ~/dev would claim I am working on it.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import quote

import click

from per import dev, uv
from per.config import Package

git = dev.git  # raises RuntimeError


class RepoError(RuntimeError):
    pass


def _say(cmd: list[str], cwd: Path | None = None) -> None:
    click.echo("$ " + (f"cd {shlex.quote(str(cwd))} && " if cwd else "") + shlex.join(cmd))


def _do(cmd: list[str], cwd: Path | None = None) -> None:
    """Run a command that changes something, showing it and its output."""
    _say(cmd, cwd)
    try:
        code = subprocess.run(cmd, cwd=cwd).returncode
    except OSError as e:
        raise RepoError(str(e)) from None
    if code:
        raise RepoError(f"{cmd[0]} failed ({code})")


def _origin(path: Path) -> str:
    try:
        return git(path, "remote", "get-url", "origin").strip()
    except RuntimeError:
        return "no origin"


def _has(path: Path, commit: str) -> bool:
    """Whether HEAD includes a commit."""
    try:
        git(path, "merge-base", "--is-ancestor", commit, "HEAD")
        return True
    except RuntimeError:
        return False


# ---- git ---------------------------------------------------------------------


def misplaced(pkg: Package) -> str | None:
    """Why the package's path cannot be its checkout, if it cannot."""
    if not (pkg.path / ".git").exists():
        return f"{pkg.path} exists but is no git checkout"
    if uv.same_repo(have := _origin(pkg.path)) != uv.same_repo(pkg.git[0]):
        return f"{pkg.path} is from {have}, but should be from {pkg.git[0]}"
    return None


def _follows(pkg: Package) -> str | None:
    """The tag, or the branch at origin, that the checkout is to follow."""
    if pkg.git[1]:
        return pkg.git[1]
    try:
        return git(pkg.path, "rev-parse", "--abbrev-ref", "@{upstream}").strip().partition("/")[2]
    except RuntimeError:
        raise RepoError("its branch follows none at origin") from None


def sync_git(pkg: Package, upgrade: bool, dry_run: bool) -> None:
    """Make the checkout; with ``upgrade``, also fast-forward it."""
    url, tag = pkg.git
    if not pkg.path.exists():
        cmd = ["git", "clone", *(["--branch", tag] if tag else []), url, str(pkg.path)]
        return _say(cmd) if dry_run else _do(cmd)
    if why := misplaced(pkg):
        raise RepoError(why)
    if not upgrade:
        click.echo(f"{pkg.name}: {pkg.path} is there")
        return
    rev = _follows(pkg)
    if (c := dev.look_at(pkg.path)).modified or c.problem:
        raise RepoError(f"{c}: not updated")
    fetch = ["git", "fetch", "--tags", "origin"]
    move = ["git", "checkout", "--detach", f"refs/tags/{rev}"] if tag else ["git", "merge", "--ff-only", "@{upstream}"]
    if dry_run:
        _say(fetch, pkg.path)
        _say(move, pkg.path)
        return
    _do(fetch, pkg.path)
    if tag:
        if c.unpushed:
            raise RepoError(f"{c}: not moved to {tag}")
    elif not _has(pkg.path, "@{upstream}") and c.unpushed:
        raise RepoError(f"{pkg.path} and origin both have new commits; `clones sync` or merge by hand")
    _do(move, pkg.path)


def check_git(pkg: Package, offline: bool) -> tuple[str, str] | None:
    """The kind and text of what is wrong with a checkout."""
    if not pkg.path.exists():
        return "missing", f"{pkg.git[0]} at {pkg.path}"
    if why := misplaced(pkg):
        return "differs", why
    if offline:
        return None
    rev = _follows(pkg)
    there = uv.remote_commits(pkg.git[0], rev)
    if not there:
        raise RepoError(f"no {rev} in {pkg.git[0]}")
    if pkg.git[1]:
        ok = git(pkg.path, "rev-parse", "HEAD").strip() in there
    else:
        ok = any(_has(pkg.path, c) for c in there)
    return None if ok else ("outdated", f"{pkg.path} does not have {rev} at {there[0][:9]}")


# ---- build -------------------------------------------------------------------


def home(var: str, default: str) -> Path:
    return Path(os.environ.get(var) or Path.home() / default) / "per"


def checkouts() -> Path:
    return home("XDG_CACHE_HOME", ".cache") / "src"


def records() -> Path:
    return home("XDG_STATE_HOME", ".local/state") / "built"


def checkout(pkg: Package) -> Path:
    """per's own checkout for building a package."""
    return checkouts() / quote(pkg.name, safe="")


def _record_file(name: str) -> Path:
    return records() / (quote(name, safe="") + ".json")


def read_record(name: str) -> dict:
    """What per last built for a package; empty if nothing."""
    try:
        return json.loads(_record_file(name).read_text())
    except (OSError, ValueError):
        return {}


def _plan(pkg: Package, clone: dev.Clone | None) -> dict:
    """The part of the record known before looking at any commit."""
    return {"source": str(clone.path) if clone else pkg.git[0], "tag": None if clone else pkg.git[1], "build": pkg.build}


def _content(path: Path) -> dict:
    """What a source tree holds: its commit, and a digest of changes to it."""
    diff = git(path, "diff", "HEAD", "--binary")
    return {"commit": git(path, "rev-parse", "HEAD").strip(),
            "changes": hashlib.sha256(diff.encode()).hexdigest() if diff else None}


def program(pkg: Package) -> str | None:
    """Where the program a package builds is installed."""
    dirs = [os.environ.get("PATH", ""), *(str(Path.home() / d) for d in (".cargo/bin", ".local/bin", "bin"))]
    return shutil.which(pkg.bin or pkg.name, path=os.pathsep.join(dirs))


def _fetch(pkg: Package, path: Path, dry_run: bool) -> None:
    """Bring per's own checkout to the newest commit of what it follows."""
    url, tag = pkg.git
    new = not (path / ".git").exists()
    if dry_run:
        return _say(["git", "clone", url, str(path)]) if new else _say(["git", "fetch", "--tags", "origin"], path)
    if new:
        path.parent.mkdir(parents=True, exist_ok=True)
        _do(["git", "clone", url, str(path)])
    else:
        git(path, "remote", "set-url", "origin", url)
        _do(["git", "fetch", "--tags", "--force", "--prune", "origin"], path)
    if pkg.upstream:  # so that a build can tell its own commits from upstream's
        names = git(path, "remote").split()
        git(path, "remote", *(["set-url"] if "upstream" in names else ["add"]), "upstream", pkg.upstream)
        _do(["git", "fetch", "--no-tags", "upstream"], path)
        git(path, "remote", "set-head", "upstream", "--auto")
    git(path, "remote", "set-head", "origin", "--auto")
    # nobody works here, so what a build left behind can go
    _do(["git", "checkout", "--quiet", "--force", "--detach", f"refs/tags/{tag}" if tag else "origin/HEAD"], path)
    if (path / ".gitmodules").exists():
        _do(["git", "submodule", "update", "--init", "--recursive"], path)


def sync_build(pkg: Package, clone: dev.Clone | None, upgrade: bool, force: bool, dry_run: bool) -> None:
    """Build and install a package, unless what is there will do."""
    had, plan = read_record(pkg.name), _plan(pkg, clone)
    same = not force and program(pkg) and all(had.get(k) == v for k, v in plan.items())
    if clone:
        path = clone.path
    else:
        if same and not upgrade:
            click.echo(f"{pkg.name}: already built from {pkg.git[0]}")
            return
        path = checkout(pkg)
        _fetch(pkg, path, dry_run)
    cmd = ["sh", "-c", pkg.build]
    if dry_run:
        return _say(cmd, path)
    now = plan | _content(path)
    if same and all(had.get(k) == v for k, v in now.items()):
        click.echo(f"{pkg.name}: already built at {now['commit'][:9]}")
        return
    _do(cmd, path)
    file = _record_file(pkg.name)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(now | {"time": int(time.time()), "program": program(pkg)}, indent=1) + "\n")
    if not program(pkg):
        raise RepoError(f"built, but there is no program {pkg.bin or pkg.name}; "
                        f"if it has another name, set bin in [package.{pkg.name}]")


def check_build(pkg: Package, clone: dev.Clone | None, offline: bool) -> tuple[str, str] | None:
    had, plan = read_record(pkg.name), _plan(pkg, clone)
    if not program(pkg):
        return "missing", f"to build from {plan['source']}"
    if not had:
        return "differs", f"{program(pkg)} was not built by per"
    if had.get("source") != plan["source"] or had.get("tag") != plan["tag"]:
        return "differs", f"built from {had.get('source')}, but should be from {clone or plan['source']}"
    if had.get("build") != plan["build"]:
        return "differs", f"built with {had.get('build')!r}, not {plan['build']!r}"
    if clone:
        same = all(had.get(k) == v for k, v in _content(clone.path).items())
        return None if same else ("differs", f"{clone} has changed since it was built")
    if offline:
        return None
    there = uv.remote_commits(*pkg.git)
    if not there:
        raise RepoError(f"no {pkg.git[1] or 'HEAD'} in {pkg.git[0]}")
    if had.get("commit") in there:
        return None
    return "outdated", f"{had.get('commit', '')[:9]}, but {pkg.git[1] or 'the default branch'} is at {there[0][:9]}"
