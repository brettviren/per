import json
import os

import pytest

from per import removal, uv
from per.__main__ import cli  # noqa: F401

from test_status import env, per, tool  # noqa: F401

FAKES = {
    "uv": 'case "$1 $2" in "tool uninstall") for l in {bin}/shared; do rm -f $l; done; rm -r {uv}/$3;;\n'
          '"tool install") for a; do n=$a; done; n=${{n##*/}}; mkdir -p {uv}/$n/bin; touch {uv}/$n/bin/python\n'
          'printf \'[tool]\\nrequirements = [{{ name = "%s", git = "https://github.com/me/%s" }}]\\n\' $n $n > {uv}/$n/uv-receipt.toml;; esac',
    "cargo": 'echo \'{{"installs": {{}}}}\' > {cargo}/.crates2.json',
    "mise": 'case "$*" in *prunable*) cat {prunable};; *json*) echo "{{}}";; esac',
}


@pytest.fixture
def world(env, monkeypatch):  # noqa: F811
    """An account whose uv, cargo and mise are stand-ins that log their use."""
    fakes, links = env / "fakes", env / "links"
    for d in (fakes, links, env / "uv", env / "cargo"):
        d.mkdir(exist_ok=True)
    (env / "prunable.json").write_text("{}")
    for name, body in FAKES.items():
        body = body.format(bin=links, uv=env / "uv", cargo=env / "cargo", prunable=env / "prunable.json")
        (fakes / name).write_text(f'#!/bin/sh\necho "{name} $*" >> {env}/log\n{body}\n')
        (fakes / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{fakes}:{os.environ['PATH']}")
    monkeypatch.setenv("XDG_STATE_HOME", str(env / "state"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(env / "cache"))
    return env


def manifest(env, packages, more=""):  # noqa: F811
    refs = ", ".join(f'"{p}"' for p in packages)
    (env / "per.toml").write_text(f'dev = "{env}/dev"\n[sources.mine]\nurl = "git+https://github.com/me/{{repo}}"\n'
                                  f'[sets]\nall = [{refs}]\n[[assign]]\non = "*"\npackages = ["all"]\n{more}')


def ran(env, what):  # noqa: F811
    log = env / "log"
    return [line for line in log.read_text().splitlines() if what in line] if log.exists() else []


def test_what_per_installed_is_unwanted_once_dropped(world):
    manifest(world, ["mine:a", "mine:b"])
    tool(world, "stranger")
    assert per(world, "install").exit_code == 0
    assert removal.ledger() == {"uv:a", "uv:b"}
    assert "nothing to remove" in per(world, "remove", "-y").output

    manifest(world, ["mine:a"])
    out = per(world, "status", "-o").output
    assert "unwanted  uv:b" in out and "from uv: stranger" in out
    assert "`per remove` would remove: uv:b" in per(world, "install", "-n").output
    per(world, "remove", "-n")
    assert per(world, "remove").exit_code == 1  # nobody to say yes
    assert not ran(world, "uninstall") and removal.ledger() == {"uv:a", "uv:b"}

    r = per(world, "remove", "-y")
    assert r.exit_code == 0 and ran(world, "uninstall") == ["uv tool uninstall b"]
    assert removal.ledger() == {"uv:a"} and set(uv.installed()) == {"a", "stranger"}
    assert "unwanted" not in per(world, "status", "-o").output


def test_excluded_here_counts_as_dropped(world):
    manifest(world, ["mine:a"])
    per(world, "install")
    manifest(world, ["mine:a"], '[[exclude]]\non = "h"\npackages = ["a"]\n')
    assert "unwanted  uv:a" in per(world, "status", "-o").output


def test_remove_table(world):
    tool(world, "old")
    (world / "cargo" / ".crates2.json").write_text('{"installs": {"crate 1.0 (registry+x)": {}}}')
    manifest(world, ["mine:a"], '[[remove]]\non = "h"\npackages = ["uv:old", "cargo:crate", "uv:absent"]\n'
                                '[[remove]]\non = "far"\npackages = ["uv:a"]\n')
    out = per(world, "status", "-o").output
    assert "unwanted  uv:old" in out and 'remove #1 on "h"' in out and "absent" not in out
    assert "not in the manifest" not in out
    assert "not unwanted: uv:a" in per(world, "remove", "uv:a", "-y").output
    per(world, "remove", "cargo:crate", "-y")
    assert ran(world, "uninstall") == ["cargo uninstall crate"]
    per(world, "remove", "-y")
    assert "uv tool uninstall old" in ran(world, "uninstall")


def test_wanted_beats_remove(world):
    manifest(world, ["mine:a"], '[[remove]]\non = "*"\npackages = ["uv:a"]\n')
    per(world, "install")
    assert "conflict  uv:a" in per(world, "status", "-o").output
    assert "nothing to remove" in per(world, "remove", "-y").output and not ran(world, "uninstall")


def test_a_shared_command_survives(world):
    link = world / "links" / "shared"
    for name in ("old", "new"):
        tool(world, name)
        (world / "uv" / name / "bin" / "shared").touch()
        with (world / "uv" / name / "uv-receipt.toml").open("a") as f:
            f.write(f'entrypoints = [{{ name = "shared", install-path = "{link}" }}]\n')
    link.symlink_to(world / "uv" / "new" / "bin" / "shared")
    manifest(world, ["pypi:new"])
    assert "in more than one uv tool: new, old" in per(world, "status", "-o").output
    manifest(world, ["pypi:new"], '[[remove]]\non = "*"\npackages = ["uv:old"]\n')
    assert "clash" not in per(world, "status", "-o").output
    r = per(world, "remove", "-y")
    assert "restored" in r.output and link.resolve() == world / "uv" / "new" / "bin" / "shared"


def test_misnamed(world):
    manifest(world, ["mine:short"])
    tool(world, "long-name", ', git = "https://github.com/me/short"')
    out = per(world, "status", "-o").output
    assert "misnamed" in out and 'really named long-name; in the manifest, call it that, with repo = "short"' in out


def test_build_leftovers(world):
    src, built = world / "cache/per/src", world / "state/per/built"
    for name in ("begun", "done"):
        (src / name / "target").mkdir(parents=True)
    built.mkdir(parents=True)
    (built / "done.json").write_text(json.dumps({"program": "/x"}))
    (world / "cargo" / ".crates2.json").write_text(
        '{"installs": {"begun 1 (path+file:///x)": {}, "done 1 (path+file:///y)": {}}}')
    manifest(world, ["mine:a"])
    r = per(world, "remove", "-y")
    assert r.exit_code == 0, r.output
    # cargo's begun is not from per, which never finished building it
    assert ran(world, "uninstall") == ["cargo uninstall done"]
    assert list(src.iterdir()) == [] and list(built.iterdir()) == []


def test_delete_only_what_is_pers(world):
    keep = world / "dev" / "x"
    keep.mkdir(parents=True)
    with pytest.raises(RuntimeError, match="not per's"):
        removal.delete(keep)
    (world / "cache/per/src").mkdir(parents=True)
    link = world / "cache/per/src/x"
    link.symlink_to(keep)
    removal.delete(link)
    assert keep.exists() and not link.is_symlink()


def test_mise(world):
    manifest(world, ["mise:fzf", "mise:jq"])
    per(world, "install")
    assert removal.ledger() == {"mise:fzf", "mise:jq"}
    manifest(world, ["mise:fzf"])
    (world / "prunable.json").write_text('{"jq": [{"version": "1"}], "glow": [{"version": "2"}]}')
    r = per(world, "remove", "-y")
    assert "wrote" in r.output and ran(world, " prune") == ["mise -C / prune --yes --tools jq"]
    assert removal.ledger() == {"mise:fzf"}


def test_a_failed_uninstall_stays_unwanted(world):
    manifest(world, ["mine:a", "mine:b"])
    per(world, "install")
    manifest(world, ["mine:a"])
    (world / "fakes" / "uv").write_text("#!/bin/sh\nexit 1\n")
    r = per(world, "remove", "-y")
    assert r.exit_code == 1 and "failed: uv:b" in r.output and "uv:b" in removal.ledger()


def test_remove_must_say_what_installed_it(world):
    manifest(world, ["mine:a"], '[[remove]]\non = "*"\npackages = ["markless"]\n')
    assert "say what installed it" in per(world, "list").output


def test_unlisted_account_is_left_alone(world, monkeypatch):
    """Nothing is meant for it, which must not make all that it has unwanted."""
    manifest(world, ["mine:a", "mise:jq"])
    assert per(world, "install").exit_code == 0
    tools, log = (world / "mise" / "conf.d" / "per.toml").read_text(), (world / "log").read_text()
    monkeypatch.setenv("PER_HOST", "stranger")
    for command in (("install",), ("upgrade",), ("remove", "-y"), ("status",), ("list",)):
        r = per(world, *command)
        assert r.exit_code == 1 and "stranger" in r.output and "hosts.toml" in r.output, r.output
    assert (world / "mise" / "conf.d" / "per.toml").read_text() == tools and (world / "log").read_text() == log
    assert removal.ledger() == {"uv:a", "mise:jq"}


def test_manifest_that_gives_nothing_is_refused(world):
    manifest(world, ["mine:a"])
    assert per(world, "install").exit_code == 0
    (world / "per.toml").write_text('[package.a]\nrequirement = "a"\n')  # once meant "on every host"
    r = per(world, "remove", "-y")
    assert r.exit_code == 1 and "no package is given to any host" in r.output and removal.ledger() == {"uv:a"}
