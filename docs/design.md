# per design

`per` holds the one manifest of what each of my accounts should have, and
drives uv, mise, git and builds to get there.  It does not replace them.

## Principles

- **One manifest for all hosts.** Hosts differ through tags, selectors and
  overrides, never through edited copies.  The language is teli's, as in dee and
  clones.
- **A dev clone is used while it has work.** That is, while the clone at
  `~/dev/REPO` has modified tracked files, or commits on its current branch that
  no remote has.  Otherwise the package comes from its source.  The manifest
  never says which account has which clone.
- **Releases follow the default branch**, unless `[package.NAME]` gives a `tag`.
- **per never commits or pushes.** That is for `clones` and `mygits`.
- **Generated files are per account** and stay out of vcsh.

## Files

| file | what | in vcsh |
|---|---|---|
| `~/.config/hosts.toml` | accounts, tags, ssh destinations; for all tools | yes |
| `~/.config/per/config.toml` | sources, sets, assignments, packages | yes |
| `~/.config/mise/conf.d/per.toml` | this host's mise tools, written by per | no |
| `~/.config/mise/config.toml` | ad hoc `mise use -g` | no |

## The hosts file

- An entry names **one account on one machine**, like `Host` in ssh's config.
  `hostname` gives the machine if the name does not, so one machine can have
  several entries.  The entry for this account is found by hostname and login.
- `[defaults]` gives `account` to entries without one.  With neither, ssh
  decides: `User` in its config, or else the login name on the *calling* side,
  which is wrong between accounts with different names.
- `[tags]` lets a tag imply others: `homesync.tags = ["home"]`.
- The name stays `hosts.toml`: ssh set the precedent that a "host" is a name for
  an account somewhere, and selectors and dee already say host.

teli reads this file, by the same rules for every tool that uses it.

## Resolving a host

teli does this; see its docs/initial-design.md.

1. Each `[[assign]]` whose `on` matches adds its `packages`, less its own
   `except`.  A set is a tag of packages, written by member.
2. Each matching `[[exclude]]` then removes packages.  It always wins.
3. Each matching `[[override]]` changes values of what is left.  Two that disagree
   are an error.

`per/config.py` declares the tables and their keys to teli, then turns the values
of a package on a host into what its backend needs: urls, clone paths, and which
keys go with which backend.

teli takes all of `X:NAME` after the colon as the name, so `per/config.py` takes
the end off `SOURCE:NAME#subdirectory=DIR` before teli reads the manifest.

Unknown tags, sets, sources, packages and keys are errors, except that a key of
the hosts file only gets a warning: that file may reach an account before a tool
that knows the key.

**An account that is not in the hosts file is left alone.**  It gets nothing, but per
refuses to act on that, as everything it had installed there would then be
unwanted.  For the same reason a manifest that gives no package to any host is an
error.

## Steps

1. **Done:** hosts file, selectors, sets, sources, `list`, `why`, `hosts`; the
   uv backend with dev clones.
2. **Done:** the mise backend, below.
3. **Done:** `status`, `adopt` and `per on SELECTOR COMMAND`, below.
4. **Done:** the `git` and `build` backends, below.
5. **Done:** clones, dee and per read `hosts.toml` through teli.

## mise

`per install` writes this host's tools to `conf.d/per.toml`, then runs `mise
install` on them, before uv's packages as mise may provide uv.  As tested with
mise 2026.11.14:

- `mise use -g NEW` writes to mise's `config.toml`.  For a tool already in
  `per.toml` it edits that file.  So per.toml carries a digest, and per refuses
  to overwrite an edit without `--force`.
- If both files name a tool, `config.toml` wins.  `per install` notes these, and
  the tools that only `config.toml` has.
- A `mise.toml` in the current directory changes what `mise install TOOL`
  installs, so per runs mise from `/`.

## Checkouts and forks

- **git**: a checkout at its own `path`, such as `~/scripts`.  `install` makes it;
  `upgrade` fast-forwards it, and refuses if files are modified or both sides
  have new commits.  `status` nags if work in it is left alone.
- **build**: a shell command run in the source, which must also install the
  program.  It runs in the dev clone while that has work, and otherwise in per's
  own checkout in `~/.cache/per/src`, as a clone in `~/dev` would claim I am
  working on it.  Those checkouts keep build output (1 to 1.5 GB for a large Rust program) and
  can be deleted.
- per records what it built in `~/.local/state/per/built`, and builds again only
  if the source, tag, command, commit or uncommitted changes differ, or the
  program is gone.  `install` does not look for new commits; `upgrade` does.
- `upstream` adds that remote to per's checkout, as `bvcargo` needs it to count
  the fork's own commits.
- They come after mise and uv, git first: builds use mise's Rust and
  `~/scripts/bvcargo`.

## Removal

A package is unwanted here if either holds:

- **per installed it and the manifest no longer gives it to this host.**  Each
  account has a ledger, `~/.local/state/per/installed.json`, of what `install`
  and `upgrade` handled, and the records of what per built.  Dropping a package
  from the manifest, or excluding it here, is then enough.
- **A `[[remove]]` table names it**, by installer: `uv:NAME`, `mise:TOOL` or
  `cargo:CRATE`.  This is for what per did not install, or did before it kept a
  ledger.  It can go once every host has run `per remove`.

What neither covers is only reported.  `per status` lists what is unwanted and
`per remove` uninstalls it, after asking.

- A wanted package is kept even if `[[remove]]` names it; status says so.
- mise tools go with `mise prune TOOL`, which keeps versions that a project's
  config asks for or a process is running.
- uv deletes a tool's commands even if another tool has since taken them over.
  per restores those links.  status also reports commands in several tools, and
  packages whose project has another name than the manifest gives.
- For a build, per's checkout is deleted, and the crate uninstalled if per built
  it.  Dev clones and `git` checkouts are never deleted.

## Status

`per status` changes nothing.  It compares the manifest with:

- **uv's receipts**: source, revision, extras, `with` and Python.  Whether a git
  tool is outdated is decided by comparing its commit with `git ls-remote`, as
  `uv tool list --outdated` looks up git tools on PyPI by name and finds
  unrelated projects.
- **mise**: whether `per.toml` is current, then `mise ls` and `mise outdated`.
- **dev clones**: see below.
- **what else is installed** by uv, cargo or in mise's own config.

`per adopt` writes a package to a set as it is installed here.  A tool run from a
clone is added by its origin, never by path.  It edits the manifest in place,
and only if the result is valid.

## Other hosts

`per on SELECTOR COMMAND` runs per at each host's ssh destination, all at once.
Each uses its own manifest and clones, and gets the caller's digest of the
manifest and hosts file so that it can say if they differ.  `PER_HOST` tells it
which entry it is.  `adopt` is refused, as the manifest is shared.

## Stale dev clones

The problem: a clone made for development stays the installed version long
after the work is done, and the work is never released.

**Recommendation: per nags, mygits releases.**

| part | where | why |
|---|---|---|
| notice and nag (done) | `per status`, `per status --stale` | only per knows a tool is running from a clone and what it would be otherwise |
| tag and publish | new `mygits release` | it already knows remotes, unpushed work, policy and forges |
| flavor and version | `pkg-info show --json` | already does it for Python, Rust and others |
| fork versions | `bvcargo` | derives `X.Y.ZbvN` from history, so forks need a push, not a tag |
| go back to the source | new `per retire NAME` | it is an install change, then a removal |

A separate tool would have to relearn what both already know.

- **Which clones.** One in use (see Principles) needs a commit, a push or both.
  A clean, pushed one is not used, and can go with no release needed.
- **Clock.** Idle time: since the latest of the last commit, the newest change to
  a modified file, and the making of the clone.  Nag after `nag_days`, by
  default 7.  Install time
  does not work, as `uv tool upgrade` rewrites uv's receipt even when nothing
  changed.
- **Releases** are a separate, softer reminder: commits since the last tag, or
  no tag at all.  Installs follow the default branch, so tags are a record.
- **`per retire`** refuses if anything exists only in the clone: changed or
  untracked files, stashes, or commits on any branch that no remote has.  It
  installs from the source first, then removes the clone, as a tool whose
  clone is gone does not run.
