"""The per manifest: which packages each host should have.

teli reads it together with the hosts file, ~/.config/hosts.toml, which several
tools share.  teli owns the general language: tags and selectors of hosts, sets
(which are tags of packages), [[assign]], [[exclude]] and [[override]].  What a
source or a package means to its backend is decided here.  See
examples/config.toml and docs/design.md.
"""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

from teli import Entity, Field, Kind, Model, Schema, TeliError, fill
from teli import hosts as teli_hosts

ENV_HOST = "PER_HOST"  # over teli's own $TELI_HOST
BACKENDS = ("uv", "mise", "git", "build")
ONLY_FOR = {"extras": "uv", "with": "uv", "python": "uv", "version": "mise", "options": "mise",
            "path": "git", "build": "build", "upstream": "build", "bin": "build"}
REMOVE_FROM = ("uv", "mise", "cargo")
SUBDIRECTORY = "#subdirectory="  # may follow SOURCE:NAME, as in the urls that uv takes


SCHEMA = Schema(
    teli_hosts.HOSTS,
    Kind("sources", names=r"[A-Za-z0-9_-]+", fields={
        "backend": Field(default="uv", choices=BACKENDS),
        "url": str,  # template; without one the package name is all the backend needs
        "dev": object,  # clone path template, true for DEV/REPO, false for never
        "path": str,  # git: template for where the checkout goes
        "build": str,  # build: shell command that builds and installs, run in the source
        "upstream": str,  # build: template for the url of what this is a fork of
    }, builtin={"pypi": {"dev": False}, "mise": {"backend": "mise", "dev": False}}),
    Kind("packages", table="package", tags="sets", roles={"on": "hosts"}, assignable=True, inline="source", fields={
        "source": Field(ref="sources"),
        "requirement": str,  # instead of a source: what uv takes, as in "git+https://..." or "beets[discogs]"
        "repo": str,
        "tag": str,
        "dev": object,
        "extras": Field(list, []),
        "with": Field(list, []),
        "python": str,
        "version": Field(default="latest"),
        "options": Field(dict, {}),
        "path": str,
        "build": str,
        "upstream": str,
        "bin": str,
    }),
    settings=("dev", "nag_days", "remove"),
)


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Source:
    name: str
    backend: str = "uv"
    url: str | None = None
    dev: str | bool = True
    path: str | None = None
    build: str | None = None
    upstream: str | None = None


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
    subdirectory: str | None = None  # uv only: where in the repository the project is

    def project(self, clone: Path) -> Path:
        """The directory to install from, in a clone of the repository."""
        return clone / self.subdirectory if self.subdirectory else clone


@dataclass
class Manifest:
    path: Path
    hosts_path: Path
    model: Model
    sources: dict[str, Source]
    packages: dict[str, Package]  # as declared, before any [[override]]
    on: dict[str, dict[str, Package]]  # by host, with its final values
    nag_days: int
    removes: list[tuple[str, set[str], list[str]]]  # [[remove]]: its description, hosts and items

    def host(self, name: str | None = None) -> Entity:
        """A host by name or alias, by default this account's ($PER_HOST or $TELI_HOST, else by hostname and login).

        One that is not declared is an error: nothing is meant for it, and to act
        on that would uninstall everything.
        """
        try:
            return teli_hosts.find(self.model, name or os.environ.get(ENV_HOST))
        except TeliError as e:
            raise ConfigError(f"{self.hosts_path}: {e}") from None

    def is_here(self, host: Entity) -> bool:
        try:
            return self.host() is host
        except ConfigError:
            return False

    def select(self, selector: str) -> list[Entity]:
        try:
            return self.model.select("hosts", selector)
        except TeliError as e:
            raise ConfigError(str(e)) from None

    def find_packages(self, name: str) -> list[Package]:
        """The package of that name, or those in a set (or selector of them), with this host's values if it has any."""
        ref = name if name in self.packages else package_name(name)
        try:
            found = [ref] if ref in self.packages else [e.name for e in self.model.select("packages", name)]
        except TeliError as e:
            raise ConfigError(f"{self.path}: {e}") from None
        here = next((self.on[h.name] for h in self.model.entities("hosts") if self.is_here(h)), {})
        return [here.get(n, self.packages[n]) for n in found]

    def removals(self, host: Entity) -> dict[str, str]:
        """What [[remove]] says to uninstall from a host, as uv:NAME and so on, and where."""
        return {item: where for where, hosts, items in self.removes if host.name in hosts for item in items}


def package_name(ref: str) -> str:
    """``mine:per`` and ``per`` both name per; ``mise:aqua:x/y`` names aqua:x/y.

    So does ``mine:per#subdirectory=x``.
    """
    ref = ref.partition(SUBDIRECTORY)[0]
    return ref.partition(":")[2] or ref


def _take_subdirectories(text: str) -> tuple[str, dict[str, str]]:
    """The manifest with each ``SOURCE:NAME#subdirectory=DIR`` as just ``SOURCE:NAME``, and DIR by NAME.

    teli would take all that follows the colon as the name.  It reads text, so
    the text is what to change, but only the strings found in lists of packages.
    """
    try:
        data = tomllib.loads(text)
    except ValueError:
        return text, {}  # teli will say what is wrong, as it will of values of a wrong type
    lists = []
    if isinstance(sets := data.get("sets"), dict):
        lists += [s.get("members") if isinstance(s, dict) else s for s in sets.values()]
    for verb in ("assign", "exclude", "override"):
        rules = data.get(verb)
        for rule in rules if isinstance(rules, list) else ():
            if isinstance(rule, dict):
                lists += [rule.get("packages"), rule.get("except")]
    found: dict[str, str] = {}
    for ref in (r for refs in lists if isinstance(refs, list) for r in refs if isinstance(r, str)):
        short, mark, given = ref.partition(SUBDIRECTORY)
        if not mark or ":" not in short:
            continue
        name, directory = package_name(short), given.strip("/")
        if given.startswith("/") or not re.fullmatch(r"[^\s#&?%\"'\\]+", directory) or ".." in directory.split("/"):
            raise ConfigError(f"{ref}: the subdirectory must be a plain path in the repository")
        if found.setdefault(name, directory) != directory:
            raise ConfigError(f"{ref}: elsewhere the subdirectory of {name} is {found[name]}")
        for quote in "\"'":
            text = text.replace(f"{quote}{ref}{quote}", f"{quote}{short}{quote}")
    return text, found


def default_path() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "per" / "config.toml"


def _given(e: Entity | Mapping, kind: str) -> dict:
    """The values that are not just the default."""
    return {k: e[k] for k, f in SCHEMA.kinds[kind].fields.items() if e[k] != f.default}


def _dev(d: dict, default, where: str):
    v = d.get("dev", default)
    if not isinstance(v, bool) and not (isinstance(v, str) and v):
        raise ConfigError(f"{where}: dev must be a path, true or false")
    return v


def _fill(template: str, name: str, repo: str, where: str) -> str:
    try:
        return fill(template, {"name": name, "repo": repo})
    except TeliError as e:
        raise ConfigError(f"{where}: {e}") from None


def split_git(url: str) -> tuple[str, str | None]:
    """The repository and the revision of ``git+URL[@REV][#FRAGMENT]``."""
    base = url.removeprefix("git+").partition("#")[0]
    scheme, sep, rest = base.partition("://")
    host, slash, path = rest.partition("/")  # an @ in the host part is a login
    path, _, rev = path.partition("@")
    return f"{scheme}{sep}{host}{slash}{path}", rev or None


def subdirectory(url: str) -> str | None:
    """What ``URL#subdirectory=DIR`` says."""
    m = re.search(r"(?:^|&)subdirectory=([^&\s]+)", url.partition("#")[2])
    return unquote(m[1]).strip("/") or None if m else None


def repo_name(url: str) -> str:
    """The directory ``git clone URL`` would make."""
    last = url.split("#")[0].rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    return last.split("@")[0].removesuffix(".git")


def _source(e: Entity) -> Source:
    where, d = f"[sources.{e.name}]", _given(e, "sources")
    backend = e["backend"]
    for key in ("path", "build", "upstream"):
        if key in d and ONLY_FOR[key] != backend:
            raise ConfigError(f"{where}: {key} is for the {ONLY_FOR[key]} backend, not {backend}")
    if backend in ("git", "build") and "url" not in d:
        raise ConfigError(f"{where}: the {backend} backend needs a url")
    if backend == "git" and "dev" in d:
        raise ConfigError(f"{where}: a git checkout is where its path says; dev is for packages to install")
    return Source(e.name, backend, e["url"], _dev(d, backend != "git", where), e["path"], e["build"], e["upstream"])


def _package(name: str, v: Mapping, sources: dict[str, Source], dev_root: str, subdir: str | None = None) -> Package:
    """A package with the values ``v``: as declared, or as one host has it.

    ``subdir`` is what a set gives after its name.
    """
    where, d = SCHEMA.kinds["packages"].label(name), _given(v, "packages")
    if bool(v["source"]) == bool(v["requirement"]):
        raise ConfigError(f"{where}: needs a source, here or as SOURCE:{name} in a set, or else a requirement")
    given, repo, extras, tag = v["source"] or v["requirement"], v["repo"] or name, v["extras"], v["tag"]
    if v["source"]:
        src = sources[given]
        url = _fill(src.url, name, repo, where) if src.url else None
        spec = url or name
    else:
        src = Source(given)
        url = given if "://" in given else None
        spec = given
        if extras and not url:
            raise ConfigError(f"{where}: put the extras in the requirement, as in {given}[{','.join(extras)}]")
    for key in sorted(set(d) & set(ONLY_FOR)):
        if ONLY_FOR[key] != src.backend:
            raise ConfigError(f"{where}: {key} is for the {ONLY_FOR[key]} backend, not {src.backend}")
    if "#" in name and src.backend == "uv":
        raise ConfigError(f"{where}: only {SUBDIRECTORY}DIR can follow the name of a package, as SOURCE:NAME{SUBDIRECTORY}DIR")
    if subdir:
        if src.backend != "uv":
            raise ConfigError(f"{where}: a subdirectory is for the uv backend, not {src.backend}")
        if not url:
            raise ConfigError(f"{where}: a subdirectory needs a git source")
        if "#" in url:
            raise ConfigError(f"{where}: both its set and the url of {given} have a # part")
        spec = url = f"{url}{SUBDIRECTORY}{subdir}"
    clone_name = repo_name(url) if url else None  # before a tag, which may hold a "/"
    if tag and src.backend in ("uv", "mise"):  # the others keep url and tag apart
        if not url or src.backend == "mise":
            raise ConfigError(f"{where}: tag needs a git source")
        base, hash_, fragment = url.partition("#")
        if "@" in base.rsplit("/", 1)[-1]:
            raise ConfigError(f"{where}: both tag and {given} name a revision")
        spec = url = f"{base}@{tag}{hash_}{fragment}"
    if "version" in v["options"]:
        raise ConfigError(f"{where}: version is not one of the options, but a key beside them")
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
        if v[key]:
            return v[key]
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
    return Package(name, src.backend, given, spec, path, tuple(extras), tuple(v["with"]), v["python"], v["version"],
                   v["options"], of_git, place, either("build"), either("upstream"), v["bin"],
                   subdirectory(url) if url and src.backend == "uv" else None)


def _removes(model: Model) -> list[tuple[str, set[str], list[str]]]:
    tables = model.settings.get("remove", [])
    if not isinstance(tables, list):
        raise ConfigError("write [[remove]], not [remove]")
    out = []
    for n, d in enumerate(tables, 1):
        where = f"remove #{n}"
        if not isinstance(d, dict) or set(d) != {"on", "packages"}:
            raise ConfigError(f"{where}: needs just on and packages")
        items = d["packages"]
        if not isinstance(items, list) or not items or not all(isinstance(i, str) for i in items):
            raise ConfigError(f"{where}: packages must be a list of strings")
        if bad := [i for i in items if i.partition(":")[0] not in REMOVE_FROM or not i.partition(":")[2]]:
            raise ConfigError(f"{where}: {', '.join(bad)}: say what installed it, as in "
                              + ", ".join(f"{b}:NAME" for b in REMOVE_FROM))
        sel = model.selector("hosts", d["on"], where)
        out.append((f'{where} on "{sel}"', {h.name for h in model.select("hosts", sel)}, items))
    return out


def parse(text: str, path: Path, hosts_path: Path | None = None) -> Manifest:
    """The manifest in ``text``, which is or will be at ``path``."""
    hosts_path = hosts_path or teli_hosts.default_path()
    try:
        text, subdirs = _take_subdirectories(text)
    except ConfigError as e:
        raise ConfigError(f"{path}: {e}") from None
    try:
        model = SCHEMA.load(path, shared=[hosts_path], texts={path: text})
    except TeliError as e:
        raise ConfigError(str(e)) from None
    try:
        dev_root, nag_days = model.settings.get("dev", "~/dev"), model.settings.get("nag_days", 7)
        if not isinstance(dev_root, str) or not dev_root:
            raise ConfigError("dev must be a non-empty string")
        if type(nag_days) is not int or nag_days < 0:
            raise ConfigError("nag_days must be a number of days")
        sources = {e.name: _source(e) for e in model.entities("sources")}
        packages = {e.name: _package(e.name, e.values, sources, dev_root, subdirs.get(e.name))
                    for e in model.entities("packages")}
        on: dict[str, dict[str, Package]] = {h.name: {} for h in model.entities("hosts")}
        for p in model.items("packages"):
            on[str(p.at["on"])][p.name] = _package(p.name, p.values, sources, dev_root, subdirs.get(p.name))
        if packages and on and not any(p.given for p in model.placements("packages")):
            raise ConfigError("no package is given to any host; use [[assign]]")  # or all would be uninstalled
        return Manifest(path, hosts_path, model, sources, packages, on, nag_days, _removes(model))
    except (ConfigError, TeliError) as e:
        raise ConfigError(f"{path}: {e}") from None


def load(path: Path | None = None, hosts_path: Path | None = None) -> Manifest:
    path = path or default_path()
    try:
        text = path.read_text()
    except OSError as e:
        raise ConfigError(f"{path}: {e.strerror}") from None
    return parse(text, path, hosts_path)
