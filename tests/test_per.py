import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from per import config, dev, mise, uv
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
apps = ["core", "mine:orgface", "mine:spider", "wormhole", "fork:markless"]

[[assign]]
on = "*"
packages = ["core"]
[[assign]]
on = "home+seat"
packages = ["apps"]
except = ["wormhole"]
[[exclude]]
on = "yobox"
packages = ["spider"]

[package.orgface]
repo = "org-cli-helper"
extras = ["a", "b"]
with = ["w"]
[package.wormhole]
requirement = "magic-wormhole"
"""


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("PER_HOST", "haiku")
    monkeypatch.setenv("MISE_CONFIG_DIR", str(tmp_path / "mise"))
    (tmp_path / "hosts.toml").write_text(HOSTS)
    (tmp_path / "per.toml").write_text(MANIFEST.format(dev=tmp_path / "dev"))
    return tmp_path


def load(env, text=None):
    return config.parse(text or (env / "per.toml").read_text(), Path("per.toml"), env / "hosts.toml")


def per(env, *args):
    return CliRunner().invoke(cli, ["-c", str(env / "per.toml"), "--hosts", str(env / "hosts.toml"), *args])


def names(env, host, more=""):
    m = load(env, (env / "per.toml").read_text() + more)
    return set(m.on[m.host(host).name])


def test_packages_per_host(env):
    assert names(env, "wcgpu0") == {"per", "aqua:x/y"}
    assert names(env, "haiku") == {"per", "aqua:x/y", "orgface", "spider", "markless"}
    assert names(env, "yo") == {"per", "aqua:x/y", "orgface", "markless"}
    with pytest.raises(config.ConfigError, match="hosts.toml: no host 'stranger'"):
        names(env, "stranger")


def test_except_is_local_to_its_assignment(env):
    more = '\n[[assign]]\non = "haiku"\npackages = ["wormhole"]\n'
    assert "wormhole" in names(env, "haiku", more) and "wormhole" not in names(env, "yobox", more)


def test_values_per_host(env):
    m = load(env, (env / "per.toml").read_text() + """
[[override]]
on = "yobox"
packages = ["orgface"]
tag = "v1"
extras = ["c"]
with.add = ["x"]
""")
    a, b, plain = m.on["haiku"]["orgface"], m.on["yobox"]["orgface"], m.packages["orgface"]
    assert a == plain and a.with_ == ("w",)
    assert b.spec == "orgface[c] @ git+https://github.com/me/org-cli-helper@v1" and b.with_ == ("w", "x")


def git(path, *args):
    ident = ["-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "-C", str(path), *ident, *args], check=True, capture_output=True)


def test_dev_clone_is_used_while_it_has_work(env):
    p = load(env).packages["orgface"]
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
    p = load(env, text).packages["orgface"]
    assert p.spec == "orgface[a,b] @ git+https://github.com/me/org-cli-helper@rel/1"
    assert p.dev.name == "org-cli-helper"
    lit = load(env, '[package.a]\non = "*"\nrequirement = "git+https://h/me/a#subdirectory=x"\ntag = "v1"\n').packages["a"]
    assert lit.spec == "git+https://h/me/a@v1#subdirectory=x"


def test_hosts(env, monkeypatch):
    m = load(env)
    assert list(m.host().tags) == ["home", "seat", "x11", "gui"]
    assert [h.name for h in m.select("gui+!yobox")] == ["haiku"]
    assert m.host("haiku")["destination"] == "me@haiku" and m.host("wcgpu0")["destination"] == "me2@wcgpu0"
    monkeypatch.setenv("TELI_HOST", "wcgpu0")
    assert m.host().name == "haiku"  # $PER_HOST, as `per on` gives it, goes first
    monkeypatch.delenv("PER_HOST")
    assert m.host().name == "wcgpu0" and m.is_here(m.host("wcgpu0")) and not m.is_here(m.host("yo"))


def test_unknown_key_of_a_host_is_a_warning(env):
    (env / "hosts.toml").write_text(HOSTS + 'colour = "red"\n')
    r = per(env, "hosts")
    assert r.exit_code == 0 and "colour" in r.output and "yobox" in r.output


def test_mise_file(env):
    text = """
[sets]
all = ["mise:fzf", "mise:github:me/x", "ytd", "mise:jq"]
[[assign]]
on = "*"
packages = ["all"]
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

    pkgs = list(load(env, text).on["haiku"].values())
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


def test_packages_without_sets(env):
    text = '[package.a]\non = "*"\nrequirement = "git+https://github.com/me/b"\n' \
           '[package.beets]\non = "work"\nrequirement = "beets[x]"\nwith = ["y"]\n'
    m = load(env, text)
    assert m.on["haiku"]["a"].spec == "git+https://github.com/me/b" and m.on["haiku"]["a"].dev.name == "b"
    assert uv.install_command(m.on["wcgpu0"]["beets"]) == ["uv", "tool", "install", "--with=y", "beets[x]"]
    assert "beets" not in m.on["haiku"]


@pytest.mark.parametrize("text, message", [
    ('[package.a]\nsource = "git+https://github.com/me/b"\n', "source"),
    ('[package.a]\nrequirement = "a"\n[sets]\nall = ["a"]\n[[assign]]\non = "*"\nsets = ["all"]\n', "needs packages"),
    ('[package.a]\nrequirement = "a"\n[sets]\nx = ["a"]\nall = ["@x"]\n[[assign]]\non = "*"\npackages = ["all"]\n', "@x"),
    ('[package.a]\nrequirement = "a"\n', "no package is given to any host"),
])
def test_older_format_is_an_error(env, text, message):
    with pytest.raises(config.ConfigError) as e:
        load(env, text)
    assert message in str(e.value)


@pytest.mark.parametrize("extra, message", [
    ('[[exclude]]\non = "saet"\npackages = ["per"]', "saet: not a name or tag in hosts"),
    ('[[exclude]]\non = "*"\npackages = ["pre"]', "pre: no such name"),
    ('[[assign]]\non = "*"\npackages = ["core"]\nexcept = ["nope"]', "nope: no such name"),
    ('[[assign]]\non = "*"\npackages = ["mine:markless"]', "but source is 'fork'"),
    ('[[assign]]\non = "*"\npackages = ["mien:x"]', "no 'mien' in sources"),
    ('[package.markless]\nextras = ["x"]', "extras is for the uv backend"),
    ('[package.per]\nversion = "1"', "version is for the mise backend"),
    ('[package.wormhole2]\nrequirement = "x"\ntag = "1"', "tag needs a git source"),
    ('[package.wormhole2]\nrepo = "x"', "needs a source"),
    ('[package.per]\nrequirement = "x"', "needs a source, here or as SOURCE:per in a set, or else"),
    ('[package.per]\nsorce = "x"', "unknown keys sorce"),
    ('[package.per]\ndev = 3', "dev must be a path, true or false"),
    ('[sources.s]\nurl = "x/{nme}"\n[package.p]\nsource = "s"', "no {nme} here"),
    ('[sources.s]\nbackend = "git"', "the git backend needs a url"),
    ('[[override]]\non = "yobox"\npackages = ["per"]\nversion = "1"', "version is for the mise backend"),
    ('[[remove]]\non = "*"\npackages = ["herbie"]', "say what installed it"),
    ('[[remove]]\non = "saet"\npackages = ["uv:herbie"]', "saet: not a name or tag in hosts"),
])
def test_mistakes(env, extra, message):
    with pytest.raises(config.ConfigError) as e:
        load(env, (env / "per.toml").read_text() + "\n" + extra)
    assert message in str(e.value)


def test_set_cycle(env):
    with pytest.raises(config.ConfigError, match="implies itself"):
        load(env, '[sets]\na = ["b"]\nb = ["a"]\n')


def test_why(env):
    out = per(env, "why", "spider", "-H", "yobox").output
    assert "spider at on=yobox: absent" in out
    assert "assign #2" in out and "> apps" in out and "excluded by" in out and "exclude #1" in out
    assert "repo = 'org-cli-helper'" in per(env, "why", "orgface").output
    assert "nothing gives it" in per(env, "why", "mine:spider", "-H", "wcgpu0").output
    assert "excepts it" in per(env, "why", "wormhole").output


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
    m = config.load(root / "config.toml", root / "hosts.toml")
    assert m.packages and all(m.on.values()) and not m.model.warnings
    assert "wget-spider" in m.on["hokum"] and "wget-spider" not in m.on["yobox"]


def test_completions_command(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "conf"))
    # A broken config must not stop completions from being generated.
    bad = tmp_path / "bad.toml"
    bad.write_text("not [valid toml")
    run = CliRunner().invoke

    res = run(cli, ["-c", str(bad), "completions", "-s", "bash"])
    assert res.exit_code == 0, res.output
    assert "_PER_COMPLETE=bash_complete" in res.output

    out = tmp_path / "x" / "_per"
    assert run(cli, ["completions", "-s", "zsh", "-o", str(out)]).exit_code == 0
    assert out.read_text().startswith("#compdef per")
    res = run(cli, ["completions", "-s", "zsh", "-o", str(out)])
    assert res.exit_code != 0 and "--force" in res.output
    assert run(cli, ["completions", "-s", "zsh", "-o", str(out), "-f"]).exit_code == 0

    res = run(cli, ["completions", "-s", "fish", "-i"])
    path = tmp_path / "conf" / "fish" / "completions" / "per.fish"
    assert res.exit_code == 0 and res.output.strip() == str(path)
    assert "fish_complete" in path.read_text()
    assert run(cli, ["completions", "-s", "fish", "-i"]).exit_code != 0

    res = run(cli, ["completions", "-s", "bash", "-i"])
    assert res.output.strip() == str(tmp_path / "data" / "bash-completion" / "completions" / "per")
    assert run(cli, ["completions", "-s", "zsh", "-i"]).exit_code != 0
    assert run(cli, ["completions", "-s", "bash", "-i", "-o", str(out)]).exit_code != 0


def test_completion_lists_completions():
    env = {"_PER_COMPLETE": "bash_complete", "COMP_WORDS": "per comp", "COMP_CWORD": "1"}
    res = CliRunner().invoke(cli, [], prog_name="per", env=env)
    assert "plain,completions" in res.output
