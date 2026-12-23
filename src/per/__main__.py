"""per: a personal package manager for all of my accounts."""

from __future__ import annotations

import shlex
import subprocess
from pathlib import Path

import click

from per import config, dev, hosts, mise, uv


class State:
    def __init__(self, config_path: Path | None, hosts_path: Path | None):
        try:
            self.hosts = hosts.load(hosts_path)
            self.manifest = config.load(config_path, self.hosts)
        except (config.ConfigError, hosts.HostsError) as e:
            raise click.ClickException(str(e)) from None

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
    if failed:
        raise click.ClickException(f"failed: {', '.join(failed)}")


def split(pkgs: list[config.Package]) -> tuple[list[config.Package], list[config.Package]]:
    """The mise packages and the uv packages."""
    by = {b: [p for p in pkgs if p.backend == b] for b in config.BACKENDS}
    if other := [p.name for p in (*by["git"], *by["build"])]:
        click.echo(f"skipping, as per has no git or build backend yet: {', '.join(other)}", err=True)
    return by["mise"], by["uv"]


def notice_shadow(clones: dict[str, dev.Clone], pkgs: list[config.Package]) -> None:
    for p in pkgs:
        if c := clones.get(p.name):
            click.echo(f"notice: {p.name}: dev clone {c} shadows {p.spec}", err=True)


@cli.command("install")
@click.option("-f", "--force", is_flag=True, help="Pass --force to uv, and overwrite edits to mise's per.toml.")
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
    mise_pkgs, uv_pkgs = split(st.chosen(packages))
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
    clones = {p.name: c for p in uv_pkgs if (c := dev.in_use(p))}
    commands = [("mise", mise.install_command(mise_pkgs))] if mise_pkgs else []
    commands += [(p.name, uv.install_command(p, clones.get(p.name), force)) for p in uv_pkgs]
    try:
        run(commands, dry_run, failed)
    finally:
        notice_shadow(clones, uv_pkgs)  # last, where it will be seen


@cli.command("upgrade")
@dry_option
@click.argument("packages", nargs=-1)
@click.pass_obj
def cmd_upgrade(state, dry_run, packages):
    """Upgrade PACKAGES, by default all this host should have.

    This keeps each tool's current source and options.  Use install to apply a
    changed manifest, or a dev clone that gained work or was pushed.
    """
    mise_pkgs, uv_pkgs = split(state().chosen(packages))
    commands = [("mise", mise.upgrade_command(mise_pkgs))] if mise_pkgs else []
    run(commands + [(p.name, uv.upgrade_command(p)) for p in uv_pkgs], dry_run, [])


if __name__ == "__main__":
    cli()
