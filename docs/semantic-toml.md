# Idea: a semantic layer over TOML

Status: an idea, not a plan.  Nothing here is implemented.

## Why

per, dee, clones and mygits each have a TOML file that says "these things, on
those hosts".  Each has grown its own version of the same few concepts, as
plain TOML has none of them:

| concept | per | dee | clones | mygits |
|---|---|---|---|---|
| host and account inventory | `hosts.toml` | `[hosts]` | `[accounts]` | `hosts = [...]` |
| choosing hosts | `on = "home+!yobox"` | `on`, `from`, `to` | account lists | host names |
| named, nested groups | `@set` | tags | named account list | groups |
| templates | `{name}`, `{repo}` | `{port}`, `{dir}` | `{account}`, `{repo}` | |
| generated entries | `mine:NAME` in a set | tunnel per (from, to) | accounts x repos | sources scan |
| defaults | `[defaults]` | per key, in code | | |
| exceptions | `except`, `[[exclude]]` | `!host` | cannot remove one | `owner/name` beats `owner` |
| "why is this so?" | `per why` | | | |

The files stay ordinary TOML.  What would be shared is the *meaning* of some
shapes in them, and the code that gives it.

## The concepts

1. **Entity**: a named table of a declared kind, `[KIND.NAME]`: a host, a
   package, a unit, a tunnel.
2. **Tag**: a label on an entity.  Tags may imply tags.  Today only hosts have
   them; packages could too, and then a per set is just a package tag.
3. **Selector**: `a+b`, `!a`, `a, b`, `*` over the names and tags of one kind.
4. **Defaults**: values an entity takes if it gives none.  They could also hang
   on a tag: `[tags.work] account = "bviren"`.
5. **Rule**: a selector and what holds for the matches; what `[[assign]]` and
   `on =` both are.
6. **Template**: a string with `{field}` from the entities in scope.
7. **Reference**: a value that names an entity in this file or another, checked
   when loaded.
8. **Provenance**: every final value knows the file, line and rule it came from.
   This gives good errors and a `why` command to every tool.

A tool declares its kinds and their fields.  The library loads the files,
checks them, and answers "what holds for this host, and why".

## Sketch

```toml
# hosts.toml, as now
[tags.work]
account = "bviren"                 # a default for whatever has the tag

[hosts.wcgpu0]
tags = ["gpu", "worksync"]

# per
[packages.orgface]
tags = ["mine", "tools"]
extras = ["semantic", "github"]

[[rule]]
hosts = "home+seat+!yobox"
packages = "tools+!wget-spider"    # the same selectors, over packages
```

```python
inventory = Schema(
    Kind("hosts", account=Str(), id=Int(unique=True)),
    Kind("packages", source=Ref("sources"), extras=List(Str())),
)
m = inventory.load("hosts.toml", "per/config.toml")
m.select("packages", on=m.here())      # entities, with final values
m.why("packages.orgface", on="wcgpu0")
```

## Hard questions

- **Precedence.** With defaults on tags, two tags can disagree.  Choices: an
  error (safest), nearest tag, or last in the file.  This decides whether the
  language stays easy to predict.
- **Lists.** Do values from several rules add up or replace?  per needs both:
  packages add up, a version replaces.  The field's declaration should say.
- **Removing** something a rule added.  per has exclusions always win.
- **Where to stop.** No conditionals, loops, functions or arithmetic (dee's port
  expressions stay dee's).  A file that needs those should be generated.

## What exists already

- **CUE, Nickel, Dhall, Jsonnet**: real configuration languages with schemas or
  functions.  Stronger, but they replace TOML and know nothing of hosts or tags.
  Jsonnet that emits TOML is the one to compare against, as I know it.
- **Ansible inventories**: nested groups of hosts with variables; the closest to
  `hosts.toml`.  Their precedence rules are the example of what to avoid.
- **The Nix module system**: typed options, merging declared per option, and
  provenance.  The best model for concepts 5 and 8.

None gives "plain TOML, plus tags, selectors and why" as a small library.

## How to get there, if at all

1. Share the hosts file and selectors between per and dee as a small package
   (see design.md).  It is useful even if nothing below happens.
2. Move errors with locations, and then `why`, into it.
3. Generalize tags and selectors from hosts to any kind, once a second kind is
   wanted; package tags in per are the likely first.
4. Only then consider declared schemas, by porting one tool and seeing whether
   its config code gets shorter.  If it does not, stop at 3.
