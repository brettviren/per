"""The mise backend: per writes this host's tools to mise's conf.d/per.toml.

mise's own config.toml is left to ad hoc `mise use -g`.  That command edits
per.toml instead when the tool is already there, so the file carries a digest of
what per wrote, and per will not overwrite such an edit unless told to.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tomllib
from pathlib import Path

from per.config import Package

HEADER = """\
# Written by per from its manifest; do not edit or share between accounts.
# digest: {digest}

"""


class MiseError(RuntimeError):
    pass


def config_dir() -> Path:
    if p := os.environ.get("MISE_CONFIG_DIR"):
        return Path(p)
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "mise"


def tools_file() -> Path:
    return config_dir() / "conf.d" / "per.toml"


def _value(v) -> str:
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{_key(k)} = {_value(x)}" for k, x in v.items()) + " }"
    if isinstance(v, list):
        return "[" + ", ".join(map(_value, v)) + "]"
    if isinstance(v, (str, bool, int, float)):
        return json.dumps(v, ensure_ascii=False)
    raise MiseError(f"cannot write {v!r} to a mise config")


def _key(k: str) -> str:
    return k if re.fullmatch(r"[A-Za-z0-9_-]+", k) else json.dumps(k, ensure_ascii=False)


def wanted(pkgs: list[Package]) -> dict:
    return {p.spec: {"version": p.version, **p.options} if p.options else p.version
            for p in sorted(pkgs, key=lambda p: p.spec)}


def render(tools: dict) -> str:
    body = "[tools]\n" + "".join(f"{_key(k)} = {_value(v)}\n" for k, v in tools.items())
    return HEADER.format(digest=hashlib.sha256(body.encode()).hexdigest()) + body


def _tools(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text()).get("tools", {})
    except FileNotFoundError:
        return {}
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise MiseError(f"{path}: {e}") from None


def _edited(text: str) -> bool:
    """Whether something other than per changed the file since per wrote it."""
    head, sep, body = text.partition("[tools]\n")
    return hashlib.sha256((sep + body).encode()).hexdigest() not in head


def pending(pkgs: list[Package]) -> str | None:
    """What stands between per.toml and the manifest, if anything."""
    path = tools_file()
    if not path.exists():
        return f"{path} is not written yet" if pkgs else None
    if _tools(path) == wanted(pkgs):
        return None
    return f"{path} " + ("was edited by hand or by `mise use -g`" if _edited(path.read_text()) else "is out of date")


def adhoc() -> dict:
    """The tools in mise's own global files."""
    return _tools(config_dir() / "config.toml") | _tools(config_dir() / "config.local.toml")


def write(pkgs: list[Package], force: bool = False, dry_run: bool = False) -> bool:
    """Bring per.toml up to date.  Returns whether it needed that."""
    path, tools = tools_file(), wanted(pkgs)
    old = path.read_text() if path.exists() else None
    text = render(tools)
    if old == text or (old is None and not tools):
        return False
    if old is not None and _edited(old) and not force:
        have = _tools(path)
        if have != tools:
            diff = [f"  {k}: {have.get(k, 'none')} there, {tools.get(k, 'none')} in the manifest"
                    for k in sorted({*have, *tools}) if have.get(k) != tools.get(k)]
            raise MiseError("\n".join([
                f"{path} was edited since per wrote it, perhaps by `mise use -g`:", *diff,
                "Put what you want to keep in the manifest, then use --force to overwrite the file."]))
    if not dry_run:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(".per.toml.tmp")  # mise only reads *.toml here
        tmp.write_text(text)
        tmp.replace(path)
    return True


def elsewhere(pkgs: list[Package]) -> tuple[list[str], list[str]]:
    """Tools in mise's own global files: those per has too, and those it has not."""
    names = set(adhoc())
    ours = {p.spec for p in pkgs}
    return sorted(names & ours), sorted(names - ours)


# -C /: a mise.toml in the current directory must not change the versions
def install_command(pkgs: list[Package]) -> list[str]:
    return ["mise", "-C", "/", "install", *(p.spec for p in pkgs)]


def upgrade_command(pkgs: list[Package]) -> list[str]:
    return ["mise", "-C", "/", "upgrade", *(p.spec for p in pkgs)]
