# Skill bank

A skill is a written procedure an agent follows to do one kind of work well: a `SKILL.md` with a name, a description
that says when to use it, and the steps. The bank gathers skills from many places, tags them, recommends them for a
described need, records how each one did, and keeps looking for more.

Package `mopple_hoard/skillbank/`, screen **Skills**, routes `/api/skillbank/*`, agent tools `mopple_skill*`.
Data lives in `<data-dir>/skillbank/`: `skills.db`, `cache/<source>/` (unpacked repositories) and `own/<slug>/`
(skills written here).

## Sources

| Kind | Location | What is read |
|---|---|---|
| `folder` | A folder on this computer | Every `SKILL.md` (it owns its folder and support files), plus the markdown files of folders named `skills`, `commands`, `agents`, `rules` or `prompts` that carry `name` and `description` front matter. `.claude`, `.cursor`, `.agents`, `.codex` and `.github` are entered; other dot-folders, `node_modules` and build output are not. |
| `github` | `owner/repo`, a repository address, optionally `@ref` and `:subpath` | The repository archive, unpacked into the cache without images, archives or files above 1 MiB, then read as a folder. The commit is recorded and each skill links to its file at that commit. |

Scanning is incremental: a repository still on the commit read last time is not downloaded again, and a file
whose SHA-256 has not changed is skipped. A skill whose file disappears is marked
missing and stops being suggested; it returns when the file does. Removing a source retires its skills instead of
deleting them. One failing source never stops the others.

Each skill keeps where it came from, its licence and what the licence allows:

| Reuse | Meaning | Licences |
|---|---|---|
| `free` | May be copied with its notice | MIT, Apache-2.0, BSD, MPL-2.0, CC-BY, CC0, Unlicense, `own` |
| `reference` | Learn from it, do not copy | GPL, AGPL, LGPL, CC-BY-SA, CC-BY-NC, proprietary or all rights reserved |
| `check` | Nobody has looked | anything else, or none found |

The licence is taken from the skill's front matter, then a licence file next to it, then the source's.

Text that tries to override instructions, pipes a remote script into a shell, asks to send secrets or hides things
from the person is flagged. A flagged skill is stored, shown with a warning and ranked lower.

## States

`candidate` (arrived, not reviewed) → `shelved` (reviewed) → `retired` (kept, never suggested). A source decides
the state its skills arrive in. Curation (state, category, tags added or removed) survives rescans.

Two skills with the same name from different sources are both kept (`name--source`). A skill whose text is nearly
the same as an older or more trusted one points at it as `duplicate_of` and is left out of lists and suggestions.

## First reading by the local model

Candidates nobody has read at their current text are read by the family's local model, asked through the hub. For
each one it says whether it is a reusable procedure, how complete it is (1 to 5), a category and tags from the
core vocabulary. A procedure rated 4 or more that is free to reuse and not flagged is shelved; everything else
stays a candidate, and nothing is retired. The verdict and its reason are kept with the skill. A skill whose text
changes is read again. The skill text is handed over as material to assess, and only a well-formed verdict with
known tags is accepted.

`POST /api/skillbank/review?limit=` or the tool `mopple_skills_review` reads a batch now; each growth cycle reads
`review_batch` (40 by default; 0 turns it off).

## Tags

A curated core with five facets — field, kind of job, technology, result, app — where every tag has its spellings
in English and Spanish (`_data/tags.json`), and an open tail: whatever else authors wrote, in tag form.

- Author tags are mapped to the core tag they spell (`impresion-3d` → `3d-printing`).
- Core tags named in the skill's name, description or triggers are added as inferred tags.
- Words of the skill's own name that at least two other skills carry as tags are added as inferred tags.
- Inferred tags weigh less than author or curated ones when ranking.

## Recommending

`recommend(need)` builds one ranked pool from independent signals:

| Signal | Source |
|---|---|
| `text` | Full-text match over name, description, tags and body. The words of the need are joined by every spelling of the tags they name, so a need written in Spanish reaches a skill written in English. |
| `tags` | Tags the need names that the skill carries, rarer tags counting more. |
| `name` | The skill's own name says a word of the need, or one of its spellings. A word many names share counts less. |
| `meaning` | Cosine similarity between the need and the skill's name, description and tags, when an embedding model is available. |

A skill's strength blends how much of the need its headline covers with the signal's score, fades with its position
inside the signal, and grows when other signals propose it too. It is then weighted by the skill's record:

- **Trust**: share of good outcomes, pulled toward the source's prior (0.7 for an own library, 0.5 otherwise) until
  there is enough feedback: `(helpful + 4·prior) / (helpful + unhelpful + 4)`.
- **Structure**: how complete it is as a written procedure.
- **State**, a small bonus when the skill is tagged for the asking app, and a penalty when flagged.

Weak proposals are cut relative to the strongest one, near-identical headlines are suggested once, and at most
`limit` survive. Every suggestion carries its reason (`why`: signals, matched tags, matched words).

A skill close to the need in meaning (similarity from 0.45) counts as covering it even with no word in common.

If nothing covers at least a third of the need and nothing is clearly close in meaning (similarity from 0.55), the
need is stored as a **gap**; the closest skills are still returned, marked as not serving it. Gaps count how often they were asked and close when a skill later gets helpful feedback for the same need.

The embedding model is this instance's own: an endpoint (`MOPPLE_EMBED_URL`, `MOPPLE_EMBED_MODEL`), or a
multilingual model run on the processor inside the app when the `fastembed` package is installed
(`MOPPLE_EMBED_LOCAL_MODEL`, or the first line of `<data-dir>/embed-model` for an instance that measured a better one for its own corpus; off with `MOPPLE_EMBED_LOCAL=0`; `Start.cmd` installs it). Failing both, the family's
shared model through the hub (`MOPPLE_FAMILY_EMBED=0` turns that off). Without a model the bank works with the
other three signals and says so (`meaning: "no_model"`).

## Feedback

`feedback(slug, outcome)` with `used`, `helpful` or `unhelpful`. Suggestions (`served`) and reads (`opened`) are
logged automatically. Outcomes move trust, and trust moves both the order of the bank and future suggestions.

## Growth

While the app runs, a background keeper repeats a cycle every `rescan_hours` (12 by default; first run five
minutes after start):

1. Rescan every watched source.
2. Bring the meaning index up to date.
3. If `discovery_feed` is on, ask the family's discovery app for the repositories it has registered, look at up to
   `discovery_batch` not seen before, and add as a `candidate` source each one that holds skills.

4. If `family_sync` is on, ask the hub for the family's apps, read which skills each one carries, and report to the
   discovery app, once each, the needs asked at least twice that no skill served.
5. Have the local model read up to `review_batch` unread candidates.

`POST /api/skillbank/grow` or the tool `mopple_skills_grow` runs a cycle now. `MOPPLE_SKILLS_KEEPER=0` disables
the background keeper.

Every skill is also stored in the general store as `hoard://mopple/skill/<slug>` (kind `skill`), so
`mopple_recall` finds skills next to notes and documents, and `mopple_recommend` answers a situation with both.

## The family's apps

With the hub open, the bank knows every app of the family: its name, what it is for and the skills on its shelf
(read from the app's own `skills/index.json`). Each app is a tag of the `app` facet, and a skill on an app's shelf
carries that tag, so `tags: ["<app>"]` lists what an app carries.

For one app the bank answers two lists: what it carries, and what the bank would add. The second ranks the bank
against the app's stated purpose, leaves out what the app already has and skills written for other apps' tools, and
keeps only results at or above 0.45 and half the best score.

Putting a skill on a shelf goes through the hub (`hub_skills_assign`), so it works whether the app is running or
not. A shelf copies from one library folder. A skill from another source can be copied into that library first
(`export: true`, or the button on the Apps tab) when its licence allows reuse, it carries no warning and the library
has no skill of that name; the copy keeps the link to its origin.

### Where else the bank shows up

- The hub's `hub_skills_library` and every app's own `skills_library` tool add, for a query, a `bank` list with what the
  bank holds from other sources for the same words (while this app is running).
- The manifest (`faustus-plugin.json`) lets the family's agent workspace add this app as a connector; its agent then
  calls the tools below like any other app's.

## Agent tools

| Tool | Use |
|---|---|
| `mopple_skills_recommend` | Skills for a described need, with reasons. Arguments: `need`, `app`, `actor`, `limit`, `include_candidates`. |
| `mopple_skills_search` | Browse by `query`, `tags`, `category`, `state`, `source`, `app`. |
| `mopple_skill_read` | The whole skill, or one support `file`. |
| `mopple_skill_feedback` | `outcome`: `used`, `helpful`, `unhelpful`; optional `need` and `note`. |
| `mopple_skills_tags` | Tags in use by `facet`, with counts; `lang` `en` or `es`. |
| `mopple_skill_save` | Write a new skill into the bank (`name`, `description`, `body`, `tags`, `category`, `apps`). |
| `mopple_skill_curate` | Change `state` or `category`, add or remove tags, set `duplicate_of`. |
| `mopple_skills_sources` | `action`: `list`, `add` (`kind`, `location`), `scan` (one `source_id` or all), `remove`. |
| `mopple_skills_gaps` | Needs nothing served, plus the bank's totals. |
| `mopple_skills_grow` | Run a growth cycle now. |
| `mopple_skills_review` | Have the local model read up to `limit` unread candidates. |
| `mopple_skills_for_app` | Without `app`: the family's apps and how many skills each carries. With `app`: what it carries and what the bank would add (`limit`). |
| `mopple_skill_assign` | Put `slug` on the shelf of `app`, or take it off with `on: false`. `export: true` copies an outside skill into the family library first. |
| `mopple_skill_export` | Copy a skill with its files into `folder/<slug>/` as a `SKILL.md` agent tools read. |
| `mopple_recommend` | Skills and stored knowledge for a situation (`context.need`, `context.app`). |

The intended loop for an agent: recommend → read the one it picks → follow it → feedback.

## HTTP

`GET /stats`, `GET /skills`, `GET /skills/{slug}`, `GET /skills/{slug}/file`, `POST /recommend`,
`POST /skills/{slug}/feedback`, `PATCH /skills/{slug}`, `POST /skills`, `POST /skills/{slug}/export`, `GET /tags`,
`GET /sources`, `POST /sources`, `POST /sources/{id}/scan`, `DELETE /sources/{id}`, `GET /gaps`,
`POST /gaps/close`, `GET /apps`, `POST /apps/sync`, `GET /apps/{id}`, `POST /apps/{id}/assign`, `POST /grow`, `POST /review`, `PUT /settings`, all under `/api/skillbank`.

## Acknowledgement

The single ranked pool with cross-signal agreement and relative pruning, the trust score moved by feedback, the
hash-based incremental ingestion and the near-copy marking follow ideas from the MIT-licensed project
`ClaudioDrews/memory-os`. No code was copied.
