# What is known about a thing

`mopple_hoard/known/` answers, for the thing on screen in any app, what the memory already knows about it. It reads the store and
the vault, uses no model and takes a few milliseconds.

`POST /api/known`, tool `mopple_known`:

| Field | |
|---|---|
| `uri` | `hoard://` address of the thing |
| `title`, `text` | What is on screen, also unsaved. Without `text` the memory's own copy is read |
| `scope` | `{sphere, project?, world?}`; by default the sphere of the thing, or every one when the memory does not hold it |
| `parts` | Some of `names`, `facts`, `differs`, `links`, `mentions`, `ahead`, `notes`, `prefers`; all by default |
| `exclude_app` | Leave out passages of this app (the one asking) |
| `format` (tool) | `markdown`: a dossier with its sources. Also `GET /api/known/markdown?uri=` |

The answer:

- `names`: people, places, objects and works the text names: `{name, uri, kind, line, facts, uris, spans}`. `spans` are `[start, end]`
  positions in `text`. Items of several apps that share a name (or an alias of two words or more) in compatible scopes are one thing.
  A name of one word needs a capital letter in the text, unless its alias was written in lower case; a short name that two things
  share is only taken when the project of the text tells which.
- `facts`: `{label, value, since, was: [{value, until}], source, settled}`, from the store and from the entities of the vault.
- `differs`: figures of this text that another place gives differently: `{label, name, here: {shown, quote}, there: [{shown, quote,
  uri, title, when}], agree, settled}`. A figure takes the nearest word of its sentence that names a magnitude (budget, rent, price,
  total, deposit, delivery, warranty, visit, telephone, pages...). Two places are compared when they are linked, share a name of
  several words or two words of the title. A magnitude with several values in one text is left out.
- `links`: what it was made from, what came of it, what was filed about it, from links and revision links.
- `mentions`: passages of other items about the same names or words.
- `ahead`: items dated from now on that name it.
- `notes`: notes filed about it.
- `prefers` (only in the tool, for an agent about to change the thing): what the person usually keeps and discards there. The Hub
  learns it from their decisions about proposed changes; without a Hub it is left out.

`POST /api/known/note {uri, text}` (`mopple_note`) files a note in the scope of that thing. `POST /api/known/settle {label, value,
uris, source}` (`mopple_settle`) records which value of a figure holds as a ratified fact `figure:<label>` of those things; from then
on `differs` carries it as `settled`, and a text that already says it is left alone.

## The vault in the memory

`brain_index.py` copies the notes and the entities of the vault to `hoard://mopple/note/<path>` and `hoard://mopple/entity/<id>` at
the start, after each write and every five minutes, so the Library, a recall and the dossiers find them. The vault keeps being the
source, and what is deleted there leaves the memory.

## Keeping things

`mopple_keep` takes one of `text`, `quote`, `path`, `url` or `contact`. A text or a quote becomes a note that says where it came from
(`from:` in its properties); a file is copied to `data/library` and read into passages; a page is read into passages under its
headings; a contact becomes an entity. `mopple_entity_save` creates or completes an entity with its other names and dated facts.
