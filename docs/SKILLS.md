# Skills — FLAI v14.2

A skill is a folder of instructions the model can load **on demand**. The catalogue
line — name and one description — sits in every system prompt; the body is read only
when the model decides it needs it, and it arrives as a tool result. That is what makes
a skill affordable: a well-written one costs one line of context until it is used.

The format is the one Claude Code, opencode and pi use, so a skill written for any of
them works here, and one written here works there.

## The file format

```
skills/
├── web-research/
│   ├── SKILL.md        # English, required
│   └── SKILL.ru.md     # Russian, optional
├── net-diagnostics/
│   ├── SKILL.md
│   └── SKILL.ru.md
├── documents/
│   ├── SKILL.md
│   └── SKILL.ru.md
├── svg-graphics/
│   ├── SKILL.md
│   └── SKILL.ru.md
└── flai-help/
    ├── SKILL.md
    └── SKILL.ru.md
```

```markdown
---
name: web-research
description: Gather and cross-check sources before answering a factual question.
allowed-tools: web_search, read_page
---
# Web research

1. Run one web_search with the question's key terms.
2. Open the two most relevant results with read_page.
```

Three keys are understood:

| Key | Rule |
|---|---|
| `name` | `^[a-z0-9][a-z0-9_-]{0,63}$`, and it must equal the folder name |
| `description` | non-empty, at most 1024 characters — this is the catalogue line |
| `allowed-tools` | comma-separated tool names, checked when the skill is saved |

A value may be quoted, the way Claude Code writes it (`description: "…"`): one
matching pair of double or single quotes is stripped when the document is read, so an
uploaded skill reads the same in the panel and in the catalogue as a hand-written one.
An unbalanced quote is kept verbatim, because the reader cannot guess where the value
would end.

The folder name **is** the name: that is what makes a duplicate impossible, and why
the panel refuses a name another skill already uses.

A localized variant (`SKILL.ru.md`) carries its own frontmatter, because the scanner
reads every variant through the same validator. The panel writes that frontmatter for
you: you supply the Russian description and body, and the name is copied from the
English document.

## Two storage zones

| Zone | Path | In git | In the panel |
|---|---|---|---|
| Bundled | `skills/` | yes | listed, can be disabled, **cannot be edited or deleted** |
| Installed | `data/skills/` | no | upload, create, edit, enable, disable, delete |

Bundled skills ship with the project. Installed ones are written by the panel into the
git-ignored `data/` tree, so installing a skill never dirties the working tree and
never travels into a release by accident.

## Bundled skills

The project ships five bundled skills under `skills/`: `web-research`, `net-diagnostics`,
`documents`, `svg-graphics` and `flai-help`. `flai-help` is the FLAI user guide: its
description says it answers how-to, setup and troubleshooting questions with live checks,
its `allowed-tools` is the read-only `flai_check` tool, and the kernel's `help` intent
(or marker category 16 `[-HELP-]`) keeps `flai_check` alongside the always-kept
narrowing-exempt tools (skill loader, document tools, voice isolation, image-to-SVG and
scheduler; the skill body forbids using them to perform actions) and loads the skill
body when the skill is active. Disabling `flai-help` in the panel does not break help
routing — the turn still reaches `flai_check`, whose tool description tells the model to
call it for how-to and troubleshooting questions. Details → [HELP.md](HELP.md).

## Installing from the panel

**Admin → Skills**, immediately after **Models**:

- **Upload .md** — one file, at most 64 KB, UTF-8. The name comes from its frontmatter.
- **New skill** — the same editor, empty.
- **Edit** — the English document as raw text with its frontmatter, plus the Russian
  description and body as two separate fields.

Every save runs the same validator the scanner runs, so the panel cannot write a skill
the scanner would later ignore. A save is live on the next message: the scan cache is
dropped rather than waited out.

## How a skill reaches the model

1. **Catalogue** — `catalog()` renders `- \`name\`: description` into the system prompt
   (`{skill_catalog}` in `chat.template`).
2. **Selection** — the request kernel names the matching skill in the same JSON decision
   where it picks the intent (at most two), and only from names the catalogue lists.
3. **Load** — `RedisRequestQueue._preload_skills()` appends those bodies to the system
   prompt for that request. Not as a synthetic tool exchange: measured, a body presented
   as "a tool already ran" makes the model answer from memory instead of using it.
4. **Fallback** — a skill the model calls directly through `activate_skill` returns its
   body as a tool result. That tool is advertised only while at least one skill exists.

Step 2 is model-dependent, and that is measured rather than assumed. On the 47-case seed set
(`flask kernel-eval --mode kernel`) the universal Qwen3.6-35B-A3B (Q2) never fills the `skills`
field — four prompt variants changed nothing — while Qwen3VL-8B, the multimodal half of the pair,
names the right skill in every Russian positive case and misses both English ones. The 16 GB
default, Qwen4 IQ2_XS, is better but not reliable either: on the 276-case set it names a skill in
0.978 of cases, still misses 4 and adds 3 false ones — the same "an opportunity, not a guarantee"
status, so the catalogue, the body and `activate_skill` remain the path that always works. The field is
therefore an opportunity, not a guarantee: steps 1 and 4 are what still work when a model ignores
it. The same runs put the trade in numbers: 0.957 intent and 0.400 tool selection for the 8B
against 1.000 and 1.000 for the universal model, so the mode that activates skills is also the mode
that selects tools less accurately.

A skill never overrides a pipeline intent: crawl, document search, history, memory and
media actions are decided before any skill is considered. The one exception is an SVG
request: when the kernel names the `svg-graphics` skill alongside an `image` intent, the
skill takes over and the chat loop writes the SVG instead of running the raster image
pipeline.

## When a skill is offered

A skill is offered only while its tools exist. If **every** name in `allowed-tools` is missing
from the live tool catalogue, the skill is left out of the catalogue the prompt receives —
network diagnostics without its sidecar, a site-reading skill without the crawler. A skill that
names no tools is always offered: what it needs is decided by its instructions.

Per-user permissions are deliberately not part of this filter. The network tools are advertised
to everyone who can chat, a call from an account without the permission is refused with a
sentence, and the skill's own first rule is to say that once and stop. Hiding by permission
would give one idea two implementations — the camera and MCP paths already work this way.

## What the tool marks mean

`allowed-tools` is a contract, checked when you save. Each name lands in one of four
classes, and the panel shows which:

| Mark | Meaning | Blocks the save |
|---|---|---|
| (plain) | the tool is in the catalogue right now | no |
| *not available here* | a real tool whose service is not running (`read_page` without the crawler, `list_rooms` without the camera) | no |
| *unknown tool* | one keystroke away from a real name — `web-serach` for `web_search` | **yes**, with the suggestion |
| *not available here* (foreign) | a name this installation never had — `Read`, `Bash(git:*)` | no |

The fourth class is deliberate: skills written for Claude Code list *its* tools, and
rejecting a file over a name that is correct elsewhere would refuse exactly the files
the upload button exists for.

The field is **not** a sandbox: FLAI does not narrow the tool list to what a skill names.
A skill that says "use only `web_search`" is telling the model what it means, not
restricting what it can do.

## Disabling, removing and shadowing

- **Disable** removes a skill from the catalogue, from `activate_skill`'s enum and from
  the set of names the kernel may return. The file stays. The flag lives in
  `skill_settings` in PostgreSQL, not in the frontmatter — an editor cannot change
  behaviour behind the panel's back.
- **Delete** removes an installed folder and its files. A bundled skill offers no delete.
- **Shadowing** happens when a release ships a bundled skill whose name you already
  installed. The bundled one wins and appears once; the installed copy stays on disk,
  listed as *shadowed by a bundled skill* with a **Rename** action. Renaming saves the
  document under the new name and removes the old folder only after that save succeeded.

## Troubleshooting a skill that never fires

| Symptom | Check |
|---|---|
| The skill is not in the prompt | is it enabled? `flask` has no command for this — the panel's *Enabled* column is the answer |
| The model never picks it | the description is what the model chooses from: name the situation, not the technique |
| `activate_skill` is missing | no skill is enabled, so the tool is not advertised |
| The body loaded but the answer ignores it | the body reads as advice, not as steps — write numbered instructions with tool names |
| A Russian variant is not used | its frontmatter is missing or its `name` differs; `SKILL.<lang>.md` without valid frontmatter is logged and skipped |
| Saving is refused with a tool name | that name is a typo; the message names the tool you meant |

## Related

- [ARCHITECTURE.md](ARCHITECTURE.md) — where skills sit in a request
- [TASKS.md](TASKS.md) — the background engine's own capability list, which is a
  different catalogue
