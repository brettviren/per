"""Running per on other accounts, over ssh."""

from __future__ import annotations

import shlex
import subprocess
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

from teli import Entity

from per.config import ENV_HOST

ENV_DIGEST = "PER_ASKED_WITH"  # the caller's digest of its manifest and hosts file
SSH = ("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=30")
SSH_FAILED = 255
# As in an interactive shell of mine; ssh gives a shorter PATH.
SCRIPT = 'PATH="$HOME/.local/share/mise/shims:$HOME/.local/bin:$PATH"; export PATH; exec env "$@"'


def command(host: Entity, args: list[str], digest: str, local: bool) -> list[str]:
    env = [f"{ENV_HOST}={host.name}", f"{ENV_DIGEST}={digest}"]
    if local:
        return ["env", *env, "per", *args]
    # sh, as the login shell may be fish
    return [*SSH, host["destination"], "--", shlex.join(["sh", "-c", SCRIPT, "sh", *env, "per", *args])]


def run(hosts: list[Entity], args: list[str], digest: str, here: str | None) -> Iterator[tuple[Entity, int, str]]:
    """Run per on all hosts at once; yields host, exit code and output, in order."""

    def one(h: Entity) -> tuple[Entity, int, str]:
        cmd = command(h, args, digest, h.name == here)
        try:
            r = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        except OSError as e:
            return h, 127, str(e)
        return h, r.returncode, r.stdout

    with ThreadPoolExecutor(16) as pool:
        yield from pool.map(one, hosts)
