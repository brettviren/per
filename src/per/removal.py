"""Finding and removing what the manifest no longer wants.

Two things make an installed package unwanted: per installed it here and the
manifest no longer gives it to this host, or a [[remove]] table names it.  per
keeps a ledger, per account, of what it installed.  Anything else is only ever
reported, as somebody else's.

Packages are named by installer, as uv:NAME, mise:TOOL or cargo:CRATE.  What per
built is build:NAME, which also covers per's own checkout of the source.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

from per import mise, repo, status, uv
from per.config import Manifest, Package, Resolved
from per.hosts import Host


def ledger_file() -> Path:
    return repo.home("XDG_STATE_HOME", ".local/state") / "installed.json"


def ledger() -> set[str]:
    try:
        return set(json.loads(ledger_file().read_text()))
    except (OSError, ValueError):
        return set()


def note(add: set[str] = frozenset(), drop: set[str] = frozenset()) -> None:
    """Change the ledger."""
    old = ledger()
    new = (old | set(add)) - set(drop)
    if new == old:
        return
    file = ledger_file()
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp = file.with_suffix(".tmp")
    tmp.write_text(json.dumps(sorted(new), indent=1) + "\n")
    tmp.replace(file)


def key(p: Package) -> str:
    return f"uv:{uv.norm(p.name)}" if p.backend == "uv" else f"{p.backend}:{p.spec if p.backend == 'mise' else p.name}"


@dataclass
class Unwanted:
    key: str
    why: str
    commands: list[list[str]] = field(default_factory=list)
    trees: list[Path] = field(default_factory=list)  # per's own files to delete
    by_hand: str | None = None

    @property
    def kind(self) -> str:
        return self.key.partition(":")[0]

    @property
    def name(self) -> str:
        return self.key.partition(":")[2]


def _built() -> dict[str, list[Path]]:
    """per's files about each package it built, or began to."""
    out: dict[str, list[Path]] = {}
    for d, suffix in ((repo.checkouts(), ""), (repo.records(), ".json")):
        for p in sorted(d.iterdir()) if d.is_dir() else ():
            out.setdefault(unquote(p.name.removesuffix(suffix)), []).append(p)
    return out


def find(m: Manifest, host: Host, res: Resolved, tools: dict[str, uv.Tool]) -> tuple[list[Unwanted], list[status.Issue]]:
    """What to remove here, and trouble with finding out."""
    wanted = {key(p) for p in res.packages.values()}
    wanted |= {f"cargo:{p.name}" for p in res.packages.values() if p.backend == "build"}
    dropped = "per installed it, but the manifest no longer gives it to this host"
    why = {k: dropped for k in ledger() - wanted}
    issues = []
    for k, where in m.removals(host).items():
        if k in wanted:
            issues.append(status.Issue("conflict", k, f"{where} names it, but this host is to have it; kept"))
        else:
            why[k] = where

    out = [Unwanted(k, w, [["uv", "tool", "uninstall", k[3:]]]) for k, w in why.items()
           if k.startswith("uv:") and k[3:] in tools]
    crates = status.cargo_installed()
    out += [Unwanted(k, w, [["cargo", "uninstall", k[6:]]]) for k, w in why.items()
            if k.startswith("cargo:") and k[6:] in crates]
    for name, files in _built().items():
        if f"build:{name}" in wanted:
            continue
        u = Unwanted(f"build:{name}", dropped, trees=files)
        if any(f.suffix == ".json" for f in files):  # it was built, not only begun
            program = repo.read_record(name).get("program")
            if name in crates:
                if f"cargo:{name}" not in why:
                    u.commands.append(["cargo", "uninstall", name])
            elif program and Path(program).exists():
                u.by_hand = program
        out.append(u)
    if ours := [k for k in why if k.startswith("mise:")]:
        try:
            # versions no config asks for; a project may still use the tool
            idle, own = status.mise_json("ls", "--prunable"), mise.adhoc()
            for k in ours:
                if k[5:] in own and why[k] != dropped:
                    issues.append(status.Issue("conflict", k, f"{why[k]} names it, but mise's own config asks for it"))
                elif k[5:] in idle and k[5:] not in own:
                    out.append(Unwanted(k, why[k], [["mise", "-C", "/", "prune", "--yes", "--tools", k[5:]]]))
        except (OSError, RuntimeError, ValueError, mise.MiseError) as e:
            issues.append(status.Issue("unknown", "mise", str(e)))
    return sorted(out, key=lambda u: u.key), issues


def relink(tools: dict[str, uv.Tool], gone: set[str]) -> list[Path]:
    """Restore commands of remaining tools that uv deleted with a tool of the same command."""
    done = []
    for t in tools.values():
        for link in t.commands if t.name not in gone else ():
            target = t.env / "bin" / link.name
            if not os.path.lexists(link) and target.exists():
                link.symlink_to(target)
                done.append(link)
    return done


def delete(path: Path) -> None:
    """Delete one of per's own checkouts or records, and nothing else."""
    if path.parent not in (repo.checkouts(), repo.records()):
        raise RuntimeError(f"{path} is not per's to delete")
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def clashes(tools: dict[str, uv.Tool], unwanted: set[str]) -> list[status.Issue]:
    """Commands that more than one uv tool provides."""
    by: dict[Path, list[str]] = {}
    for t in tools.values():
        for c in t.commands if f"uv:{t.name}" not in unwanted else ():
            by.setdefault(c, []).append(t.name)
    return [status.Issue("clash", c.name, f"this command is in more than one uv tool: {', '.join(names)}")
            for c, names in by.items() if len(names) > 1]
