import pytest

from mopple_hoard.store import open_store
from mopple_hoard.store.purge_outbox import main, purge_outbox


def test_explicit_purge_keeps_boundary_and_newer_receipts(tmp_path, capsys):
    store = open_store(tmp_path)
    uri = "hoard://fixture/note/1"
    for key in ("past", "boundary", "future"):
        store.put_item(uri, "note", key, idempotency_key=key)
    with store._transaction(write=True) as conn:
        for key, day in (("past", 1), ("boundary", 2), ("future", 3)):
            conn.execute("UPDATE outbox_seen SET created_at = ? WHERE key = ?",
                         (f"2025-01-0{day}T00:00:00.000000+00:00", key))
    main(["--database", str(store.path), "--before", "2025-01-02"])
    assert capsys.readouterr().out == "1\n"
    assert purge_outbox(store.path, before="2025-01-02") == 0
    with store._transaction() as conn:
        assert [row[0] for row in conn.execute("SELECT key FROM outbox_seen ORDER BY key")] == ["boundary", "future"]
    assert store.get_item(uri)["title"] == "future"
    assert store.put_item(uri, "note", "boundary", idempotency_key="boundary")["title"] == "boundary"
    assert store.get_item(uri)["title"] == "future"


def test_purge_does_not_create_a_database_or_accept_invalid_dates(tmp_path):
    missing = tmp_path / "missing.db"
    with pytest.raises(SystemExit) as missing_error:
        main(["--database", str(missing), "--before", "2025-01-01"])
    assert missing_error.value.code == 2
    assert not missing.exists()
    with pytest.raises(ValueError):
        purge_outbox(missing, before="yesterday")
    assert not missing.exists()
