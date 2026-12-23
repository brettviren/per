# per design

`per` holds the one manifest of what each of my accounts should have, and
drives uv, mise, git and builds to get there.  It does not replace them.

## Principles

- **One manifest for all hosts.** Hosts differ through tags and selectors
  (dee's grammar), never through edited copies.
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

`per/hosts.py` and `per/select.py` import nothing else from per.  They should
become a small package of their own when dee starts to use the file.  With
defaults, implied tags and finding the local account, the rules are now too many
to keep the same in two copies, and clones and mygits could use it too.

## Resolving a host

1. Each `[[assign]]` whose `on` matches adds its `sets` and `packages`, less
   its own `except`.
2. Each matching `[[exclude]]` then removes packages.  It always wins.

Unknown tags, sets, sources, packages and keys are errors.  A config with only
`[package]` tables (the old format) applies to every host.

## Steps

1. **Done:** hosts file, selectors, sets, sources, `list`, `why`, `hosts`; the
   uv backend with dev clones.
2. **Done:** the mise backend, below.
3. **`status`, `adopt` and remote hosts.**
   - `status`: missing, wrong source (dev or release), outdated, clone gone,
     and *untracked*: things uv, mise or cargo installed that the manifest
     does not know, as candidates for `per adopt NAME --set SET`.
   - `--on SELECTOR` runs the command on each matching host as `ssh DEST per
     ...`.  The far per reads its own manifest and sees its own clones; status
     warns if the manifests differ.
4. **`git` and `build` backends**, for `~/scripts` and forks (markless,
   claude-history, with `bvcargo install`).
5. **clones** takes hosts, and perhaps repos, from these files.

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

## Stale dev clones

The problem: a clone made for development stays the installed version long
after the work is done, and the work is never released.

**Recommendation: per nags, mygits releases.**

| part | where | why |
|---|---|---|
| notice and nag | `per status` | only per knows a tool is running from a clone and what it would be otherwise |
| tag and publish | new `mygits release` | it already knows remotes, unpushed work, policy and forges |
| flavor and version | `pkg-info show --json` | already does it for Python, Rust and others |
| fork versions | `bvcargo` | derives `X.Y.ZbvN` from history, so forks need a push, not a tag |
| go back to the source | new `per retire NAME` | it is an install change, then a removal |

A separate tool would have to relearn what both already know.

- **Which clones.** One in use (see Principles) needs a commit, a push or both.
  A clean, pushed one is not used, and can go with no release needed.
- **Clock.** Idle time: since the later of the last commit and the newest
  change to a modified file.  Nag after 7 days (configurable).  Install time
  does not work, as `uv tool upgrade` rewrites uv's receipt even when nothing
  changed.
- **Releases** are a separate, softer reminder: commits since the last tag, or
  no tag at all.  Installs follow the default branch, so tags are a record.
- **`per retire`** refuses if anything exists only in the clone: changed or
  untracked files, stashes, or commits on any branch that no remote has.  It
  installs from the source first, then removes the clone, as a tool whose
  clone is gone does not run.
