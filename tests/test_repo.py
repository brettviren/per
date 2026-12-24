import json
import os
import subprocess

import pytest

from per import adopt, config, dev, repo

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
    assert "cache" in repo.checkout(config.load(world / "per.toml", world / "hosts.toml").packages["prog"]).as_posix()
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
    m = config.load(world / "per.toml", world / "hosts.toml")
    (world / "cargo").mkdir()
    (world / "work" / "stage").mkdir()
    (world / "cargo" / ".crates2.json").write_text(json.dumps({"installs": {
        f"tool 1.0 (path+file://{world}/work/stage)": {},
        "crate 1.0 (registry+https://github.com/rust-lang/crates.io-index)": {}}}))
    assert adopt.find(m, "tool") == adopt.Found("fork:tool", {"repo": "prog"})
    with pytest.raises(config.ConfigError, match="mise:cargo:crate"):
        adopt.find(m, "crate")


def test_dev(world):
    (world / "per.toml").write_text(f"""
[sources.mine]
url = "git+file://{world}/{{repo}}"
[sets]
all = ["some", "pypi:plain", "mise:aqua:x/y"]
some = ["mine:prog", "mine:gone"]
[[assign]]
on = "*"
packages = ["all"]
[package.prog]
repo = "prog.git"
tag = "v1"
""")
    ws = world / "ws"
    r = per(world, "dev", "-d", str(ws), "-n", "all")
    assert r.exit_code == 0 and "git clone" in r.output and not ws.exists()
    r = per(world, "dev", "-d", str(ws), "prog", "nope")
    assert r.exit_code == 1 and "nope: not a name or tag in packages" in r.output and not ws.exists()

    r = per(world, "dev", "-d", str(ws), "all")
    assert r.exit_code == 1 and "failed: gone\n" in r.output
    assert "plain: skipped" in r.output and "aqua:x/y: skipped" in r.output
    assert dev.git(ws / "prog", "branch", "--show-current").strip() == "main"  # the tag is for installing
    file = ws / ".bwrap-cwd"
    text = file.read_text()
    assert "~/.config/prog" in text and "gone" not in text and "plain" not in text

    (ws / "prog" / "prog").write_text("mine")
    r = per(world, "dev", "-d", str(ws), "mine:prog")
    assert r.exit_code == 0 and "is there" in r.output and "wrote" not in r.output
    assert file.read_text() == text and (ws / "prog" / "prog").read_text() == "mine"

    git(ws / "prog", "remote", "set-url", "origin", "https://example.org/other")
    assert "should be from" in per(world, "dev", "-d", str(ws), "prog").output


def test_dev_sandbox_file(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".config" / "a").mkdir(parents=True)
    file = tmp_path / ".bwrap-cwd"
    file.write_text("BWRAP_RW+=( /mine )")
    assert dev.write_sandbox(tmp_path, ["a"]) == file
    assert dev.write_sandbox(tmp_path, ["a", "b c"]) == file
    assert dev.write_sandbox(tmp_path, ["a"]) is None
    # as bwrap-cwd does; b has no directory, and that must not stop it
    script = 'set -euo pipefail; BWRAP_RW=(); source "$1"; printf "%s\\n" "${BWRAP_RW[@]}"'
    out = subprocess.run(["bash", "-c", script, "-", str(file)], capture_output=True, text=True, check=True).stdout
    assert out.split() == ["/mine", f"{tmp_path}/.config/a"]
