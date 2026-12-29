"""The uv backend: Python tools."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

from per.config import SUBDIRECTORY, Package, split_git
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
        return [*cmd, "--editable", str(pkg.project(clone.path)) + (f"[{','.join(pkg.extras)}]" if pkg.extras else "")]
    return [*cmd, pkg.spec]


def upgrade_command(pkg: Package) -> list[str]:
    return ["uv", "tool", "upgrade", pkg.name]


# ---- what is installed -------------------------------------------------------


def norm(name: str) -> str:
    """A Python project name as uv spells it."""
    return re.sub(r"[-_.]+", "-", name).lower()


@dataclass(frozen=True)
class Tool:
    """An installed tool, from the receipt uv keeps."""

    name: str
    env: Path
    path: Path | None = None  # a local source, editable or not
    git: tuple[str, str | None] | None = None
    specifier: str = ""
    extras: frozenset[str] = frozenset()
    with_: frozenset[str] = field(default_factory=frozenset)  # names, or urls for git
    python: str | None = None
    broken: str | None = None
    commands: tuple[Path, ...] = ()  # the links uv made
    subdirectory: str | None = None  # of the git repository

    @property
    def source(self) -> str:
        if self.path:
            return str(self.path)
        if self.git:
            return _described(*self.git, self.subdirectory)
        return "PyPI" + self.specifier

    def commit(self) -> str | None:
        """The commit a git tool was built from."""
        for f in self.env.glob("lib/python*/site-packages/*.dist-info/direct_url.json"):
            if norm(f.parent.name.removesuffix(".dist-info").rsplit("-", 1)[0]) == self.name:
                return json.loads(f.read_text()).get("vcs_info", {}).get("commit_id")
        return None


def tools_dir() -> Path:
    if p := os.environ.get("UV_TOOL_DIR"):
        return Path(p)
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "uv" / "tools"


def _described(url: str, rev: str | None, subdirectory: str | None) -> str:
    return url + (f"@{rev}" if rev else "") + (f"{SUBDIRECTORY}{subdirectory}" if subdirectory else "")


def _git(url: str) -> tuple[str, str | None, str | None]:
    """The repository, revision and subdirectory of a git url in a receipt."""
    base, _, query = url.partition("?")

    def value(keys: str) -> str | None:
        m = re.search(rf"(?:^|&)(?:{keys})=([^&]+)", query)
        return unquote(m[1]) if m else None

    return base, value("rev|tag|branch"), value("subdirectory")


def _tool(env: Path) -> Tool:
    name = env.name
    try:
        t = tomllib.loads((env / "uv-receipt.toml").read_text())["tool"]
        first, *rest = t["requirements"]
    except FileNotFoundError:
        return Tool(name, env, broken="no uv receipt")
    except (OSError, KeyError, ValueError) as e:
        return Tool(name, env, broken=f"bad uv receipt: {e}")
    path = first.get("editable") or first.get("directory") or first.get("path")
    broken = None
    if path and not Path(path).exists():
        broken = f"its source {path} is gone"
    elif not (env / "bin" / "python").exists():
        broken = "its Python is gone"
    *git, subdirectory = _git(first["git"]) if "git" in first else (None,)
    return Tool(name, env, Path(path) if path else None, tuple(git) or None,
                first.get("specifier", ""), frozenset(map(norm, first.get("extras", []))),
                frozenset(same_repo(_git(w["git"])[0]) if "git" in w else w["name"] for w in rest),
                t.get("python"), broken,
                tuple(Path(e["install-path"]) for e in t.get("entrypoints", []) if "install-path" in e), subdirectory)


def installed() -> dict[str, Tool]:
    try:
        return {e.name: _tool(e) for e in sorted(tools_dir().iterdir()) if e.is_dir() and not e.name.startswith(".")}
    except FileNotFoundError:
        return {}


def same_repo(url: str) -> str:
    """A form of a git url that is equal for equal repositories."""
    url = url.removeprefix("git+").rstrip("/").removesuffix(".git")
    if m := re.fullmatch(r"(?:ssh://)?(?:[^@/]+@)?([^:/]+)[:/](?!/)(.+)", url):  # ssh, as in a clone's remote
        url = f"https://{m[1]}/{m[2]}"
    return url.lower()


def _same_dir(a: Path, b: Path) -> bool:
    return a.exists() and b.exists() and a.samefile(b)


def other_name(pkg: Package, tools: dict[str, Tool]) -> str | None:
    """The name uv has the package under, if that is not the manifest's."""
    if norm(pkg.name) in tools:
        return None
    for t in tools.values():
        if (pkg.git and t.git and same_repo(t.git[0]) == same_repo(pkg.git[0]) and t.subdirectory == pkg.subdirectory
                or t.path and pkg.dev and _same_dir(t.path, pkg.project(pkg.dev))):
            return t.name
    return None


def rename_advice(pkg: Package, name: str) -> str:
    return f"the project is really named {name}; in the manifest, call it that, with repo = \"{pkg.dev.name if pkg.dev else pkg.name}\""


def mismatch(tool: Tool, pkg: Package, clone: Clone | None) -> str | None:
    """How a tool differs from what ``per install`` would make it."""
    if clone:
        if not tool.path or not _same_dir(tool.path, pkg.project(clone.path)):
            return f"from {tool.source}, but should use the dev clone {clone}"
    elif pkg.git:
        url, rev = pkg.git
        have = tool.git
        if not have or same_repo(have[0]) != same_repo(url) or have[1] != rev or tool.subdirectory != pkg.subdirectory:
            return f"from {tool.source}, but should be from {_described(url, rev, pkg.subdirectory)}"
    elif tool.path or tool.git:
        return f"from {tool.source}, but should be {pkg.spec}"

    diffs = []
    in_spec = re.match(r"[^\[@]+\[([^\]]*)\]", pkg.spec)  # a literal "beets[discogs]"
    extras = {norm(e.strip()) for e in in_spec[1].split(",")} if in_spec else set(map(norm, pkg.extras))
    if tool.extras != extras:
        diffs.append(f"extras {sorted(tool.extras)}, not {sorted(extras)}")
    with_ = {same_repo(split[0]) if (split := _with_git(w)) else norm(re.split(r"[\[<>=!~; ]", w)[0])
             for w in pkg.with_}
    if tool.with_ != with_:
        diffs.append(f"with {sorted(tool.with_)}, not {sorted(with_)}")
    if pkg.python and tool.python != pkg.python:
        diffs.append(f"Python {tool.python or 'default'}, not {pkg.python}")
    return "; ".join(diffs) or None


def _with_git(requirement: str) -> tuple[str, str | None] | None:
    m = re.search(r"git\+\S+", requirement)
    return split_git(m[0]) if m else None


def remote_commits(url: str, rev: str | None) -> list[str]:
    """The commits ``rev``, or else the default branch, names in a repository."""
    refs = [f"refs/tags/{rev}^{{}}", f"refs/tags/{rev}", f"refs/heads/{rev}"] if rev else ["HEAD"]
    r = subprocess.run(["git", "ls-remote", url, *refs], capture_output=True, text=True, timeout=30,
                       stdin=subprocess.DEVNULL,
                       env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_SSH_COMMAND": os.environ.get("GIT_SSH_COMMAND", "ssh -o BatchMode=yes")})
    if r.returncode:
        raise RuntimeError((r.stderr.strip().splitlines() or ["git ls-remote failed"])[-1])
    return [line.split()[0] for line in r.stdout.splitlines()]


def outdated(pkg: Package, tool: Tool) -> str | None:
    """Whether a git tool is behind its source.  May raise RuntimeError."""
    url, rev = pkg.git
    have = tool.commit()
    if have is None:
        raise RuntimeError("cannot tell which commit is installed")
    if rev and re.fullmatch(r"[0-9a-f]{7,40}", rev) and have.startswith(rev):
        return None
    try:
        there = remote_commits(url, rev)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"timed out asking {url}") from None
    if not there:
        raise RuntimeError(f"no {rev or 'HEAD'} in {url}")
    return None if have in there else f"{have[:9]}, but {rev or 'the default branch'} is at {there[0][:9]}"


def outdated_pypi() -> dict[str, str]:
    """uv's own list.  Only right for PyPI tools: it also looks up git tools there by name."""
    r = subprocess.run(["uv", "tool", "list", "--outdated"], capture_output=True, text=True, timeout=120)
    if r.returncode:
        raise RuntimeError((r.stderr.strip().splitlines() or ["uv failed"])[-1])
    found = re.findall(r"^(\S+) v(\S+) .*?\[latest: ([^\]]+)\]", r.stdout, re.M)
    return {name: f"{have}, but {latest} is out" for name, have, latest in found}
