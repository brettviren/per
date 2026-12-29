"""Adding packages to the manifest, keeping its comments and layout."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import tomlkit

from per import dev, mise, status, uv
from per.config import SUBDIRECTORY, ConfigError, Manifest, package_name


@dataclass
class Found:
    """A package as the manifest should say it."""

    ref: str  # what goes in the set
    table: dict = field(default_factory=dict)  # its [package] table, if it needs one

    @property
    def name(self) -> str:
        return package_name(self.ref)


def _git_ref(m: Manifest, name: str, url: str, rev: str | None, subdirectory: str | None) -> Found:
    """Use a source whose template gives this url, or else the url itself."""
    repo = url.rstrip("/").removesuffix(".git").replace(":", "/").rsplit("/", 1)[-1]
    table = {"tag": rev} if rev else {}
    fragment = f"{SUBDIRECTORY}{subdirectory}" if subdirectory else ""
    for s in m.sources.values():
        if s.backend == "uv" and s.url and uv.same_repo(s.url.format(name=name, repo=repo)) == uv.same_repo(url):
            return Found(f"{s.name}:{name}{fragment}", ({"repo": repo} if repo != name else {}) | table)
    return Found(name, {"requirement": f"git+{url}{fragment}"} | table)


def find(m: Manifest, name: str) -> Found:
    """How NAME is installed here, or SOURCE:NAME as given."""
    src, colon, rest = name.partition(":")
    if colon and src in m.sources:
        if not rest:
            raise ConfigError(f"{name}: no package name")
        found = Found(name)
        if src == "mise" and isinstance(v := mise.adhoc().get(rest), (str, dict)):
            found.table = _mise_table(v)
        return found

    if tool := uv.installed().get(uv.norm(name)):
        if tool.path:
            try:
                url = dev.git(tool.path, "remote", "get-url", "origin").strip()
                subdirectory = dev.git(tool.path, "rev-parse", "--show-prefix").strip().strip("/")
            except (OSError, RuntimeError) as e:
                raise ConfigError(f"{name}: installed from {tool.path}, which has no origin to install from: {e}") from None
            if not url.startswith(("https://", "http://")):
                url = _https(url)
            found = _git_ref(m, tool.name, url.removesuffix(".git"), None, subdirectory)
        elif tool.git:
            found = _git_ref(m, tool.name, *tool.git, tool.subdirectory)
        else:
            extras = f"[{','.join(sorted(tool.extras))}]" if tool.extras else ""
            literal = f"{tool.name}{extras}{tool.specifier}"
            found = Found(f"pypi:{name}") if literal == tool.name else Found(tool.name, {"requirement": literal})
        if tool.extras and (tool.path or tool.git):
            found.table["extras"] = sorted(tool.extras)
        if tool.with_:
            found.table["with"] = sorted(f"git+{w}" if "://" in w else w for w in tool.with_)
        if tool.python:
            found.table["python"] = tool.python
        return found
    if isinstance(v := mise.adhoc().get(name), (str, dict)):
        return Found(f"mise:{name}", _mise_table(v))
    if (where := status.cargo_installed().get(name)) is not None:
        return _from_cargo(m, name, where)
    raise ConfigError(f"{name}: neither uv, cargo nor mise's own config has it; give SOURCE:{name} to add it anyway")


def _from_cargo(m: Manifest, name: str, where: str) -> Found:
    if where.startswith("registry+"):
        raise ConfigError(f"{name}: cargo got it from crates.io; to have mise do that, adopt mise:cargo:{name}")
    path = Path(where.removeprefix("path+file://"))
    try:
        url = dev.git(path if path.exists() else path.parent, "remote", "get-url", "origin").strip()
    except (OSError, RuntimeError) as e:
        raise ConfigError(f"{name}: cannot tell where {path} is from: {e}") from None
    repo = url.rstrip("/").removesuffix(".git").replace(":", "/").rsplit("/", 1)[-1]
    for s in m.sources.values():
        if s.backend == "build" and uv.same_repo(s.url.format(name=name, repo=repo)) == uv.same_repo(url):
            return Found(f"{s.name}:{name}", {"repo": repo} if repo != name else {})
    raise ConfigError(f"{name}: built from {url}, which is of no build source in the manifest")


def _https(url: str) -> str:
    """The https form of an ssh remote, as other accounts may have no key."""
    host, _, path = url.removeprefix("ssh://").rpartition("@")[2].replace(":", "/", 1).partition("/")
    if "." not in host or not path:
        raise ConfigError(f"cannot make a public url of {url}")
    return f"https://{host}/{path}"


def _mise_table(v: str | dict) -> dict:
    if isinstance(v, str):
        return {} if v == "latest" else {"version": v}
    options = {k: x for k, x in v.items() if k != "version"}
    version = v.get("version", "latest")
    return ({} if version == "latest" else {"version": version}) | ({"options": options} if options else {})


def add(m: Manifest, text: str, found: Found, set_name: str) -> str:
    """The manifest's text with the package added to a set."""
    doc = tomlkit.parse(text)
    sets = doc.get("sets", {})
    if set_name not in sets:
        raise ConfigError(f"no set {set_name!r}; there are {', '.join(sets) or 'none'}")
    if found.name in m.packages:
        raise ConfigError(f"{found.name} is already in the manifest (see per why {found.name})")
    items = sets[set_name]
    if isinstance(items, dict):  # [sets.NAME], with members among other keys
        items = items.setdefault("members", tomlkit.array())
    if "\n" in items.as_string():
        items.add_line(found.ref, indent="    ")
    else:
        items.append(found.ref)
    if found.table:
        table = tomlkit.table()
        for k, v in found.table.items():
            if isinstance(v, dict):
                inline = tomlkit.inline_table()
                inline.update(v)
                v = inline
            table.add(k, v)
        if "package" not in doc:
            doc.add("package", tomlkit.table(is_super_table=True))
        doc["package"].add(found.name, table)
    return tomlkit.dumps(doc)
