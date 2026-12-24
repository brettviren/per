"""What the shell can complete from the manifest, the hosts file and this account.

Each completer is the ``shell_complete`` of a parameter in per.__main__.  They
run while a command line is being typed, so whatever goes wrong they say nothing.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import wraps

import click
from click.shell_completion import CompletionItem, ShellComplete
from teli import Entity

from per import config, removal, status, uv


@dataclass
class View:
    """What to complete from."""

    manifest: config.Manifest
    remote: list[Entity] | None = None  # the hosts of `per on`, if completing its command

    def packages(self) -> dict[str, config.Package]:
        """What this host, or any of the remote ones, should have."""
        hosts = [self.manifest.host()] if self.remote is None else self.remote
        return {n: p for h in hosts for n, p in self.manifest.on[h.name].items()}


def view(ctx: click.Context) -> View:
    if isinstance(ctx.obj, View):  # from complete_command
        return ctx.obj
    given = ctx.find_root().params  # click does not run the group itself to complete
    paths = [p and p.expanduser() for p in (given.get("config_path"), given.get("hosts_path"))]
    return View(config.load(*paths))


def completer(find: Callable[[View, click.Context, str], Iterable[tuple[str, str | None]]]):
    """Make a ``shell_complete`` of a function that finds values, each with a help text."""

    @wraps(find)
    def shell_complete(ctx: click.Context, param: click.Parameter, incomplete: str) -> list[CompletionItem]:
        try:
            found = dict(find(view(ctx), ctx, incomplete))
        except Exception:  # a traceback would garble the command line being typed
            return []
        given = ctx.params.get(param.name) or () if param.nargs == -1 else ()
        return [CompletionItem(v, help=h) for v, h in sorted(found.items())
                if v.startswith(incomplete) and v not in given]

    return shell_complete


@completer
def complete_wanted(v: View, ctx, incomplete):
    """Packages the host should have."""
    return [(n, f"{p.backend} {p.spec}") for n, p in v.packages().items()]


@completer
def complete_known(v: View, ctx, incomplete):
    """Any package in the manifest."""
    return [(n, f"{p.backend} {p.spec}") for n, p in v.manifest.packages.items()]


@completer
def complete_clonable(v: View, ctx, incomplete):
    """Packages with a git repository, and sets that hold any."""
    found = {n: f"{p.backend} {p.spec}" for n, p in v.manifest.packages.items() if p.git}
    sets = {s for e in v.manifest.model.entities("packages") if e.name in found for s in e.tags}
    return [*((s, "set") for s in sets), *found.items()]


@completer
def complete_unwanted(v: View, ctx, incomplete):
    """What `per remove` would remove.  Of another host, only [[remove]] is known here."""
    if v.remote is not None:
        return [item for h in v.remote for item in v.manifest.removals(h).items()]
    unwanted, _ = removal.find(v.manifest, v.manifest.host(), uv.installed())
    return [(u.key, u.why) for u in unwanted]


@completer
def complete_adoptable(v: View, ctx, incomplete):
    """What is installed here that the manifest does not know."""
    _, unknown = status.untracked(v.manifest, v.manifest.packages, uv.installed())
    crates = status.cargo_installed()
    return [(name, f"installed by {by}") for by, names in unknown.items()
            for name in (n.removesuffix(" (broken)") for n in names)
            if by != "cargo" or not crates[name].startswith("registry+")]  # which adopt refuses


@completer
def complete_set(v: View, ctx, incomplete):
    """Sets that the manifest declares, as `per adopt` needs."""
    sets = tomllib.loads(v.manifest.path.read_text()).get("sets", {})
    return [(name, None) for name in sets]


@completer
def complete_host(v: View, ctx, incomplete):
    """Hosts, and their aliases."""
    return [(name, h["destination"]) for h in v.manifest.model.entities("hosts") for name in (h.name, *h["aliases"])]


@completer
def complete_selector(v: View, ctx, incomplete):
    """The last term of a selector: a host, or a tag that some host has."""
    before = re.match(r"(?:.*[\s,+!])?", incomplete, re.DOTALL)[0]
    hosts = v.manifest.model.entities("hosts")
    tagged: dict[str, list[str]] = {}
    for h in hosts:
        for t in h.tags:
            tagged.setdefault(t, []).append(h.name)
    terms = {t: f"tag of {' '.join(names)}" for t, names in tagged.items()}
    terms |= {h.name: h["destination"] for h in hosts}
    return [(before + t, text) for t, text in terms.items()]


def complete_command(cli: Callable[[], click.Group], commands: tuple[str, ...]):
    """The command of `per on`, and then its own arguments, for the hosts selected."""

    @completer
    def complete(v: View, ctx, incomplete):
        words = ctx.params.get("command") or ()
        if not words:
            return [(c, cli().commands[c].get_short_help_str()) for c in commands]
        if words[0] not in commands:
            return []
        there = View(v.manifest, v.manifest.select(ctx.params["selector"]))
        items = ShellComplete(cli(), {"obj": there}, "per", "").get_completions(list(words), incomplete)
        return [(i.value, i.help) for i in items]

    return complete
