import pytest

from mopple_hoard.store import open_store
from mopple_hoard.tools import arguments, _operations
from mopple_hoard.tools._caller import caller


@pytest.mark.parametrize("kind,path", [("claim", "claim"), ("memory", "card")])
def test_reviewed_reference_scope_and_caller(tmp_path, kind, path):
    store = open_store(tmp_path)
    context = _operations.Context(tmp_path, store)
    scope = {"sphere": "personal", "project": "dorian-archive"}
    uri = f"hoard://dorian/{path}/"
    for suffix in ("active", "pending", "hidden", "other"):
        meta = {"state": "pending" if suffix == "pending" else "confirmed"}
        if kind == "memory":
            meta["payload"] = {"text": "El árbol rojo"}
        else:
            meta.update(kind="owner_statement", subject="owner", text="El árbol rojo")
        store.put_item(uri+suffix, kind, "Title", scope=scope if suffix != "other" else None, meta=meta)
    store.silence(uri+"hidden", scope=scope)
    params = dict(reviewed_refs=True, query="rojo arbol", scope=scope, kinds=[kind], source_app="dorian")
    args = arguments.Recall(**params)
    with pytest.raises(ValueError):
        _operations.recall(context, args)
    token = caller.set("dorian")
    try:
        result = _operations.recall(context, args)
        assert result["hits"] == [{"uri": uri+"active", "kind": kind, "scope": {**scope, "world": None}}]
        with pytest.raises(ValueError):
            _operations.recall(context, arguments.Recall(**params, offset=1))
    finally:
        caller.reset(token)
