"""The per manifest: which packages each host should have.

Sources say where packages come from, sets group them, and assignments give
sets to hosts.  See examples/config.toml and docs/design.md.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from per.hosts import Host, Hosts, HostsError
from per.select import Selector

BACKENDS = ("uv", "mise", "git", "build")
TOP_KEYS = {"dev", "nag_days", "sources", "sets", "assign", "exclude", "remove", "package"}
SOURCE_KEYS = {"backend", "url", "dev", "path", "build", "upstream"}
ONLY_FOR = {"extras": "uv", "with": "uv", "python": "uv", "version": "mise", "options": "mise",
            "path": "git", "build": "build", "upstream": "build", "bin": "build"}
PACKAGE_KEYS = {"source", "repo", "dev", "tag", *ONLY_FOR}
ASSIGN_KEYS = {"on", "sets", "packages", "except"}
EXCLUDE_KEYS = {"on", "sets", "packages"}
REMOVE_KEYS = {"on", "packages"}
REMOVE_FROM = ("uv", "mise", "cargo")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Source:
    name: str
    backend: str = "uv"
    url: str | None = None  # template; None means the package name is all the backend needs
    dev: str | bool = True  # clone path template, True for DEV/REPO, False for never
    path: str | None = None  # git: template for where the checkout goes
    build: str | None = None  # build: shell command that builds and installs, run in the source
    upstream: str | None = None  # build: template for the url of what this is a fork of


BUILTIN = {s.name: s for s in (Source("pypi", dev=False), Source("mise", "mise", dev=False))}


@dataclass(frozen=True)
class Package:
    name: str
    backend: str
    source: str  # source name, or the literal requirement
    spec: str  # what the backend installs when there is no dev clone
    dev: Path | None = None  # where a dev clone would be
    extras: tuple[str, ...] = ()
    with_: tuple[str, ...] = ()
    python: str | None = None
    version: str = "latest"  # mise only, like options
    options: dict = field(default_factory=dict)
    git: tuple[str, str | None] | None = None  # repository url and revision, if from git
    path: Path | None = None  # git only
    build: str | None = None  # build only, like upstream and bin
    upstream: str | None = None
    bin: str | None = None  # the program it installs, if not called as the package


@dataclass
class Resolved:
    """What one host should have, and why."""

    packages: dict[str, Package] = field(default_factory=dict)
    why: dict[str, list[str]] = field(default_factory=dict)  # includes packages that were excluded


@dataclass(frozen=True)
class Assign:
    where: str
    on: Selector
    items: tuple[str, ...]
    but: tuple[str, ...] = ()


@dataclass
class Manifest:
    path: Path
    sources: dict[str, Source]
    sets: dict[str, tuple[str, ...]]
    assigns: list[Assign]
    excludes: list[Assign]
    packages: dict[str, Package]
    nag_days: int = 7
    removes: list[Assign] = field(default_factory=list)

    def removals(self, host: Host) -> dict[str, str]:
        """What [[remove]] says to uninstall from a host, as uv:NAME and so on, and where."""
        return {item: f'{r.where} on "{r.on}"' for r in self.removes if r.on.matches(host.name, host.tags)
                for item in r.items}

    def expand(self, items, trail: tuple[str, ...] = ()) -> dict[str, list[tuple[str, ...]]]:
        """Package names in ``items``, each with every chain of sets leading to it."""
        found: dict[str, list[tuple[str, ...]]] = {}
        for item in items:
            if item.startswith("@"):
                if item in trail:
                    raise ConfigError(f"set {item} includes itself: {' > '.join((*trail, item))}")
                if item[1:] not in self.sets:
                    raise ConfigError(f"{trail[-1] if trail else 'manifest'}: no such set {item}")
                for name, trails in self.expand(self.sets[item[1:]], (*trail, item)).items():
                    found.setdefault(name, []).extend(trails)
            else:
                name = item if item in self.packages else package_name(item)
                found.setdefault(name, []).append(trail)
        return found

    def resolve(self, host: Host) -> Resolved:
        res = Resolved()
        for a in self.assigns:
            if not a.on.matches(host.name, host.tags):
                continue
            but = self.expand(a.but)
            for name, trails in self.expand(a.items).items():
                for t in trails:
                    how = " > ".join((f'{a.where} on "{a.on}"', *t))
                    if name in but:
                        how += ", but excepted there"
                    res.why.setdefault(name, []).append(how)
                if name not in but:
                    res.packages[name] = self.packages[name]
        for x in self.excludes:
            if x.on.matches(host.name, host.tags):
                for name in self.expand(x.items):
                    if name in res.why:
                        res.why[name].append(f'excluded by {x.where} on "{x.on}"')
                        res.packages.pop(name, None)
        return res


def package_name(ref: str) -> str:
    """``mine:per`` and ``per`` both name per; ``mise:aqua:x/y`` names aqua:x/y."""
    return ref.partition(":")[2] or ref


def default_path() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "per" / "config.toml"


def _keys(d, allowed: set[str], where: str) -> dict:
    if not isinstance(d, dict):
        raise ConfigError(f"{where}: expected a table")
    if unknown := set(d) - allowed:
        raise ConfigError(f"{where}: unknown keys {sorted(unknown)} (allowed: {', '.join(sorted(allowed))})")
    return d


def _strs(d: dict, key: str, where: str) -> tuple[str, ...]:
    v = d.get(key, [])
    if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
        raise ConfigError(f"{where}: {key} must be a list of strings")
    return tuple(v)


def _str(d: dict, key: str, where: str) -> str | None:
    v = d.get(key)
    if v is not None and not (isinstance(v, str) and v):
        raise ConfigError(f"{where}: {key} must be a non-empty string")
    return v


def _dev(d: dict, default, where: str):
    v = d.get("dev", default)
    if not isinstance(v, bool) and not (isinstance(v, str) and v):
        raise ConfigError(f"{where}: dev must be a path, true or false")
    return v


def _fill(template: str, name: str, repo: str, where: str) -> str:
    try:
        return template.format(name=name, repo=repo)
    except (KeyError, IndexError, ValueError):
        raise ConfigError(f"{where}: bad template {template!r}; only {{name}} and {{repo}} are known") from None


def split_git(url: str) -> tuple[str, str | None]:
    """The repository and the revision of ``git+URL[@REV][#FRAGMENT]``."""
    base = url.removeprefix("git+").partition("#")[0]
    scheme, sep, rest = base.partition("://")
    host, slash, path = rest.partition("/")  # an @ in the host part is a login
    path, _, rev = path.partition("@")
    return f"{scheme}{sep}{host}{slash}{path}", rev or None


def repo_name(url: str) -> str:
    """The directory ``git clone URL`` would make."""
    last = url.split("#")[0].rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    return last.split("@")[0].removesuffix(".git")


def _source(name: str, d) -> Source:
    where = f"[sources.{name}]"
    if name in BUILTIN or ":" in name or name.startswith("@"):
        raise ConfigError(f"{where}: that name is not available")
    _keys(d, SOURCE_KEYS, where)
    backend = _str(d, "backend", where) or "uv"
    if backend not in BACKENDS:
        raise ConfigError(f"{where}: backend must be one of {', '.join(BACKENDS)}")
    for key in ("path", "build", "upstream"):
        if key in d and ONLY_FOR[key] != backend:
            raise ConfigError(f"{where}: {key} is for the {ONLY_FOR[key]} backend, not {backend}")
    if backend in ("git", "build") and "url" not in d:
        raise ConfigError(f"{where}: the {backend} backend needs a url")
    if backend == "git" and "dev" in d:
        raise ConfigError(f"{where}: a git checkout is where its path says; dev is for packages to install")
    return Source(name, backend, _str(d, "url", where), _dev(d, backend != "git", where),
                  _str(d, "path", where), _str(d, "build", where), _str(d, "upstream", where))


def _package(name: str, d, ref_source: str | None, sources: dict[str, Source], dev_root: str) -> Package:
    where = f"[package.{name}]"
    _keys(d, PACKAGE_KEYS, where)
    given = _str(d, "source", where)
    if ref_source and given and given != ref_source:
        raise ConfigError(f"{where}: source is {given!r} but a set says {ref_source}:{name}")
    given = given or ref_source
    if given is None:
        raise ConfigError(f"{where}: no source; give one here or write SOURCE:{name} in a set")

    repo = _str(d, "repo", where) or name
    extras = _strs(d, "extras", where)
    if given in sources:
        src = sources[given]
        url = _fill(src.url, name, repo, where) if src.url else None
        spec = url or name
    else:  # a literal requirement, as in "git+https://..." or "beets[discogs]"
        src = Source(given)
        url = given if "://" in given else None
        spec = given
        if extras and not url:
            raise ConfigError(f"{where}: put the extras in the source, as in {given}[{','.join(extras)}]")
    for key in sorted(set(d) & set(ONLY_FOR)):
        if ONLY_FOR[key] != src.backend:
            raise ConfigError(f"{where}: {key} is for the {ONLY_FOR[key]} backend, not {src.backend}")
    clone_name = repo_name(url) if url else None  # before a tag, which may hold a "/"
    tag = _str(d, "tag", where)
    if tag and src.backend in ("uv", "mise"):  # the others keep url and tag apart
        if not url or src.backend == "mise":
            raise ConfigError(f"{where}: tag needs a git source")
        base, hash_, fragment = url.partition("#")
        if "@" in base.rsplit("/", 1)[-1]:
            raise ConfigError(f"{where}: both tag and the source {given} name a revision")
        spec = url = f"{base}@{tag}{hash_}{fragment}"
    options = d.get("options", {})
    if not isinstance(options, dict) or "version" in options:
        raise ConfigError(f"{where}: options must be a table, without version")
    if extras:
        spec = f"{name}[{','.join(extras)}]" + (f" @ {url}" if url else "")

    dev = _dev(d, src.dev, where)
    if isinstance(dev, str):
        path = Path(_fill(dev, name, repo, where)).expanduser()
    else:
        path = Path(dev_root).expanduser() / clone_name if dev and clone_name and src.backend != "mise" else None
    if src.backend == "git":
        path = None  # it has no dev clone
    of_git, place = None, None
    if src.backend in ("git", "build"):
        of_git = (url.removeprefix("git+"), tag)
    elif url and url.startswith("git+"):
        of_git = split_git(url)

    def either(key: str) -> str | None:
        """A key of the package, or else the source's template for it."""
        if own := _str(d, key, where):
            return own
        given = getattr(src, key)
        return _fill(given, name, repo, where) if given and key != "build" else given

    if src.backend == "git":
        if not (place := either("path")):
            raise ConfigError(f"{where}: needs a path for the checkout, here or in [sources.{given}]")
        place = Path(place).expanduser()
        if not place.is_absolute():
            raise ConfigError(f"{where}: path must be absolute or start with ~")
    if src.backend == "build" and not either("build"):
        raise ConfigError(f"{where}: needs a build command, here or in [sources.{given}]")
    return Package(name, src.backend, given, spec, path, extras, _strs(d, "with", where), _str(d, "python", where),
                   _str(d, "version", where) or "latest", options,
                   of_git, place, either("build"), either("upstream"), _str(d, "bin", where))


def _assigns(data: dict, key: str, allowed: set[str], hosts: Hosts) -> list[Assign]:
    tables = data.get(key, [])
    if not isinstance(tables, list):
        raise ConfigError(f"write [[{key}]], not [{key}]")
    out = []
    for n, d in enumerate(tables, 1):
        where = f"{key} #{n}"
        _keys(d, allowed, where)
        if "on" not in d:
            raise ConfigError(f"{where}: needs on = SELECTOR")
        items = (*("@" + s.removeprefix("@") for s in _strs(d, "sets", where)), *_strs(d, "packages", where))
        if not items:
            raise ConfigError(f"{where}: needs sets or packages")
        out.append(Assign(where, hosts.selector(d["on"], where), items, _strs(d, "except", where)))
    return out


def parse(text: str, path: Path, hosts: Hosts) -> Manifest:
    try:
        data = _keys(tomllib.loads(text), TOP_KEYS, "top level")
        dev_root = _str(data, "dev", "top level") or "~/dev"
        for key in ("sources", "sets", "package"):
            if not isinstance(data.get(key, {}), dict):
                raise ConfigError(f"[{key}] must be a table")
        sources = BUILTIN | {n: _source(n, d) for n, d in data.get("sources", {}).items()}
        raw = data.get("package", {})
        sets = {n: _strs(data["sets"], n, "[sets]") for n in data.get("sets", {})}
        assigns = _assigns(data, "assign", ASSIGN_KEYS, hosts)
        excludes = _assigns(data, "exclude", EXCLUDE_KEYS, hosts)

        removes = _assigns(data, "remove", REMOVE_KEYS, hosts)
        for x in removes:
            if bad := [i for i in x.items if i.partition(":")[0] not in REMOVE_FROM or not i.partition(":")[2]]:
                raise ConfigError(f"{x.where}: {', '.join(bad)}: say what installed it, as in "
                                  + ", ".join(f"{b}:NAME" for b in REMOVE_FROM))

        # Every package some set, assignment or [package] table introduces.
        wanted: dict[str, str | None] = dict.fromkeys(raw)
        for ref in (*(r for s in sets.values() for r in s), *(r for a in assigns for r in a.items)):
            if ref.startswith("@"):
                continue
            src, colon, name = ref.partition(":")
            if not colon or ref in raw:
                wanted.setdefault(ref, None)  # its source may be given elsewhere
                continue
            if src not in sources or not name:
                raise ConfigError(f"{ref!r}: no source named {src!r}")
            if wanted.get(name) not in (None, src):
                raise ConfigError(f"{name} comes from both {wanted[name]} and {src}")
            wanted[name] = src
        packages = {n: _package(n, raw.get(n, {}), src, sources, dev_root) for n, src in wanted.items()}

        if not assigns and not sets:  # a plain list of packages is for every host
            assigns = [Assign("[package]", Selector.parse("*"), tuple(raw))]
        nag_days = data.get("nag_days", 7)
        if type(nag_days) is not int or nag_days < 0:
            raise ConfigError("nag_days must be a number of days")
        m = Manifest(path, sources, sets, assigns, excludes, packages, nag_days, removes)
        m.expand("@" + s for s in sets)  # find bad references now, whatever the host
        for a in (*assigns, *excludes):
            m.expand(a.items)
            if missing := sorted(set(m.expand((*a.but, *a.items))) - set(packages)):
                raise ConfigError(f"{a.where}: {', '.join(missing)}: no such package")
        return m
    except (ConfigError, HostsError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"{path}: {e}") from None


def load(path: Path | None, hosts: Hosts) -> Manifest:
    path = path or default_path()
    try:
        text = path.read_text()
    except OSError as e:
        raise ConfigError(f"{path}: {e.strerror}") from None
    return parse(text, path, hosts)
