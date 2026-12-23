"""Comparing this account with the manifest."""

from __future__ import annotations

import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from per import dev, mise, repo, uv
from per.config import Manifest, Package, Resolved


@dataclass(frozen=True)
class Issue:
    kind: str
    name: str
    text: str


def nags(pkgs: list[Package], clones: dict[str, dev.Clone], days: int) -> list[Issue]:
    """Dev clones left alone for ``days``: work to finish, or clones to remove."""
    out = []
    for p in pkgs:
        c = clones.get(p.name)
        if c is None or (c.idle_days < days and not c.problem):
            continue
        if c.problem:
            out.append(Issue("stale clone", p.name, str(c)))
        elif c.in_use:
            todo = " and ".join((["commit"] if c.modified else []) + ["push"])
            out.append(Issue("stale clone", p.name, f"{c}: {todo} it ({dev.since_release(c.path)})"))
        elif p.backend == "git":
            continue  # a checkout is meant to stay
        elif c.leftovers:
            out.append(Issue("unused clone", p.name, f"{c.path} (idle {c.idle_days}d) still has {c.leftovers}"))
        else:
            out.append(Issue("unused clone", p.name,
                             f"{c.path} (idle {c.idle_days}d) is all pushed ({dev.since_release(c.path)})"))
    return out


def check_uv(pkgs: list[Package], clones: dict[str, dev.Clone], tools: dict[str, uv.Tool],
             offline: bool) -> list[Issue]:
    out, current = [], []
    for p in pkgs:
        tool, clone = tools.get(uv.norm(p.name)), clones.get(p.name)
        clone = clone if clone and clone.in_use else None
        if other := uv.other_name(p, tools):
            out.append(Issue("misnamed", p.name, uv.rename_advice(p, other)))
        elif not tool:
            out.append(Issue("missing", p.name, p.spec))
        elif tool.broken:
            out.append(Issue("broken", p.name, tool.broken))
        elif diff := uv.mismatch(tool, p, clone):
            out.append(Issue("differs", p.name, diff))
        elif not clone:
            current.append((p, tool))
    if offline:
        return out

    def behind(pt) -> Issue | None:
        try:
            text = uv.outdated(*pt)
        except (OSError, RuntimeError) as e:
            return Issue("unknown", pt[0].name, str(e))
        return Issue("outdated", pt[0].name, text) if text else None

    from_git = [pt for pt in current if pt[0].git]
    with ThreadPoolExecutor(8) as pool:
        out += filter(None, pool.map(behind, from_git))
    if pypi := [p for p, _ in current if not p.git]:
        try:
            late = uv.outdated_pypi()
            out += [Issue("outdated", p.name, late[uv.norm(p.name)]) for p in pypi if uv.norm(p.name) in late]
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as e:
            out.append(Issue("unknown", "uv", str(e)))
    return out


def check_repos(pkgs: list[Package], clones: dict[str, dev.Clone], offline: bool) -> list[Issue]:
    """The git and build packages."""

    def one(p: Package) -> Issue | None:
        clone = clones.get(p.name)
        try:
            if p.backend == "git":
                found = repo.check_git(p, offline)
            else:
                found = repo.check_build(p, clone if clone and clone.in_use else None, offline)
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as e:
            return Issue("unknown", p.name, str(e))
        return Issue(found[0], p.name, found[1]) if found else None

    with ThreadPoolExecutor(8) as pool:
        return [i for i in pool.map(one, pkgs) if i]


def mise_json(*args: str) -> dict:
    r = subprocess.run(["mise", "-C", "/", *args, "--json"], capture_output=True, text=True, timeout=120)
    if r.returncode:
        raise RuntimeError((r.stderr.strip().splitlines() or ["mise failed"])[0])
    return json.loads(r.stdout or "{}")


def check_mise(pkgs: list[Package], offline: bool) -> list[Issue]:
    try:
        if todo := mise.pending(pkgs):
            return [Issue("mise", "per.toml", todo)]  # until then mise cannot say more
        out = []
        both, _ = mise.elsewhere(pkgs)
        if both:
            out.append(Issue("mise", "config.toml", f"also sets, and wins for: {', '.join(both)}"))
        if not pkgs:
            return out
        have = mise_json("ls")
        gone = [p for p in pkgs if not any(v.get("active") and v.get("installed") for v in have.get(p.spec, []))]
        out += [Issue("missing", p.name, f"mise {p.spec}@{p.version}") for p in gone]
        if not offline:
            late = mise_json("outdated")
            out += [Issue("outdated", p.name, f"{late[p.spec].get('current')}, but {late[p.spec].get('latest')} is out")
                    for p in pkgs if p.spec in late and p not in gone]
        return out
    except (OSError, RuntimeError, ValueError, mise.MiseError, subprocess.TimeoutExpired) as e:
        return [Issue("unknown", "mise", str(e))]


def cargo_installed() -> dict[str, str]:
    """What cargo installed, each with where from, such as ``path+file:///src``."""
    home = Path(os.environ.get("CARGO_HOME") or Path.home() / ".cargo")
    try:
        keys = json.loads((home / ".crates2.json").read_text())["installs"]
        return {k.split()[0]: k.split("(", 1)[1].rstrip(")") for k in sorted(keys)}
    except (OSError, ValueError, KeyError, IndexError):
        return {}


def untracked(m: Manifest, res: Resolved, tools: dict[str, uv.Tool], skip: set[str] = frozenset()) -> tuple[list[Issue], dict[str, list[str]]]:
    """Installed things the manifest does not give this host: known ones, and by installer the rest.

    ``skip`` holds those already dealt with, as uv:NAME and so on.
    """
    in_uv = {uv.norm(n): n for n, p in m.packages.items() if p.backend == "uv"}
    in_mise = {p.spec: n for n, p in m.packages.items() if p.backend == "mise"}
    ends = {n.rsplit("/", 1)[-1] for n in m.packages}
    extra, unknown = [], {"uv": [], "mise": [], "cargo": []}
    for name, tool in tools.items():
        if f"uv:{name}" in skip:
            continue
        if name in in_uv:
            if in_uv[name] not in res.packages:
                extra.append(Issue("extra", in_uv[name], "installed by uv, but not meant for this host"))
        elif name in ends:
            extra.append(Issue("extra", name, "installed by uv, but the manifest gets it another way"))
        else:
            unknown["uv"].append(name + (" (broken)" if tool.broken else ""))
    try:
        for name in sorted(mise.adhoc()):
            if name not in in_mise:
                unknown["mise"].append(name)
            elif in_mise[name] not in res.packages:
                extra.append(Issue("extra", in_mise[name], "in mise's own config, but not meant for this host"))
    except mise.MiseError as e:
        extra.append(Issue("unknown", "mise", str(e)))
    built = {n for n, p in m.packages.items() if p.backend == "build"}
    for name in cargo_installed():
        if name in built and name in res.packages or {f"cargo:{name}", f"build:{name}"} & skip:
            continue
        if name in ends:
            extra.append(Issue("extra", name, "installed by cargo, but the manifest gets it another way"))
        else:
            unknown["cargo"].append(name)
    return extra, {k: v for k, v in unknown.items() if v}
