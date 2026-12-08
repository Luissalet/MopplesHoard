"""What the local model adds to the ontology: words for the terms and a first SQL for a question. Both are optional;
without a model the terms keep the names the databases use and the agent writes the SQL itself."""

from __future__ import annotations

import json

from ._federation import QueryError

DESCRIBE = """You name business terms for a person who speaks Spanish and English. For each term you get its id, its
English name taken from a database and where it lives (table and columns). Answer with one JSON object mapping each id
to {"name_es": the term in Spanish, "description": one sentence in English saying what it is, "synonyms": up to five
other words people use for it, in both languages}. Use only what the names show; do not invent facts."""

WRITE = """You write one SQLite SELECT for a question about the tables you are shown. Use only those tables, by their
sql_name exactly as given, and only their listed columns. Join only on the joins listed. Never write anything but a
single SELECT. Answer with one JSON object: {"sql": "..."} or {"sql": "", "reason": "why it cannot be answered from
these tables"}."""

BATCH = 20
ATTEMPTS = 2


def _json_of(answer) -> dict | None:
    if not isinstance(answer, dict) or not answer.get("ok"):
        return None
    data = answer.get("json")
    if isinstance(data, dict):
        return data
    try:
        text = str(answer.get("text") or "")
        return json.loads(text[text.index("{"): text.rindex("}") + 1])
    except ValueError:
        return None


def describer(chat):
    """``describe(terms)`` for :meth:`Ontology.compile`, asking the model in batches."""
    def describe(terms: list[dict]) -> dict:
        out = {}
        for start in range(0, len(terms), BATCH):
            batch = [{"id": t["id"], "name": t["name"], "kind": t["kind"],
                      "where": [f'{p["table_name"]}.{p["column_name"]}' if p["column_name"] else p["table_name"] for p in t["where"]]}
                     for t in terms[start:start + BATCH]]
            answer = chat([{"role": "system", "content": DESCRIBE}, {"role": "user", "content": json.dumps(batch, ensure_ascii=False)}],
                          json=True, effort="low", max_tokens=2500, temperature=0.0, timeout=180.0)
            data = _json_of(answer)
            if data is None:
                break
            out.update({k: v for k, v in data.items() if isinstance(v, dict)})
        return out
    return describe


def answer(ontology, chat, question: str) -> dict:
    """Retrieve, have the model write the SQL, validate it by running it read-only, and let it correct itself once.
    Returns the rows with the SQL and what it was shown, or says why there is no answer."""
    context = ontology.retrieve(question)
    if not context["tables"]:
        return {"ok": False, "kind": "not_answerable", "error": "No declared table matches the terms of the question.",
                "terms": context["terms"]}
    shown = {k: context[k] for k in ("tables", "joins", "sql", "rules")}
    messages = [{"role": "system", "content": WRITE},
                {"role": "user", "content": json.dumps({"question": question, **shown}, ensure_ascii=False, default=str)}]
    last = ""
    for _ in range(ATTEMPTS):
        data = _json_of(chat(messages, json=True, effort="low", max_tokens=900, temperature=0.0, timeout=180.0))
        if data is None:
            return {"ok": False, "kind": "no_model", "error": "The local model did not answer.", "retrieved": context}
        sql = str(data.get("sql") or "").strip()
        if not sql:
            return {"ok": False, "kind": "not_answerable", "error": str(data.get("reason") or "The model found no way to answer from these tables.")[:300],
                    "terms": context["terms"]}
        try:
            result = ontology.run(sql, question=question, tables=context["tables"], origin="model")
            return {"ok": True, "question": question, **result, "terms": context["terms"],
                    "tables": [t["sql_name"] for t in context["tables"]]}
        except QueryError as exc:
            last = str(exc)
            messages += [{"role": "assistant", "content": json.dumps({"sql": sql})},
                         {"role": "user", "content": f"That statement failed: {last}. Write it again."}]
    return {"ok": False, "kind": "invalid_sql", "error": last, "terms": context["terms"]}
