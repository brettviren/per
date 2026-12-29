import json
import os
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from per import adopt, config, dev, fleet, mise, status, uv
from per.__main__ import cli

from test_per import git

MANIFEST = """# top comment
dev = "{dev}"
[sources.mine]
url = "git+https://github.com/me/{{repo}}"
[sets]
all = [
    "mine:a",  # the first
    "wormhole",
]
other = ["mine:elsewhere"]
[[assign]]
on = "*"
packages = ["all"]

# about wormhole
[package.wormhole]
requirement = "wormhole[x]"
with = ["y>=1", "git+https://github.com/Me/z.git"]
"""


@pytest.fixture
def env(tmp_path, monkeypatch):
    for k, v in {"PER_HOST": "h", "UV_TOOL_DIR": tmp_path / "uv", "MISE_CONFIG_DIR": tmp_path / "mise",
                 "CARGO_HOME": tmp_path / "cargo"}.items():
        monkeypatch.setenv(k, str(v))
    (tmp_path / "hosts.toml").write_text('[hosts.h]\n[hosts.far]\naccount = "me"\n')
    (tmp_path / "per.toml").write_text(MANIFEST.format(dev=tmp_path / "dev"))
    return tmp_path


def per(env, *args):
    return CliRunner().invoke(cli, ["-c", str(env / "per.toml"), "--hosts", str(env / "hosts.toml"), *args])


def tool(env, name, first="", rest="", commit=None):
    d = env / "uv" / name
    (d / "bin").mkdir(parents=True, exist_ok=True)
    (d / "bin" / "python").touch()
    (d / "uv-receipt.toml").write_text(f'[tool]\nrequirements = [{{ name = "{name}"{first} }}{rest}]\n')
    if commit:
        info = d / "lib/python3.12/site-packages" / f"{name}-1.0.dist-info"
        info.mkdir(parents=True)
        (info / "direct_url.json").write_text(json.dumps({"url": "u", "vcs_info": {"commit_id": commit}}))


WORMHOLE = ', extras = ["x"]', ', { name = "y" }, { name = "z", git = "https://github.com/me/z" }'


def clone(env, name="a", when="2020-01-01T00:00:00"):
    """A pushed clone, long idle."""
    up, path = env / f"{name}.git", env / "dev" / name
    path.mkdir(parents=True)
    git(env, "init", "-q", "--bare", str(up))
    git(path, "init", "-q")
    (path / "f").write_text("1")
    git(path, "add", "f")
    os.environ["GIT_COMMITTER_DATE"] = when
    try:
        git(path, "commit", "-qm", "1")
    finally:
        del os.environ["GIT_COMMITTER_DATE"]
    git(path, "remote", "add", "origin", str(up))
    git(path, "push", "-q", "origin", "HEAD")
    os.utime(path / ".git" / "description", (0, 0))
    return path


def test_all_as_it_should_be(env):
    tool(env, "a", ', git = "https://github.com/me/a"')
    tool(env, "wormhole", *WORMHOLE)
    assert "all 2 packages are as the manifest says" in per(env, "status", "-o").output


def test_differences(env):
    tool(env, "a", ', editable = "/nowhere"')
    tool(env, "wormhole")
    tool(env, "elsewhere", ', git = "https://github.com/me/elsewhere"')
    tool(env, "stranger")
    (env / "uv" / "junk").mkdir()
    out = per(env, "status", "-o").output
    assert "its source /nowhere is gone" in out
    assert "extras [], not ['x']" in out and "'y'" in out
    assert "elsewhere" in out and "not meant for this host" in out
    assert "from uv: junk (broken), stranger" in out


@pytest.mark.parametrize("first, text", [
    (', git = "https://github.com/me/a?rev=v1"', "a@v1, but should be from"),
    ("", "from PyPI, but should be from"),
    (', editable = "{env}"', "but should be from https"),
])
def test_wrong_source(env, first, text):
    tool(env, "a", first.replace("{env}", str(env)))
    assert text in per(env, "status", "-o").output


def test_outdated_compares_commits(env, monkeypatch):
    path = clone(env)
    head = dev.git(path, "rev-parse", "HEAD").strip()
    url = f"file://{env}/a.git"
    git(env / "a.git", "symbolic-ref", "HEAD", "refs/heads/" + dev.git(path, "branch", "--show-current").strip())
    pkg = config.Package("a", "uv", "s", url, git=(url, None))
    tool(env, "a", commit=head)
    assert uv.outdated(pkg, uv.installed()["a"]) is None
    tool(env, "b", commit="0" * 40)
    assert "the default branch is at " + head[:9] in uv.outdated(pkg, uv.installed()["b"])
    git(path, "tag", "-a", "v1", "-m", "v1")  # annotated: the tag is not the commit
    git(path, "push", "-q", "origin", "v1")
    tagged = config.Package("a", "uv", "s", url, git=(url, "v1"))
    assert uv.outdated(tagged, uv.installed()["a"]) is None
    with pytest.raises(RuntimeError, match="no v2"):
        uv.outdated(config.Package("a", "uv", "s", url, git=(url, "v2")), uv.installed()["a"])


def test_nags(env):
    path = clone(env)
    out = per(env, "status", "-s").output
    assert "unused clone" in out and "is all pushed (never tagged)" in out
    (path / "new").touch()
    assert "still has 1 untracked" in per(env, "status", "-s").output

    (path / "f").write_text("2")  # just now, so no longer idle
    assert per(env, "status", "-s").output == ""
    os.utime(path / "f", (0, 0))
    out = per(env, "status", "-s").output
    assert "stale clone" in out and "1 modified, idle" in out and "commit and push it" in out
    # a clone made today is not stale, however old its commits
    os.utime(path / ".git" / "description")
    assert per(env, "status", "-s").output == ""


def test_nag_days(env):
    clone(env)
    text = (env / "per.toml").read_text()
    (env / "per.toml").write_text("nag_days = 99999\n" + text)
    assert per(env, "status", "-s").output == ""
    (env / "per.toml").write_text("nag_days = true\n" + text)
    assert "nag_days must be" in per(env, "status").output


def test_mise_status(env, monkeypatch):
    p = config.Package("fzf", "mise", "mise", "fzf")
    assert "not written yet" in status.check_mise([p], True)[0].text
    mise.write([p])
    said = {"ls": {}, "outdated": {}}
    monkeypatch.setattr(status, "mise_json", lambda cmd: said[cmd])
    assert [i.kind for i in status.check_mise([p], False)] == ["missing"]
    said["ls"] = {"fzf": [{"active": True, "installed": True}]}
    assert status.check_mise([p], False) == []
    said["outdated"] = {"fzf": {"current": "1", "latest": "2"}}
    assert status.check_mise([p], False)[0].text == "1, but 2 is out"
    mise.tools_file().write_text(mise.tools_file().read_text().replace("latest", "1"))
    assert "edited by hand" in status.check_mise([p], True)[0].text


def test_adopt(env):
    tool(env, "b", ', extras = ["q"], git = "https://github.com/me/b"')
    tool(env, "c", ', specifier = ">=2"')
    tool(env, "d")
    path = clone(env, "e")
    git(path, "remote", "set-url", "origin", "git@github.com:me/e-repo.git")
    tool(env, "e", f', editable = "{path}"')
    (env / "mise").mkdir()
    (env / "mise" / "config.toml").write_text('[tools]\n"aqua:x/y" = "1"\ngum = "latest"\n')
    before = (env / "per.toml").read_text()
    args = ("adopt", "b", "c", "d", "e", "aqua:x/y", "gum", "mise:new", "--set", "all")
    assert per(env, *args, "-n").exit_code == 0 and (env / "per.toml").read_text() == before
    r = per(env, *args)
    assert r.exit_code == 0, r.output
    text = (env / "per.toml").read_text()
    assert "# top comment" in text and '"mine:a",  # the first' in text and "# about wormhole" in text
    m = config.load(env / "per.toml", env / "hosts.toml")
    assert m.packages["b"].spec == "b[q] @ git+https://github.com/me/b"
    assert m.packages["c"].spec == "c>=2" and m.packages["d"].source == "pypi"
    assert m.packages["e"].git == ("https://github.com/me/e-repo", None) and m.packages["e"].source == "mine"
    assert m.packages["aqua:x/y"].version == "1" and m.packages["gum"].version == "latest"
    assert "new" in m.on["h"]
    # what was adopted now matches what is installed
    assert uv.mismatch(uv.installed()["b"], m.packages["b"], None) is None
    assert uv.mismatch(uv.installed()["c"], m.packages["c"], None) is None


@pytest.mark.parametrize("args, message", [
    (("a", "--set", "all"), "a: neither uv"),
    (("mine:a", "--set", "all"), "already in the manifest"),
    (("mine:q", "--set", "nope"), "no set 'nope'; there are all, other"),
])
def test_adopt_mistakes(env, args, message):
    r = per(env, "adopt", *args)
    assert r.exit_code == 1 and message in r.output


@pytest.mark.parametrize("shell", ["sh", "fish"])
def test_on(env, monkeypatch, shell):
    if subprocess.run(["which", shell], capture_output=True).returncode:
        pytest.skip(f"no {shell}")
    bin_ = env / "bin"
    bin_.mkdir()
    # like ssh: join the words after the destination, and give them to the login shell
    (bin_ / "ssh").write_text('#!/bin/sh\nwhile [ "$1" != -- ]; do dest=$1; shift; done; shift\n'
                              f'[ "$dest" = me@far ] || exit 255\nexec {shell} -c "$*"\n')
    (bin_ / "per").write_text('#!/bin/sh\necho "host=$PER_HOST asked=${PER_ASKED_WITH:+yes}"; printf "<%s>" "$@"\n')
    for f in bin_.iterdir():
        f.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}:{os.environ['PATH']}")
    monkeypatch.setenv("HOME", str(env))
    r = per(env, "on", "*", "why", "a b", "$HOME 'q'", "-n")
    assert r.exit_code == 0, r.output
    assert "== h\nhost=h asked=yes" in r.output and "== far\nhost=far asked=yes" in r.output
    assert r.output.count("<why><a b><$HOME 'q'><-n>") == 2
    assert "only status, install" in per(env, "on", "*", "adopt", "x").output


def test_on_reports_failures(env, monkeypatch):
    done = {"h": 3, "far": fleet.SSH_FAILED}
    monkeypatch.setattr(fleet, "run", lambda hs, *a: ((h, done[h.name], "out") for h in hs))
    r = per(env, "on", "*", "status")
    assert r.exit_code == 1 and "far (ssh failed)" in r.output
    assert "not reached: far" in r.output and "failed on: h" in r.output


def test_a_different_manifest_is_noticed(env, monkeypatch):
    monkeypatch.setenv(fleet.ENV_DIGEST, "other")
    assert "not the one where you ran per" in per(env, "list").output


def test_adopt_into_a_set_with_values(env):
    text = (env / "per.toml").read_text().replace('other = ["mine:elsewhere"]\n', "") + '[sets.other]\nwith = ["w"]\n'
    (env / "per.toml").write_text(text)
    assert per(env, "adopt", "mine:q", "--set", "other").exit_code == 0
    assert config.load(env / "per.toml", env / "hosts.toml").packages["q"].with_ == ("w",)


def test_subdirectory(env):
    url = "https://github.com/me/mono"
    tool(env, "sub", f', git = "{url}?subdirectory=py%2Fsub&rev=rel%2F1"')
    tool(env, "other", f', git = "{url}?subdirectory=other"')
    path = clone(env, "e")
    git(path, "remote", "set-url", "origin", "git@github.com:me/e.git")
    (path / "in").mkdir()
    tool(env, "e", f', editable = "{path}/in"')
    r = per(env, "adopt", "sub", "e", "--set", "all")
    assert r.exit_code == 0 and '"mine:sub#subdirectory=py/sub"' in r.output, r.output
    m = config.load(env / "per.toml", env / "hosts.toml")
    sub, e, tools = m.packages["sub"], m.packages["e"], uv.installed()
    assert sub.git == (url, "rel/1") and sub.subdirectory == "py/sub" and e.subdirectory == "in"
    assert uv.mismatch(tools["sub"], sub, None) is None
    assert uv.mismatch(tools["e"], e, dev.look(e)) is None
    assert "mono#subdirectory=other, but should be from " in uv.mismatch(tools["other"], sub, None)
    # another project of the same repository is not this one under another name
    del tools["sub"]
    assert uv.other_name(sub, tools) is None
