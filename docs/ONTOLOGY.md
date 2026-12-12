# Ontology

The ontology lets a person or an agent ask the operational databases of the family without knowing each app's
tables. It keeps four things: business terms, the tables and columns where each lives, the joins between tables, and
the SQL that answered a question. It is compiled from the [catalog](CATALOG.md), reads the sources read-only, and
nothing in it counts as trusted until a person ratifies it.

Code: `mopple_hoard/ontology/`. Screen: **Ontology**. HTTP: `/api/ontology/*`. Data: `<data-dir>/ontology.db`.

## From a declaration to terms

1. An app declares which of its tables hold knowledge and which columns stay hidden (`mopple_declare`, or the
   `x-knowledge` block of its manifest). The catalog profiles them read-only: types, keys, sample values.
2. Compiling (`mopple_ontology {action: "compile"}`) proposes:
   - one term per table (`order_items` → `order item`);
   - one term per word that columns of several tables share (`status`, `due date`);
   - families of tables with the same columns in different sources;
   - joins: the foreign keys the database declares, and the ones a column name suggests (`order_id` → `orders`).
     A suggested join is kept only when the two columns share values in the data, also across two apps.
3. When the local model is reachable it words the terms: Spanish name, one-sentence description, synonyms in
   both languages. This happens after the compile has answered, so a compile never waits for the model; `status`
   says how many terms are still `undescribed` and whether the model is `describing`. Without a model the terms
   keep the names the databases use and are worded on a later compile.

Recompiling keeps what a person ratified, rejected or reworded.

Apps do not have to call anything: `mopple_ontology {action: "sync"}` reads the `x-knowledge` block of every
installed app's manifest through the hub, profiles the declared tables again and recompiles. The background growth
cycle does the same every `rescan_hours`. A database that is not on this computer is reported and skipped.

## Checking a suggested join

Open **Ontology → Joins** after compiling. Each card shows the last check, the two columns, matching rows and
distinct keys, nulls, unmatched non-null rows and extra rows a join would produce. The profile uses up to 2,000
left-hand rows and stores aggregate counts. A missing sample means there is no current measurement.

The same evidence is available from `GET /api/ontology/joins` and `mopple_ontology` with `action="joins"`.
The `evidence.basis` field identifies declared links, multiple possible destinations, row multiplication,
limited overlap or full sample coverage. A repeated key counts once towards distinct key coverage.

For generated queries, an inferred link needs at least two distinct matching keys, coverage of all non-null
sample values, a single candidate destination and no extra rows. Proposed links that would multiply rows are
also withheld when declared. The retrieval response keeps these candidates in `joins_needing_review` and
excludes them from the model's list of joins. Ratified links retain their status across recompilation.
Even complete coverage of a sample does not establish that the identifiers mean the same thing.

## States

Terms, joins and statements are `proposed`, `ratified` or `rejected`. Rejected ones are not offered. Ratified ones
rank first. `mopple_ontology {action: "review", what, id, state}` or the buttons on the screen change the state.

## Asking

`mopple_term {term}` answers where a term lives, what its tables join to and the reviewed SQL that used it. Terms
are found by any of their names: exact name, shared words, and meaning when the embedding model is loaded.

`mopple_query {question, sql?}`:

- With `sql`, the statement is validated and run.
- Without it, the terms, tables (columns, types, sample values), joins and reviewed SQL for the question are
  retrieved and the local model writes the statement; if it fails it sees the error and corrects it once. With no
  model the answer is `needs_sql` plus what was retrieved, so the caller writes it.
- A statement that worked is stored as proposed SQL for its question and counted each time it is used again.

## What a statement may do

Every statement runs against an empty in-memory SQLite database with each declared SQLite source attached read-only
under its source id (`ledger."entries"`, `shop."orders"`), so one statement can join two apps.

| Rule | How it is enforced |
|---|---|
| One `SELECT` (or `WITH … SELECT`) | Checked before running |
| Only tables and columns the catalog shows | SQLite authorizer; hidden columns and undeclared tables are refused |
| Nothing is written, attached or configured | Authorizer plus `query_only` and read-only attachment |
| Only the tables retrieved for the question, when the model writes the SQL | Authorizer narrowed to those tables |
| At most 100 rows | Extra rows are cut and `truncated` says so |
| At most 8 seconds | Progress handler interrupts the statement |

DuckDB sources are catalogued and compiled into terms; statements run over SQLite sources only.

## Agent tools

| Tool | Use |
|---|---|
| `mopple_declare` | An app declares its knowledge tables. Arguments: `catalog` (the declaration or the whole `x-knowledge` block), `app` (taken from the caller through the hub), `data_dir`, `source_id`. |
| `mopple_catalog` | The declared sources with their tables and columns. |
| `mopple_ontology` | `status`, `sync`, `compile`, `terms`, `joins`, `sql`, `review`. |
| `mopple_term` | Where a business term lives, its joins and reviewed SQL. |
| `mopple_query` | Answer a question from the declared databases with validated SQL. |

## HTTP

`POST /sync`, `GET /stats`, `GET /terms[?q=]`, `GET /term?q=`, `GET /joins`, `GET /sql`, `GET /retrieve?q=`, `POST /compile`,
`POST /ask`, `POST /review`, all under `/api/ontology`.

## Acknowledgement

The model of terms, places, joins confirmed against the data, reviewed SQL and the checks on generated statements
follows the design of NVIDIA's auto-ontology (Apache-2.0). No code was taken from it.
