"""How links and facts are said, in Spanish and English."""

from __future__ import annotations

import re

#: ``relation: (out es, out en, in es, in en)``: said from the thing on screen towards the other, and the other way.
LINKS = {
    "derived-from": ("Sale de", "Made from", "De aquí salió", "Made from this"),
    "digest-of": ("Resume", "Digest of", "Lo resume", "Digested in"),
    "transcript-of": ("Transcribe", "Transcript of", "Su transcripción", "Transcribed in"),
    "translation-of": ("Traduce", "Translation of", "Su traducción", "Translated in"),
    "about": ("Trata de", "About", "Habla de esto", "Talks about this"),
    "mentions": ("Nombra", "Names", "Lo nombra", "Names this"),
    "cites": ("Cita", "Cites", "Lo cita", "Cites this"),
    "quotes": ("Cita", "Quotes", "Lo cita", "Quotes this"),
    "wikilink": ("Enlaza", "Links to", "Lo enlaza", "Links here"),
    "pays": ("Paga", "Pays", "Pago de esto", "Payment for this"),
    "made-for": ("Hecho para", "Made for", "Hecho para esto", "Made for this"),
    "supersedes": ("Sustituye a", "Replaces", "Lo sustituye", "Replaced by"),
    "uses": ("Usa", "Uses", "Lo usa", "Used by"),
    "uses-dataset": ("Usa", "Uses", "Lo usa", "Used by"),
    "depends-on": ("Depende de", "Depends on", "Depende de esto", "Depends on this"),
    "part-of": ("Es parte de", "Part of", "Contiene", "Contains"),
    "supported-by": ("Se apoya en", "Backed by", "Respalda", "Backs"),
    "source-of": ("De aquí salió", "Made from this", "Sale de", "Made from"),
    "member-of": ("Pertenece a", "Member of", "Forma parte", "Member"),
}
#: ``relation or attribute: (es, en)``; an attribute written in plain words is shown as it is.
FACTS = {
    "works_at": ("trabaja en", "works at"), "works_on": ("trabaja en", "works on"), "works_as": ("es", "is"),
    "lives_in": ("vive en", "lives in"), "located_in": ("está en", "is in"), "owns": ("posee", "owns"), "phone": ("teléfono", "phone"),
    "email": ("correo", "email"), "part_of": ("es parte de", "is part of"), "member_of": ("pertenece a", "belongs to"),
    "knows": ("conoce a", "knows"), "created": ("creó", "created"), "uses": ("usa", "uses"), "prefers": ("prefiere", "prefers"),
    "depends_on": ("depende de", "depends on"), "is_a": ("es", "is"), "related_to": ("tiene que ver con", "is related to"),
    "studied_at": ("estudió en", "studied at"), "born_on": ("nació el", "born on"),
}


def norm(rel) -> str:
    return re.sub(r"[_\s]+", "-", str(rel or "").strip().lower())


def link_label(rel, outgoing: bool, lang="es") -> str:
    row = LINKS.get(norm(rel))
    if row is None:
        return str(rel or "").replace("_", " ").replace("-", " ").strip().capitalize()
    return row[(0 if outgoing else 2) + (0 if lang == "es" else 1)]


def fact_label(attribute, lang="es") -> str:
    row = FACTS.get(str(attribute or "").strip().lower().replace("-", "_").replace(" ", "_"))
    return row[0 if lang == "es" else 1] if row else str(attribute or "").replace("_", " ").strip()
