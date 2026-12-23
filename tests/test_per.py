import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from per import config, dev, hosts, mise, uv
from per.__main__ import cli

HOSTS = """
[defaults]
account = "me"
[tags]
seat.tags = ["x11"]
x11.tags = ["gui"]
[hosts.haiku]
tags = ["home", "seat"]
[hosts.yobox]
tags = ["home", "seat"]
aliases = ["yo"]
[hosts.wcgpu0]
tags = ["work"]
account = "me2"
"""

MANIFEST = """
dev = "{dev}"
[sources.mine]
url = "git+https://github.com/me/{{repo}}"
[sources.fork]
backend = "build"
build = "make install"
url = "https://github.com/me/{{repo}}"

[sets]
core = ["mine:per", "mise:aqua:x/y"]
tools = ["@core", "mine:orgface", "mine:spider", "wormhole", "fork:markless"]

[[assign]]
on = "*"
sets = ["core"]
[[assign]]
on = "home+seat"
sets = ["tools"]
except = ["wormhole"]
[[exclude]]
on = "yobox"
packages = ["spider"]

[package.orgface]
repo = "org-cli-helper"
extras = ["a", "b"]
with = ["w"]
[package.wormhole]
source = "magic-wormhole"
"""


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("PER_HOST", "haiku")
    monkeypatch.setenv("MISE_CONFIG_DIR", str(tmp_path / "mise"))
    (tmp_path / "hosts.toml").write_text(HOSTS)
    (tmp_path / "per.toml").write_text(MANIFEST.format(dev=tmp_path / "dev"))
    return tmp_path


def load(env, text=None):
    hs = hosts.load(env / "hosts.toml")
    return hs, config.parse(text or (env / "per.toml").read_text(), Path("per.toml"), hs)


def per(env, *args):
    return CliRunner().invoke(cli, ["-c", str(env / "per.toml"), "--hosts", str(env / "hosts.toml"), *args])


def names(env, host):
    hs, m = load(env)
    return set(m.resolve(hs.get(host)).packages)


def test_resolve_per_host(env):
    assert names(env, "wcgpu0") == {"per", "aqua:x/y"}
    assert names(env, "haiku") == {"per", "aqua:x/y", "orgface", "spider", "markless"}
    assert names(env, "yo") == {"per", "aqua:x/y", "orgface", "markless"}
    assert names(env, "stranger") == {"per", "aqua:x/y"}  # only "*"


def test_except_is_local_to_its_assignment(env):
    text = (env / "per.toml").read_text() + '\n[[assign]]\non = "haiku"\npackages = ["wormhole"]\n'
    hs, m = load(env, text)
    assert "wormhole" in m.resolve(hs.get("haiku")).packages
    assert "wormhole" not in m.resolve(hs.get("yobox")).packages


def git(path, *args):
    ident = ["-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "-C", str(path), *ident, *args], check=True, capture_output=True)


def test_dev_clone_is_used_while_it_has_work(env):
    p = load(env)[1].packages["orgface"]
    clone = env / "dev" / "org-cli-helper"
    clone.mkdir(parents=True)
    assert dev.look(p) is None  # a directory that is no git clone
    git(env, "init", "-q", "--bare", "up.git")
    git(clone, "init", "-q")
    assert dev.in_use(p).problem  # no commits: git cannot say, so keep it

    (clone / "f").write_text("1")
    git(clone, "add", "f")
    git(clone, "commit", "-qm", "1")
    git(clone, "remote", "add", "origin", str(env / "up.git"))
    c = dev.in_use(p)
    assert c.unpushed == 1
    assert uv.install_command(p, c) == ["uv", "tool", "install", "--with=w", "--editable", f"{clone}[a,b]"]
    assert "1 unpushed) shadows" in per(env, "install", "-n", "orgface").output

    git(clone, "push", "-q", "origin", "HEAD")
    (clone / "untracked").write_text("")
    assert dev.look(p) and not dev.in_use(p)
    assert uv.install_command(p)[-1] == "orgface[a,b] @ git+https://github.com/me/org-cli-helper"
    r = per(env, "install", "-n", "orgface")
    assert "shadows" not in r.output and "org-cli-helper'" in r.output

    (clone / "f").write_text("2")
    assert dev.in_use(p).modified == 1


def test_tag(env):
    text = (env / "per.toml").read_text().replace('repo = "org-cli-helper"', 'repo = "org-cli-helper"\ntag = "rel/1"')
    p = load(env, text)[1].packages["orgface"]
    assert p.spec == "orgface[a,b] @ git+https://github.com/me/org-cli-helper@rel/1"
    assert p.dev.name == "org-cli-helper"
    lit = load(env, '[package.a]\nsource = "git+https://h/me/a#subdirectory=x"\ntag = "v1"\n')[1].packages["a"]
    assert lit.spec == "git+https://h/me/a@v1#subdirectory=x"


def test_tags_imply_tags_and_defaults(env):
    hs, _ = load(env)
    assert hs.get("haiku").tags == ["home", "seat", "x11", "gui"]
    assert [h.name for h in hs.select(hs.selector("gui+!yobox", ""))] == ["haiku"]
    assert hs.get("haiku").destination == "me@haiku" and hs.get("wcgpu0").destination == "me2@wcgpu0"


def test_two_accounts_on_one_machine(env, monkeypatch):
    monkeypatch.delenv("PER_HOST")
    hs = hosts.parse({"hosts": {
        "gpu": {"account": "a", "tags": ["x"]},
        "gpu-b": {"hostname": "gpu.example.org", "account": "b"},
        "any": {},
    }}, Path("h"))
    monkeypatch.setattr(hosts.socket, "gethostname", lambda: "gpu.example.org")
    for login, name in (("a", "gpu"), ("b", "gpu-b")):
        monkeypatch.setattr(hosts, "login_name", lambda: login)
        assert hs.get().name == name
    monkeypatch.setattr(hosts, "login_name", lambda: "c")
    assert not hs.get().declared
    monkeypatch.setattr(hosts.socket, "gethostname", lambda: "any")
    assert hs.get().declared  # no account given fits any login
    assert hs.get("gpu-b").destination == "b@gpu.example.org"


@pytest.mark.parametrize("data, message", [
    ({"tags": {"a": {"tags": ["b"]}, "b": {"tags": ["a"]}}}, "implies itself"),
    ({"defaults": {"id": 1}}, "unknown keys"),
    ({"hosts": {"a": {"account": "x"}, "b": {"hostname": "a", "account": "x"}}}, "same account"),
    ({"hosts": {"a": {"tags": "x"}}}, "list of strings"),
])
def test_hosts_mistakes(data, message):
    with pytest.raises(hosts.HostsError, match=message):
        hosts.parse(data, Path("h"))


def test_mise_file(env):
    text = """
[sets]
all = ["mise:fzf", "mise:github:me/x", "ytd", "mise:jq"]
[[assign]]
on = "*"
sets = ["all"]
except = ["github:me/x"]
[package.ytd]
source = "mise"
options = { rename_exe = "ytd" }
[package.jq]
version = "1.7"
"""
    (env / "per.toml").write_text(text)
    path = mise.tools_file()
    assert "would write" in per(env, "install", "-n").output and not path.exists()

    m = load(env, text)[1]
    pkgs = list(m.resolve(hosts.Host("h")).packages.values())
    assert mise.write(pkgs) and not mise.write(pkgs)
    want = {"fzf": "latest", "jq": "1.7", "ytd": {"version": "latest", "rename_exe": "ytd"}}
    assert mise._tools(path) == want == mise.wanted(pkgs)

    # the manifest changed: just rewrite
    assert mise.write(pkgs[:1]) and mise.write(pkgs)
    # `mise use -g jq@1.8` edited our file
    path.write_text(path.read_text().replace("1.7", "1.8"))
    r = per(env, "install", "-n")
    assert r.exit_code == 1 and "jq: 1.8 there, 1.7 in the manifest" in r.output and "$ mise" not in r.output
    assert mise.write(pkgs, force=True) and mise._tools(path) == want

    (env / "mise" / "config.toml").write_text('[tools]\njq = "1"\ngum = "2"\n')
    r = per(env, "install", "-n")
    assert r.exit_code == 0 and "$ mise -C / install" in r.output
    assert "and wins: jq\n" in r.output and "not in the manifest: gum\n" in r.output


@pytest.mark.parametrize("url, name", [
    ("git+https://github.com/me/x", "x"), ("git@github.com:me/x.git", "x"), ("host:x.git", "x"),
    ("git+https://github.com/me/x.git@v1", "x"), ("git+https://h/me/x#subdirectory=y", "x"),
])
def test_repo_name(url, name):
    assert config.repo_name(url) == name


def test_old_config_applies_everywhere(env):
    text = '[package.a]\nsource = "git+https://github.com/me/b"\n[package.beets]\nsource = "beets[x]"\nwith = ["y"]\n'
    hs, m = load(env, text)
    got = m.resolve(hs.get("wcgpu0")).packages
    assert got["a"].spec == "git+https://github.com/me/b" and got["a"].dev.name == "b"
    assert uv.install_command(got["beets"]) == ["uv", "tool", "install", "--with=y", "beets[x]"]


@pytest.mark.parametrize("extra, message", [
    ('[[exclude]]\non = "saet"\npackages = ["per"]', "saet: not a host or tag"),
    ('[[exclude]]\non = "*"\npackages = ["pre"]', "pre: no such package"),
    ('[[assign]]\non = "*"\nsets = ["core"]\nexcept = ["nope"]', "nope: no such package"),
    ('[[assign]]\non = "*"\nsets = ["nope"]', "no such set @nope"),
    ('[[assign]]\non = "*"\npackages = ["mine:markless"]', "comes from both"),
    ('[[assign]]\non = "*"\npackages = ["mien:x"]', "no source named 'mien'"),
    ('[package.markless]\nextras = ["x"]', "extras is for the uv backend"),
    ('[package.per]\nversion = "1"', "version is for the mise backend"),
    ('[package.wormhole2]\nsource = "x"\ntag = "1"', "tag needs a git source"),
    ('[package.per]\nsorce = "x"', "unknown keys ['sorce']"),
])
def test_mistakes(env, extra, message):
    with pytest.raises(config.ConfigError) as e:
        load(env, (env / "per.toml").read_text() + "\n" + extra)
    assert message in str(e.value)


def test_set_cycle(env):
    with pytest.raises(config.ConfigError, match="includes itself"):
        load(env, '[sets]\na = ["@b"]\nb = ["@a"]\n')


def test_why(env):
    out = per(env, "why", "spider", "-H", "yobox").output
    assert "spider: no, on yobox" in out
    assert 'assign #2 on "home+seat" > @tools' in out and 'excluded by exclude #1 on "yobox"' in out
    assert "nothing assigns it" in per(env, "why", "mine:spider", "-H", "wcgpu0").output
    assert "excepted" in per(env, "why", "wormhole").output


def test_commands(env):
    r = per(env, "install", "-n")
    assert r.exit_code == 0 and "git+https://github.com/me/per" in r.output
    assert "&& sh -c 'make install'" in r.output and "git clone https://github.com/me/markless" in r.output
    assert per(env, "install", "-n", "wormhole").exit_code == 1  # not for this host
    assert "me2@wcgpu0" in per(env, "hosts", "work").output
    assert per(env, "list", "-H", "nowhere").exit_code == 1


def test_one_failure_does_not_stop_the_rest(env, monkeypatch):
    ran = []

    class Result:
        returncode = 1

    monkeypatch.setattr("per.__main__.subprocess.run", lambda cmd: ran.append(cmd) or Result)
    r = per(env, "upgrade", "aqua:x/y", "per", "orgface", "spider")
    assert len(ran) == 4 and r.exit_code == 1 and "failed: mise, per" in r.output


def test_examples_load():
    root = Path(__file__).parent.parent / "examples"
    hs = hosts.load(root / "hosts.toml")
    assert hs.hosts and config.load(root / "config.toml", hs).packages
