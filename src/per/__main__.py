"""per: a personal package manager for all of my accounts."""

from __future__ import annotations

import difflib
import hashlib
import os
import shlex
import subprocess
from pathlib import Path

import click

from per import config, dev, fleet, hosts, mise, removal, repo, status, uv


class State:
    def __init__(self, config_path: Path | None, hosts_path: Path | None):
        try:
            self.hosts = hosts.load(hosts_path)
            self.manifest = config.load(config_path, self.hosts)
        except (config.ConfigError, hosts.HostsError) as e:
            raise click.ClickException(str(e)) from None
        asked = os.environ.get(fleet.ENV_DIGEST)
        if asked and asked != self.digest():
            click.echo("notice: the manifest or hosts file here is not the one where you ran per", err=True)

    def digest(self) -> str:
        """Identifies the manifest and hosts file, to compare accounts."""
        files = [p.read_bytes() if p.exists() else b"" for p in (self.manifest.path, self.hosts.path)]
        return hashlib.sha256(b"\0".join(files)).hexdigest()[:16]

    def host(self, name: str | None) -> hosts.Host:
        h = self.hosts.get(name)
        if not h.declared:
            if name:
                raise click.ClickException(f"{name}: not a host in {self.hosts.path}")
            if self.hosts.hosts:
                who = f"{h.account}@{h.name}" if h.account else h.name
                click.echo(f"warning: {who} is not in {self.hosts.path}, so only '*' applies to it", err=True)
        return h

    def chosen(self, names: tuple[str, ...]) -> list[config.Package]:
        """This host's packages, or just the named ones."""
        have = self.manifest.resolve(self.host(None)).packages
        if unknown := [n for n in names if n not in have]:
            raise click.ClickException(f"not for this host: {', '.join(unknown)} (see per why)")
        return [have[n] for n in names] if names else list(have.values())


REMOTE = ("status", "install", "upgrade", "remove", "list", "why")  # adopt is not, as the manifest is shared
PATH = click.Path(dir_okay=False, path_type=Path)
host_option = click.option("-H", "--host", "host_name", metavar="HOST", help="Another host than this one.")
dry_option = click.option("-n", "--dry-run", is_flag=True, help="Only show the commands.")


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.option("-c", "--config", "config_path", type=PATH, help="Manifest [~/.config/per/config.toml].")
@click.option("--hosts", "hosts_path", type=PATH, help="Hosts file [~/.config/hosts.toml].")
@click.pass_context
def cli(ctx, config_path, hosts_path):
    """Keep the packages on each of my accounts as one manifest says."""
    ctx.obj = lambda: State(config_path, hosts_path)  # so -h works with a broken config


def table(rows: list[tuple[str, ...]]) -> None:
    widths = [max(map(len, col)) for col in zip(*rows)]
    for row in rows:
        click.echo("  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip())


@cli.command("list")
@host_option
@click.pass_obj
def cmd_list(state, host_name):
    """List the packages a host should have.

    On this host, a dev clone that is used instead of the source is shown.
    """
    st = state()
    h = st.host(host_name)
    local = h.name == st.hosts.get().name
    rows = []
    for p in st.manifest.resolve(h).packages.values():
        clone = dev.in_use(p) if local else None
        spec = f"{p.spec}@{p.version}" if p.backend == "mise" else p.spec
        if p.backend in ("git", "build") and p.git[1]:
            spec += f" at {p.git[1]}"
        if p.path:
            spec += f" in {p.path}"
        rows.append((p.name, p.backend, f"dev {clone}" if clone else spec))
    table(sorted(rows))


@cli.command("why")
@click.argument("package")
@host_option
@click.pass_obj
def cmd_why(state, package, host_name):
    """Explain why a host should or should not have PACKAGE."""
    st = state()
    h = st.host(host_name)
    name = package if package in st.manifest.packages else config.package_name(package)
    if name not in st.manifest.packages:
        raise click.ClickException(f"{package}: not in {st.manifest.path}")
    res = st.manifest.resolve(h)
    click.echo(f"{name}: {'yes' if name in res.packages else 'no'}, on {h.name} ({', '.join(h.tags) or 'no tags'})")
    for reason in res.why.get(name, ["nothing assigns it to this host"]):
        click.echo(f"  {reason}")


@cli.command("hosts")
@click.argument("selector", default="*")
@click.pass_obj
def cmd_hosts(state, selector):
    """List the hosts SELECTOR matches, by default all."""
    st = state()
    try:
        found = st.hosts.select(st.hosts.selector(selector, "SELECTOR"))
    except hosts.HostsError as e:
        raise click.ClickException(str(e)) from None
    here = st.hosts.get().name
    table([("*" if h.name == here else "", h.name, h.destination, ", ".join(h.tags)) for h in found])


def run(commands: list[tuple[str, list[str]]], dry_run: bool, failed: list[str]) -> None:
    """Run commands, each with a label; one failure does not stop the rest."""
    for label, cmd in commands:
        click.echo("$ " + shlex.join(cmd))
        if dry_run:
            continue
        try:
            ok = subprocess.run(cmd).returncode == 0
        except FileNotFoundError:
            click.echo(f"{cmd[0]}: command not found", err=True)
            ok = False
        if not ok:
            failed.append(label)


def after(by: dict[str, list[config.Package]], failed: list[str]) -> None:
    """Note what is now installed, so that per can remove it once unwanted."""
    done = {removal.key(p) for p in by["mise"]} if "mise" not in failed else set()
    tools = uv.installed()
    for p in by["uv"]:
        if p.name in failed:
            continue
        if other := uv.other_name(p, tools):
            click.echo(f"error: {p.name}: {uv.rename_advice(p, other)}", err=True)
            failed.append(p.name)
            done.add(f"uv:{other}")
        elif uv.norm(p.name) in tools:
            done.add(removal.key(p))
    removal.note(add=done)


def finish(failed: list[str]) -> None:
    if failed:
        raise click.ClickException(f"failed: {', '.join(failed)}")


def split(pkgs: list[config.Package]) -> dict[str, list[config.Package]]:
    return {b: [p for p in pkgs if p.backend == b] for b in config.BACKENDS}


def sync_repos(by: dict, clones: dict, upgrade: bool, force: bool, dry_run: bool, failed: list[str]) -> None:
    """The git packages, then the build ones, whose commands may be in a checkout."""
    for p in (*by["git"], *by["build"]):
        try:
            if p.backend == "git":
                repo.sync_git(p, upgrade, dry_run)
            else:
                repo.sync_build(p, clones.get(p.name), upgrade, force, dry_run)
        except (OSError, RuntimeError) as e:
            click.echo(f"error: {p.name}: {e}", err=True)
            failed.append(p.name)


def notice_shadow(clones: dict[str, dev.Clone], pkgs: list[config.Package]) -> None:
    for p in pkgs:
        if c := clones.get(p.name):
            click.echo(f"notice: {p.name}: dev clone {c} shadows {p.spec}", err=True)


@cli.command("install")
@click.option("-f", "--force", is_flag=True, help="Pass --force to uv, build again, and overwrite edits to mise's per.toml.")
@dry_option
@click.argument("packages", nargs=-1)
@click.pass_obj
def cmd_install(state, force, dry_run, packages):
    """Install PACKAGES, by default all this host should have.

    A package comes from its dev clone (~/dev/REPO), editable, while that has
    modified files or unpushed commits, and from its source otherwise.  Run this
    again to switch over.  Tools for mise are also written to its conf.d/per.toml.
    """
    st = state()
    by = split(st.chosen(packages))
    mise_pkgs, uv_pkgs = by["mise"], by["uv"]
    failed: list[str] = []
    if mise_pkgs or not packages:  # first, as mise may provide uv
        ours = [p for p in st.chosen(()) if p.backend == "mise"]
        try:
            if mise.write(ours, force, dry_run):
                click.echo(f"{'would write' if dry_run else 'wrote'} {mise.tools_file()}")
            both, adhoc = mise.elsewhere(ours)
            if both:
                click.echo(f"notice: mise's own config also sets these, and wins: {', '.join(both)}", err=True)
            if adhoc and not packages:
                click.echo(f"notice: mise's own config has tools not in the manifest: {', '.join(adhoc)}", err=True)
        except (mise.MiseError, OSError) as e:
            click.echo(f"error: {e}", err=True)
            failed.append("mise")
            mise_pkgs = []
    shadowed = [*uv_pkgs, *by["build"]]
    clones = {p.name: c for p in shadowed if (c := dev.in_use(p))}
    commands = [("mise", mise.install_command(mise_pkgs))] if mise_pkgs else []
    commands += [(p.name, uv.install_command(p, clones.get(p.name), force)) for p in uv_pkgs]
    try:
        run(commands, dry_run, failed)
        if not dry_run:
            after(by, failed)
        sync_repos(by, clones, False, force, dry_run, failed)  # last, as builds may need mise's tools
        finish(failed)
    finally:
        if not packages:
            unwanted, _ = removal.find(st.manifest, st.host(None), st.manifest.resolve(st.hosts.get()), uv.installed())
            if unwanted:
                click.echo(f"notice: `per remove` would remove: {', '.join(u.key for u in unwanted)}", err=True)
        notice_shadow(clones, shadowed)  # last, where it will be seen


@cli.command("status")
@click.option("-o", "--offline", is_flag=True, help="Do not look for newer versions.")
@click.option("-s", "--stale", is_flag=True, help="Only name dev clones left alone too long (offline).")
@click.pass_obj
def cmd_status(state, offline, stale):
    """Show where this account differs from the manifest.

    That is: packages missing, outdated or from the wrong source, dev clones left
    alone for a week (nag_days in the manifest), and what is installed that the
    manifest does not know.  Nothing is changed.
    """
    st = state()
    h = st.host(None)
    res = st.manifest.resolve(h)
    pkgs = list(res.packages.values())
    clones = {p.name: c for p in pkgs if (c := dev.look(p))}
    clones |= {p.name: dev.look_at(p.path) for p in pkgs if p.path and (p.path / ".git").exists()}
    issues = status.nags(pkgs, clones, st.manifest.nag_days)
    unknown: dict[str, list[str]] = {}
    if not stale:
        tools = uv.installed()
        found = status.check_uv([p for p in pkgs if p.backend == "uv"], clones, tools, offline)
        found += status.check_mise([p for p in pkgs if p.backend == "mise"], offline)
        found += status.check_repos([p for p in pkgs if p.backend in ("git", "build")], clones, offline)
        unwanted, trouble = removal.find(st.manifest, h, res, tools)
        keys = {u.key for u in unwanted}
        found += trouble + removal.clashes(tools, keys)
        found += [status.Issue("unwanted", u.key, u.why) for u in unwanted]
        extra, unknown = status.untracked(st.manifest, res, tools, keys)
        issues = found + extra + issues
    if issues:
        table([(i.kind, i.name, i.text.replace(f"{Path.home()}/", "~/")) for i in issues])
    for where, names in unknown.items():
        click.echo(f"not in the manifest, from {where}: {', '.join(names)}")
    if not stale:
        if any(i.kind in ("missing", "broken", "differs", "mise") for i in issues):
            click.echo("`per install` fixes what is missing, broken or differs.")
        if any(i.kind == "unwanted" for i in issues):
            click.echo("`per remove` uninstalls what is unwanted.")
        if any(i.kind == "outdated" for i in issues):
            click.echo("`per upgrade` updates what is outdated.")
        if unknown.keys() & {"uv", "mise"}:
            click.echo("`per adopt NAME --set SET` adds a package to the manifest.")
        if not issues:
            click.echo(f"{h.name}: all {len(pkgs)} packages are as the manifest says")


@cli.command("remove")
@click.argument("packages", nargs=-1)
@click.option("-y", "--yes", is_flag=True, help="Do not ask first.")
@dry_option
@click.pass_obj
def cmd_remove(state, packages, yes, dry_run):
    """Uninstall PACKAGES that are unwanted here, by default all of them.

    Unwanted is what per installed but the manifest no longer gives this host, and
    what a [[remove]] table names.  `per status` lists them, as uv:NAME and so on.
    Dev clones and checkouts are never deleted, only per's own copies in ~/.cache.
    """
    st = state()
    h = st.host(None)
    res = st.manifest.resolve(h)
    failed: list[str] = []
    try:  # mise only lets go of a tool once no config asks for it
        ours = [p for p in res.packages.values() if p.backend == "mise"]
        if mise.write(ours, dry_run=dry_run):
            click.echo(f"{'would write' if dry_run else 'wrote'} {mise.tools_file()}")
    except (mise.MiseError, OSError) as e:
        click.echo(f"error: {e}", err=True)
        failed.append("mise")
    tools = uv.installed()
    unwanted, trouble = removal.find(st.manifest, h, res, tools)
    for i in trouble:
        click.echo(f"{i.kind}: {i.name}: {i.text}", err=True)
    if packages:
        if wrong := set(packages) - {u.key for u in unwanted}:
            raise click.ClickException(f"not unwanted: {', '.join(sorted(wrong))}; drop it from the manifest, "
                                       "or name it in a [[remove]] table")
        unwanted = [u for u in unwanted if u.key in packages]
    if not unwanted:
        click.echo("nothing to remove")
        return finish(failed)
    table([(u.key, u.why) for u in unwanted])
    if not dry_run and not yes:
        click.confirm("Remove these?", abort=True)

    gone = set()
    for u in unwanted:
        bad: list[str] = []
        run([(u.key, c) for c in u.commands], dry_run, bad)
        for t in u.trees if not bad else ():
            click.echo(f"{'would delete' if dry_run else 'deleting'} {t}")
            if not dry_run:
                try:
                    removal.delete(t)
                except (OSError, RuntimeError) as e:
                    click.echo(f"error: {e}", err=True)
                    bad.append(u.key)
        if u.by_hand:
            click.echo(f"notice: {u.name}: per does not know how to uninstall {u.by_hand}; delete it by hand", err=True)
        if bad:
            failed.append(u.key)
        else:
            gone.add(u.key)
    if not dry_run:
        for link in removal.relink(tools, {k[3:] for k in gone if k.startswith("uv:")}):
            click.echo(f"restored {link}, which uv removed along with a tool of the same command")
        removal.note(drop=gone)
    finish(failed)


@cli.command("adopt")
@click.argument("names", nargs=-1, required=True, metavar="NAME...")
@click.option("-s", "--set", "set_name", required=True, help="The set to add to.")
@dry_option
@click.pass_obj
def cmd_adopt(state, names, set_name, dry_run):
    """Add installed packages to the manifest.

    NAME is a tool uv installed or one in mise's own config, and is added as it is
    installed here, extras and all.  A tool run from a clone is added by the
    clone's origin.  SOURCE:NAME adds a package whether installed or not.
    """
    from per import adopt  # here, so per still runs, and can reinstall itself, without tomlkit

    st = state()
    path = st.manifest.path.resolve()  # it may be a link
    old = text = path.read_text()
    m = st.manifest
    try:
        for name in names:
            text = adopt.add(m, text, adopt.find(m, name), set_name)
            m = config.parse(text, st.manifest.path, st.hosts)  # also proves the result valid
    except (config.ConfigError, mise.MiseError) as e:
        raise click.ClickException(str(e)) from None
    diff = difflib.unified_diff(old.splitlines(True), text.splitlines(True), str(path), str(path), n=1)
    click.echo("".join(diff), nl=False)
    if not dry_run:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text)
        tmp.chmod(path.stat().st_mode)
        tmp.replace(path)
        click.echo(f"changed {path}; share it with your other accounts, then run per install")


@cli.command("on", context_settings={"ignore_unknown_options": True, "allow_interspersed_args": False})
@click.argument("selector")
@click.argument("command", nargs=-1, required=True, type=click.UNPROCESSED)
@click.pass_obj
def cmd_on(state, selector, command):
    """Run a per COMMAND on every host SELECTOR matches.

    \b
    per on home status
    per on 'work+!wcgpu0' install -n
    per on '*' upgrade

    Hosts run at once, through ssh.  Each uses its own copy of the manifest and
    its own dev clones, and says so if its manifest is not the same as here.
    """
    if command[0] not in REMOTE:
        raise click.ClickException(f"{command[0]}: only {', '.join(REMOTE)} can run on other hosts")
    st = state()
    try:
        found = st.hosts.select(st.hosts.selector(selector, "SELECTOR"))
    except hosts.HostsError as e:
        raise click.ClickException(str(e)) from None
    if not found:
        raise click.ClickException(f"no host matches {selector}")
    failed, offline = [], []
    for h, code, out in fleet.run(found, list(command), st.digest(), st.hosts.get().name):
        remote_down = code == fleet.SSH_FAILED and h.name != st.hosts.get().name
        if remote_down:
            offline.append(h.name)
        elif code:
            failed.append(h.name)
        click.echo(f"== {h.name}" + (" (ssh failed)" if remote_down else ""))
        click.echo(out.rstrip() or "(no output)")
    if offline:
        click.echo(f"not reached: {', '.join(offline)}", err=True)
    if failed:
        raise click.ClickException(f"failed on: {', '.join(failed)}")


@cli.command("upgrade")
@dry_option
@click.argument("packages", nargs=-1)
@click.pass_obj
def cmd_upgrade(state, dry_run, packages):
    """Upgrade PACKAGES, by default all this host should have.

    This keeps each tool's current source and options.  Use install to apply a
    changed manifest, or a dev clone that gained work or was pushed.  A checkout is
    fast-forwarded if it has no modified files.  A fork is built again if its
    source, or the dev clone in use, has changed.
    """
    by = split(state().chosen(packages))
    mise_pkgs, uv_pkgs = by["mise"], by["uv"]
    commands = [("mise", mise.upgrade_command(mise_pkgs))] if mise_pkgs else []
    run(commands + [(p.name, uv.upgrade_command(p)) for p in uv_pkgs], dry_run, failed := [])
    if not dry_run:
        after(by, failed)
    clones = {p.name: c for p in by["build"] if (c := dev.in_use(p))}
    sync_repos(by, clones, True, False, dry_run, failed)
    finish(failed)


if __name__ == "__main__":
    cli()
