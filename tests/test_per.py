import shlex
import shutil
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


def complete(env, line, shell="bash"):
    """What the program answers a shell for a line, which ends where TAB is pressed."""
    words = f"per -c {env / 'per.toml'} --hosts {env / 'hosts.toml'} {line}"
    *_, last = words.split(" ")
    cword = last if shell == "fish" else str(len(words.split(" ")) - 1)
    res = CliRunner().invoke(cli, [], prog_name="per", env={
        "_PER_COMPLETE": f"{shell}_complete", "COMP_WORDS": words, "COMP_CWORD": cword})
    assert not res.stderr
    return res.output.splitlines()


def values(env, line):
    return [x.removeprefix("plain,") for x in complete(env, line) if x]


def test_complete_from_manifest(env):
    here = ["aqua:x/y", "markless", "orgface", "per", "spider"]
    assert values(env, "install ") == values(env, "upgrade ") == here
    assert values(env, "install per -n or") == ["orgface"]
    assert "per" not in values(env, "install per ")
    assert values(env, "why w") == ["wormhole"]  # though not for this host
    assert values(env, "list -H y") == ["yo", "yobox"] == values(env, "list --host=y")
    assert values(env, "adopt x --set ") == ["apps", "core"]


def test_complete_selector(env):
    assert values(env, "hosts ") == ["gui", "haiku", "home", "seat", "wcgpu0", "work", "x11", "yobox"]
    assert values(env, "on home+!s") == ["home+!seat"]
    assert values(env, "on work,ha") == ["work,haiku"]


def test_complete_dev(env):
    assert values(env, "dev ") == ["apps", "core", "markless", "orgface", "per", "spider"]
    assert complete(env, "dev -d ") == ["dir,"]


def test_complete_remote_command(env):
    assert values(env, "on home ")[:2] == ["install", "list"] and "adopt" not in values(env, "on home ")
    assert values(env, "on work install ") == ["aqua:x/y", "per"]
    assert values(env, "on work install per ") == ["aqua:x/y"]
    assert values(env, "on work list -H h") == ["haiku"]
    assert values(env, "on work adopt ") == values(env, "on nowhere install ") == []


def test_complete_installed(env, monkeypatch):
    tools = {n: uv.Tool(n, env) for n in ("herbie", "per", "other")}
    monkeypatch.setattr(uv, "installed", lambda: tools)
    with (env / "per.toml").open("a") as f:
        f.write('\n[[remove]]\non = "*"\npackages = ["uv:herbie", "cargo:gone"]\n')
    assert values(env, "remove ") == ["uv:herbie"]
    assert values(env, "on work remove ") == ["cargo:gone", "uv:herbie"]
    assert values(env, "adopt ") == ["herbie", "other"]


def test_complete_is_silent_about_trouble(env, monkeypatch):
    monkeypatch.setenv("PER_HOST", "stranger")
    assert values(env, "install ") == [] and "per" in values(env, "why ")
    (env / "per.toml").write_text("not [valid toml")
    assert values(env, "install ") == values(env, "on ") == []
    assert "install" in values(env, "ins")


def test_complete_help_per_shell(env):
    assert "plain,orgface\tuv orgface[a,b] @ git+https://github.com/me/org-cli-helper" in complete(env, "why ", "fish")
    assert [x.partition("\t")[0] for x in complete(env, "on 'home+h", "fish")] == ["plain,home+haiku", "plain,home+home"]
    zsh = complete(env, "why ", "zsh")
    assert zsh[:3] == ["plain", "aqua:x/y", "_"] and zsh[3:6] == ["plain", "markless", "build https://github.com/me/markless"]


@pytest.mark.skipif(not shutil.which("fish"), reason="needs fish")
def test_fish_values_with_commas(tmp_path):
    fake = tmp_path / "per"
    fake.write_text("#!/bin/sh\nprintf 'plain,one,two\\thelp, more\\n'\n")
    fake.chmod(0o755)
    code = CliRunner().invoke(cli, ["completions", "-s", "fish"]).output
    script = f"set -gx PATH {tmp_path} $PATH\n{code}\ncomplete -C 'per on one,'"
    out = subprocess.run(["fish", "--no-config", "-c", script], capture_output=True, text=True)
    assert (out.stdout, out.stderr) == ("one,two\thelp, more\n", "")


@pytest.mark.skipif(not shutil.which("bash"), reason="needs bash")
@pytest.mark.parametrize("pieces, line, seen, reply", [
    (["per", "remove", "uv", ":", "he"], "per remove uv:he", "uv:he", "herbie"),
    (["per", "remove", "uv", ":"], "per remove uv:", "uv:", "herbie"),
    (["per", "remove", "u"], "per remove  u", "u", "uv:herbie"),
    (["per", "remove", ""], "per remove ", "", "uv:herbie"),
    (["per", "remove", "'uv:he"], "per remove 'uv:he", "'uv:he", "uv:herbie"),
])
def test_bash_words_with_colons(tmp_path, pieces, line, seen, reply):
    fake = tmp_path / "per"
    fake.write_text('#!/bin/sh\nprintf "%s" "$COMP_WORDS" > "$0.words"\necho "$COMP_CWORD" > "$0.cword"\necho plain,uv:herbie\n')
    fake.chmod(0o755)
    code = CliRunner().invoke(cli, ["completions", "-s", "bash"]).output
    words = " ".join(map(shlex.quote, pieces))
    script = (f"{code}\nCOMP_WORDS=({words}); COMP_CWORD={len(pieces) - 1}; COMP_LINE={shlex.quote(line)}\n"
              f'_per_completion {fake}; echo "${{COMPREPLY[@]}}"')
    out = subprocess.run(["bash", "--norc", "-c", script], capture_output=True, text=True)
    assert (out.stdout.strip(), out.stderr) == (reply, "")
    assert (tmp_path / "per.words").read_text() == f"per\nremove\n{seen}"
    assert (tmp_path / "per.cword").read_text().strip() == "2"


SUBDIR = """
[sources.mine]
url = "git+https://github.com/me/{{repo}}"
[sets]
all = ["mine:mono#subdirectory=py/mono", 'mine:plain']
[[assign]]
on = "*"
packages = ["all"]
[[exclude]]
on = "yobox"
packages = ["mine:mono"]
[package.mono]
{}
"""


@pytest.mark.parametrize("more, spec", [
    ("", "git+https://github.com/me/mono#subdirectory=py/mono"),
    ('tag = "v1"', "git+https://github.com/me/mono@v1#subdirectory=py/mono"),
    ('extras = ["x"]\nrepo = "r"', "mono[x] @ git+https://github.com/me/r#subdirectory=py/mono"),
])
def test_subdirectory(env, more, spec):
    m = load(env, SUBDIR.format(more))
    p = m.on["haiku"]["mono"]
    assert p.spec == uv.install_command(p)[-1] == spec and p.subdirectory == "py/mono"
    assert "#" not in p.git[0] and p.dev.name == ("r" if "repo" in more else "mono")
    assert set(m.on["yobox"]) == {"plain"} and m.packages["plain"].subdirectory is None
    clone = uv.install_command(p, dev.Clone(p.dev, modified=1))
    assert clone[-1] == f"{p.dev}/py/mono" + ("[x]" if "extras" in more else "")


def test_subdirectory_in_a_rule_a_requirement_and_why(env):
    text = '[sources.mine]\nurl = "git+https://h/me/{repo}"\n[[assign]]\non = "*"\n' \
           'packages = ["mine:a#subdirectory=x/", "b"]\n[package.b]\nrequirement = "git+https://h/me/b#subdirectory=y"\n'
    (env / "per.toml").write_text(text)
    m = load(env)
    assert m.packages["a"].spec == "git+https://h/me/a#subdirectory=x"
    assert m.packages["b"].project(Path("/c")) == Path("/c/y")
    for ref in ("a", "mine:a#subdirectory=x"):
        assert "in the subdirectory x" in per(env, "why", ref).output


@pytest.mark.parametrize("refs, message", [
    ('"mine:a#subdirectory="', "must be a plain path"),
    ('"mine:a#subdirectory=/x"', "must be a plain path"),
    ('"mine:a#subdirectory=x/../.."', "must be a plain path"),
    ('"mine:a#subdirectory=x", "mine:a#subdirectory=y"', "elsewhere the subdirectory of a is x"),
    ('"mine:a#subdir=x"', "only #subdirectory=DIR can follow"),
    ('"pypi:a#subdirectory=x"', "needs a git source"),
    ('"mise:a#subdirectory=x"', "for the uv backend, not mise"),
])
def test_subdirectory_mistakes(env, refs, message):
    with pytest.raises(config.ConfigError) as e:
        load(env, f'[sources.mine]\nurl = "git+https://h/{{repo}}"\n[[assign]]\non = "*"\npackages = [{refs}]\n')
    assert message in str(e.value)
