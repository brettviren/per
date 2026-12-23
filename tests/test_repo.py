import json
import os

import pytest

from per import adopt, config, dev, hosts, repo

from test_per import git
from test_status import env, per  # noqa: F401

MANIFEST = """
dev = "{env}/dev"
[sources.home]
backend = "git"
url = "file://{env}/{{repo}}.git"
path = "{env}/{{name}}-checkout"
[sources.fork]
backend = "build"
url = "file://{env}/{{repo}}.git"
build = "echo built >> {env}/log; mkdir -p {env}/bin; cp prog {env}/bin/prog"
[[assign]]
on = "*"
packages = ["{ref}"]
[package.prog]
{table}
"""


@pytest.fixture
def world(env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("XDG_CACHE_HOME", str(env / "cache"))
    monkeypatch.setenv("XDG_STATE_HOME", str(env / "state"))
    monkeypatch.setenv("PATH", f"{env}/bin:{os.environ['PATH']}")
    git(env, "init", "-q", "--bare", "-b", "main", "prog.git")
    git(env, "init", "-q", "-b", "main", "work")
    git(env / "work", "remote", "add", "origin", f"file://{env}/prog.git")
    commit(env, "1")
    return env


def commit(env, text, *push):  # noqa: F811
    work = env / "work"
    (work / "prog").write_text(f"#!/bin/sh\necho {text}\n")
    (work / "prog").chmod(0o755)
    git(work, "add", "prog")
    git(work, "commit", "-qm", text)
    git(work, "push", "-q", "origin", "main", *push)


def manifest(env, ref, table=""):  # noqa: F811
    (env / "per.toml").write_text(MANIFEST.format(env=env, ref=ref, table=table))


def builds(env):  # noqa: F811
    return len((env / "log").read_text().splitlines())


def test_git(world):
    manifest(world, "home:prog")
    path = world / "prog-checkout"
    assert "missing" in per(world, "status").output
    assert "git clone" in per(world, "install", "-n").output and not path.exists()
    assert per(world, "install").exit_code == 0 and "echo 1" in (path / "prog").read_text()
    assert "all 1 packages" in per(world, "status").output

    commit(world, "2")
    assert "outdated" in per(world, "status").output
    assert "all 1 packages" in per(world, "status", "-o").output
    per(world, "install")
    assert "echo 1" in (path / "prog").read_text()  # install only makes sure it is there
    (path / "untracked").touch()
    assert per(world, "upgrade").exit_code == 0 and "echo 2" in (path / "prog").read_text()

    commit(world, "3")
    (path / "prog").write_text("mine")
    r = per(world, "upgrade")
    assert r.exit_code == 1 and "1 modified): not updated" in r.output and (path / "prog").read_text() == "mine"
    git(path, "commit", "-qam", "mine")
    r = per(world, "upgrade")
    assert r.exit_code == 1 and "both have new commits" in r.output and (path / "prog").read_text() == "mine"


def test_git_in_the_way(world):
    manifest(world, "home:prog")
    path = world / "prog-checkout"
    path.mkdir()
    (path / "keep").touch()
    r = per(world, "install")
    assert r.exit_code == 1 and "no git checkout" in r.output and (path / "keep").exists()
    git(path, "init", "-q")
    git(path, "remote", "add", "origin", "https://example.org/other")
    assert "is from https://example.org/other" in per(world, "status", "-o").output


def test_git_tag(world):
    git(world / "work", "tag", "-am", "v1", "v1")
    commit(world, "2", "v1")
    manifest(world, "home:prog", 'tag = "v1"')
    path = world / "prog-checkout"
    assert per(world, "install").exit_code == 0 and "echo 1" in (path / "prog").read_text()
    assert "all 1 packages" in per(world, "status").output
    assert per(world, "upgrade").exit_code == 0 and "echo 1" in (path / "prog").read_text()


def test_build(world):
    manifest(world, "fork:prog")
    assert "missing" in per(world, "status").output
    r = per(world, "install", "-n")
    assert "git clone" in r.output and not (world / "log").exists() and not (world / "cache").exists()
    r = per(world, "install")
    assert r.exit_code == 0, r.output
    assert "echo 1" in (world / "bin" / "prog").read_text() and not (world / "dev").exists()
    assert "all 1 packages" in per(world, "status").output

    for command in ("install", "upgrade"):
        assert "already built" in per(world, command).output
    assert builds(world) == 1
    commit(world, "2")
    assert "outdated" in per(world, "status").output
    per(world, "install")
    assert builds(world) == 1
    per(world, "upgrade")
    assert builds(world) == 2 and "echo 2" in (world / "bin" / "prog").read_text()
    per(world, "install", "-f")
    assert builds(world) == 3

    (world / "bin" / "prog").unlink()
    assert "missing" in per(world, "status", "-o").output
    per(world, "install")
    assert builds(world) == 4


def test_build_follows_the_dev_clone(world):
    manifest(world, "fork:prog")
    clone = world / "dev" / "prog"
    git(world, "clone", "-q", f"file://{world}/prog.git", str(clone))
    per(world, "install")
    assert "cache" in repo.checkout(config.load(world / "per.toml", hosts.load(world / "hosts.toml")).packages["prog"]).as_posix()
    assert json.loads((world / "state/per/built/prog.json").read_text())["source"].startswith("file://")

    (clone / "prog").write_text("#!/bin/sh\necho mine\n")
    assert "should be from" in per(world, "status", "-o").output
    r = per(world, "install")
    assert "shadows" in r.output and "echo mine" in (world / "bin" / "prog").read_text()
    n = builds(world)
    assert "already built" in per(world, "install").output and builds(world) == n
    (clone / "prog").write_text("#!/bin/sh\necho more\n")
    assert "has changed since it was built" in per(world, "status", "-o").output
    per(world, "upgrade")
    assert "echo more" in (world / "bin" / "prog").read_text()

    git(clone, "commit", "-qam", "more")
    git(clone, "push", "-q", "origin", "main")
    r = per(world, "install")  # pushed, so back to the source
    assert "shadows" not in r.output
    assert json.loads((world / "state/per/built/prog.json").read_text())["source"].startswith("file://")


def test_build_tag_upstream_and_bin(world):
    git(world / "work", "tag", "-am", "v1", "v1")
    commit(world, "2", "v1")
    manifest(world, "fork:prog", f'tag = "v1"\nupstream = "file://{world}/prog.git"\nbin = "nope"')
    r = per(world, "install")
    assert r.exit_code == 1 and "no program nope" in r.output
    assert "echo 1" in (world / "bin" / "prog").read_text()
    where = world / "cache/per/src/prog"
    assert dev.git(where, "rev-parse", "--verify", "upstream/HEAD")
    manifest(world, "fork:prog", 'tag = "v1"')
    assert "all 1 packages" in per(world, "status").output


def test_failed_build_is_not_recorded(world):
    manifest(world, "fork:prog", 'build = "false"')
    r = per(world, "install")
    assert r.exit_code == 1 and "failed: prog" in r.output and not (world / "state").exists()


@pytest.mark.parametrize("ref, table, message", [
    ("home:prog", 'path = "relative"', "must be absolute"),
    ("home:prog", 'build = "x"', "build is for the build backend"),
    ("fork:prog", 'path = "~/x"', "path is for the git backend"),
])
def test_mistakes(world, ref, table, message):
    manifest(world, ref, table)
    assert message in per(world, "list").output


def test_adopt_from_cargo(world):
    manifest(world, "fork:prog")
    m = config.load(world / "per.toml", hosts.load(world / "hosts.toml"))
    (world / "cargo").mkdir()
    (world / "work" / "stage").mkdir()
    (world / "cargo" / ".crates2.json").write_text(json.dumps({"installs": {
        f"tool 1.0 (path+file://{world}/work/stage)": {},
        "crate 1.0 (registry+https://github.com/rust-lang/crates.io-index)": {}}}))
    assert adopt.find(m, "tool") == adopt.Found("fork:tool", {"repo": "prog"})
    with pytest.raises(config.ConfigError, match="mise:cargo:crate"):
        adopt.find(m, "crate")
