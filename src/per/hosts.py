"""The hosts file, ~/.config/hosts.toml: my accounts and their tags.

It is meant to be shared by several tools, so this module and ``per.select``
depend on nothing else in per.  As in ~/.ssh/config, a host entry is a name for
one account on one machine; two accounts on a machine are two entries:

    [defaults]
    account = "bv"            # for entries that give none

    [tags]
    homesync.tags = ["home"]  # whatever is tagged homesync is also tagged home

    [hosts.wcgpu0]
    tags = ["gpu"]
    account = "bviren"        # login name
    aliases = ["w0"]          # other names for this entry
    id = 5                    # a number for tools that need one

    [hosts.wcgpu0-data]
    hostname = "wcgpu0"       # the machine, if it is not the entry's name
    account = "data"
    ssh = "data@example.org"  # full ssh destination, if not ACCOUNT@HOSTNAME
"""

from __future__ import annotations

import os
import pwd
import socket
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from per.select import NAME_RE, WILD, Selector, SelectorError

ENV_FILE = "HOSTS_CONFIG"
ENV_HOST = "PER_HOST"
KEYS = {"hostname", "tags", "account", "ssh", "id", "aliases"}
DEFAULT_KEYS = {"account"}
TAG_KEYS = {"tags"}


class HostsError(ValueError):
    pass


@dataclass
class Host:
    name: str
    tags: list[str] = field(default_factory=list)  # with the tags those imply
    hostname: str | None = None
    account: str | None = None
    ssh: str | None = None
    id: int | None = None
    aliases: list[str] = field(default_factory=list)
    declared: bool = True

    @property
    def destination(self) -> str:
        """What to pass to ``ssh`` to reach this account."""
        machine = self.hostname or self.name
        return self.ssh or (f"{self.account}@{machine}" if self.account else machine)

    def machines(self) -> set[str]:
        """The short names the machine may give as its own."""
        return {n.split(".")[0] for n in (self.hostname or self.name, *self.aliases)}


@dataclass
class Hosts:
    path: Path
    hosts: dict[str, Host] = field(default_factory=dict)
    tags: set[str] = field(default_factory=set)  # those in [tags]; hosts may have others

    def get(self, name: str | None = None) -> Host:
        """An entry by name or alias, by default this account's.

        Without one, the result is undeclared and has no tags.
        """
        name = name or os.environ.get(ENV_HOST)
        if not name:
            return self.local()
        for h in self.hosts.values():
            if name == h.name or name in h.aliases:
                return h
        return Host(name, declared=False)

    def local(self) -> Host:
        """The entry for this machine and login; one with no account fits any login."""
        machine, login = socket.gethostname().split(".")[0], login_name()
        here = [h for h in self.hosts.values() if machine in h.machines()]
        for account in (login, None):
            for h in here:
                if h.account == account:
                    return h
        return Host(machine, account=login, declared=False)

    def select(self, sel: Selector) -> list[Host]:
        return [h for h in self.hosts.values() if sel.matches(h.name, h.tags)]

    def selector(self, value, where: str) -> Selector:
        """Parse a selector whose every term must be a declared host or tag."""
        try:
            sel = Selector.parse(value)
        except SelectorError as e:
            raise HostsError(f"{where}: {e}") from None
        known = set(self.hosts) | self.tags | {t for h in self.hosts.values() for t in h.tags}
        if unknown := sorted(sel.terms() - known):
            raise HostsError(f"{where}: {', '.join(unknown)}: not a host or tag in {self.path}")
        return sel


def default_path() -> Path:
    if p := os.environ.get(ENV_FILE):
        return Path(p).expanduser()
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "hosts.toml"


def login_name() -> str:
    return pwd.getpwuid(os.getuid()).pw_name


def _table(d, allowed: set[str] | None, where: str) -> dict:
    if not isinstance(d, dict):
        raise HostsError(f"{where}: expected a table")
    if allowed is not None and (unknown := set(d) - allowed):
        raise HostsError(f"{where}: unknown keys {sorted(unknown)} (allowed: {', '.join(sorted(allowed))})")
    for key in ("tags", "aliases"):
        v = d.get(key, []) if allowed is not None else []
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise HostsError(f"{where}: {key} must be a list of strings")
        if key == "tags" and (bad := [t for t in v if t in WILD or not NAME_RE.match(t)]):
            raise HostsError(f"{where}: bad tags {bad}")
    if allowed is not None:
        for key in ("account", "ssh", "hostname"):
            if key in d and not (isinstance(d[key], str) and d[key]):
                raise HostsError(f"{where}: {key} must be a non-empty string")
        if "id" in d and type(d["id"]) is not int:
            raise HostsError(f"{where}: id must be an integer")
    return d


def _name(name: str, where: str) -> str:
    if not NAME_RE.match(name):
        raise HostsError(f"{where}: names may only use letters, digits, - and _")
    return where


def _expand(tags: list[str], implied: dict[str, list[str]], trail: tuple[str, ...] = ()) -> list[str]:
    """``tags`` and all they imply, each once."""
    out: dict[str, None] = {}
    for t in tags:
        if t in trail:
            raise HostsError(f"tag {t} implies itself: {' > '.join((*trail, t))}")
        out[t] = None
        out.update(dict.fromkeys(_expand(implied.get(t, []), implied, (*trail, t))))
    return list(out)


def parse(data: dict, path: Path) -> Hosts:
    _table(data, None, "top level")
    if unknown := set(data) - {"defaults", "tags", "hosts"}:
        raise HostsError(f"unknown top-level keys {sorted(unknown)} (allowed: defaults, hosts, tags)")
    defaults = _table(data.get("defaults", {}), DEFAULT_KEYS, "[defaults]")
    implied = {
        n: _table(d, TAG_KEYS, _name(n, f"[tags.{n}]")).get("tags", [])
        for n, d in _table(data.get("tags", {}), None, "[tags]").items()
    }
    for t in implied:
        _expand([t], implied)  # find loops even in tags no host has
    hosts: dict[str, Host] = {}
    seen: dict[tuple, str] = {}
    for n, d in _table(data.get("hosts", {}), None, "[hosts]").items():
        d = {**defaults, **_table(d, KEYS, _name(n, f"[hosts.{n}]"))}
        h = Host(n, **{**d, "tags": _expand(d.get("tags", []), implied)})
        if (other := seen.setdefault((h.hostname or n, h.account), n)) != n:
            raise HostsError(f"{other} and {n} are the same account on the same machine")
        hosts[n] = h
    return Hosts(path, hosts, set(implied) | {t for ts in implied.values() for t in ts})


def load(path: Path | None = None) -> Hosts:
    """Read the hosts file.  A missing one is the same as one declaring no hosts."""
    path = path or default_path()
    try:
        return parse(tomllib.loads(path.read_text()), path)
    except FileNotFoundError:
        return Hosts(path)
    except (OSError, HostsError, tomllib.TOMLDecodeError) as e:
        raise HostsError(f"{path}: {e}") from None
