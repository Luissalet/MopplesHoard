# Source catalog

The catalog records the schema and profiles of explicitly declared SQLite and DuckDB tables and views.
Each successful registration replaces the snapshot for that source ID in Mopple's own `mopple.db`,
using `catalog_sources`, `catalog_tables` and `catalog_columns`. Listing or reading a snapshot uses
only Mopple's database. Re-register a source to refresh its schema and profiles.

## Declare a source

The application manifest accepts an optional `x-knowledge` block.

```json
{
  "x-knowledge": {
    "writes": ["order"],
    "catalog": {
      "engine": "sqlite",
      "path": "{DATA_DIR}/orders.sqlite",
      "tables": ["orders", "orders_by_month"],
      "hidden_columns": ["orders.contact_address"]
    },
    "events": ["orders.saved"]
  }
}
```

`writes` and `events` default to empty arrays. If included, `catalog` supplies the engine, file path,
and a nonempty allowlist of tables or views. `hidden_columns` defaults to an empty array and uses
`table.column` or `schema.table.column`. DuckDB declarations can use `schema.table` and resolve bare
names in `main`. SQLite declarations use actual names in `main`. Supply the declaring application's
absolute `source_data_dir` for relative paths and paths starting with `{DATA_DIR}`.

The validator checks manifest structure without resolving paths. Registration checks that the database
file and declared relations exist. It opens SQLite with `mode=ro` and DuckDB with `read_only=True`.
DuckDB views can access data inside their database. External access and extension autoloading are
disabled on the catalog connection.

Hidden columns are excluded from projections, catalog columns and keys. Primary keys appear only
when every component is visible. Foreign keys appear when both sides are declared and all components
are visible. Declare visibility for each view separately, using the names and aliases exposed by that
view. A declaration can list hidden columns on relations outside its allowlist.

## HTTP and Python interfaces

| Method | Path | Result |
|---|---|---|
| POST | `/api/catalog/validate-manifest` | Validates the full manifest JSON and returns its normalized `x-knowledge` block, or `null` if absent. |
| POST | `/api/catalog/sources` | Accepts `{"source_id":"example","catalog":{...},"source_data_dir":"..."}` and returns the registered source with tables and columns. |
| GET | `/api/catalog/sources` | Returns `{"sources":[...]}` with stored source declarations and profile timestamps. |
| GET | `/api/catalog/sources/{source_id}` | Returns the stored snapshot with tables, columns and profiles. |

`source_data_dir` can be omitted for an absolute file path. Invalid declarations and unreadable sources
return HTTP 422. Looking up an unknown source returns HTTP 404. A failed registration preserves any
previous snapshot.

```python
from mopple_hoard.catalog import open_catalog, validate_x_knowledge

knowledge = validate_x_knowledge(manifest)
catalog = open_catalog(mopple_data_dir)
catalog.register_source("example", knowledge["catalog"], source_data_dir=source_data_dir)
sources = catalog.list_sources()
source = catalog.get_source("example")  # None if absent
```

## Profile fields

- Each table or view reports its type, schema, sampled row count, declared primary key and declared
  foreign keys. A composite key preserves its declared column order.
- A sample is capped at 1,000 rows. Visible primary key components order the sample when the complete
  key is visible, followed by visible columns in schema order. Repeated profiles are stable for
  unchanged, deterministic relation contents.
- Per-column counts and `distinct_ratio` use sampled non-null values. `is_unique` means at least
  95% of those values are distinct. An empty non-null sample has a null ratio and is never unique.
- `distinct_values` holds up to 25 distinct non-null values. A bounded distinct probe finds values
  outside the initial sample and detects larger sets, which are represented by `null`.
- `date_format` reports a single matching Python `strptime` format for text or compact dates, or the
  native kind `DATE`, `TIME` or `TIMESTAMP`. Unsupported, mixed and ambiguous formats return `null`.

DuckDB sources require the `duckdb` Python dependency. The design used
[NVIDIA Auto Ontology](https://github.com/NVIDIA/auto-ontology) (Apache-2.0) as a reference for schema
collection, profiling and date inference. This package implements those rules in Mopple's code.
