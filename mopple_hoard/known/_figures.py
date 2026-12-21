"""Figures in a text (amounts, counts, dates, telephones) with what they are about, to notice when two places disagree.

Only plain reading: a figure takes the nearest word of its own sentence that names a magnitude («presupuesto de 3.200 €»,
«budget: 3,200 €»); a count is named by its unit («48 páginas»). A figure with no name is left out.
"""

from __future__ import annotations

import re

from ._names import fold

#: ``label: (Spanish, English, words that name it)``; words are compared without accents.
MAGNITUDES = {
    "budget": ("Presupuesto", "Budget", ("presupuesto", "budget", "presupuestado")),
    "rent": ("Renta", "Rent", ("renta", "alquiler", "mensualidad", "rent")),
    "price": ("Precio", "Price", ("precio", "cuesta", "vale", "price", "costs", "tarifa")),
    "total": ("Total", "Total", ("total", "importe", "factura", "amount", "invoice")),
    "deposit": ("Fianza", "Deposit", ("fianza", "deposit", "senal")),
    "salary": ("Sueldo", "Salary", ("sueldo", "salario", "salary", "bruto")),
    "delivery": ("Entrega", "Delivery", ("entrega", "salga", "entregar", "plazo", "deadline", "delivery", "due", "vence")),
    "start": ("Empieza", "Starts", ("empieza", "inicio", "comienza", "desde", "starts", "start")),
    "warranty": ("Garantía", "Warranty", ("garantia", "warranty")),
    "visit": ("Visita", "Visit", ("visita", "cita", "appointment", "visit")),
    "birth": ("Nacimiento", "Birth", ("nacio", "nacimiento", "cumpleanos", "born", "birthday")),
    "phone": ("Teléfono", "Phone", ("telefono", "movil", "phone", "tel")),
    "weight": ("Peso", "Weight", ("peso", "pesa", "weight", "quedan")),
}
_WORDS = {word: label for label, (_es, _en, words) in MAGNITUDES.items() for word in words}
#: Counts named by their unit: ``unit words: (label, Spanish, English)``.
UNITS = {
    ("paginas", "pagina", "pages", "page"): ("pages", "Páginas", "Pages"),
    ("diapositivas", "slides"): ("slides", "Diapositivas", "Slides"),
    ("escalones", "peldanos", "stairs"): ("stairs", "Escalones", "Stairs"),
    ("personas", "invitados", "guests"): ("people", "Personas", "People"),
    ("habitaciones", "rooms"): ("rooms", "Habitaciones", "Rooms"),
}
_UNIT = {word: value for words, value in UNITS.items() for word in words}
_NAMES = {label: (es, en) for label, (es, en, _w) in MAGNITUDES.items()} | {v[0]: v[1:] for v in UNITS.values()}
MONTHS = {name: n for n, names in enumerate((
    "enero january jan", "febrero february feb", "marzo march mar", "abril april", "mayo may", "junio june jun", "julio july jul",
    "agosto august", "septiembre setiembre september", "octubre october oct", "noviembre november nov", "diciembre december dec"), 1)
    for name in names.split()}

_NUMBER = r"\d{1,3}(?:[.,\u202f ]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?"
_MONEY = re.compile(rf"(?<![\w.,])(?:(?P<pre>[€$£])\s?(?P<a>{_NUMBER})|(?P<b>{_NUMBER})\s?(?P<post>€|\$|£|euros?\b|eur\b|dólares\b|dollars\b|usd\b))", re.I)
_DATE = re.compile(r"\b(?P<iso>\d{4}-\d{2}-\d{2})\b|\b(?P<day>\d{1,2})(?:\s+de|st|nd|rd|th)?\s+(?P<month>[A-Za-zé]{3,10})(?:\s+(?:de|del)?\s*(?P<year>\d{4}))?\b", re.I)
_COUNT = re.compile(r"(?<![\w.,])(?P<n>\d{1,6})\s+(?P<unit>[^\W\d_]{4,12})\b")
_PHONE = re.compile(r"(?<![\w.,])(?:\+\d{1,3}[ .-]?)?\d{3}[ .-]?\d{2,3}[ .-]?\d{2,3}(?:[ .-]?\d{2,3})?(?![\w,])")
_SENTENCE = re.compile(r"[^.!?\n]+(?:[.!?](?=\S)[^.!?\n]*)*[.!?\n]?")
_WORD = re.compile(r"[^\W\d_]+")


def _amount(raw: str) -> float:
    raw = re.sub(r"[ \u202f]", "", raw)
    last = max(raw.rfind(","), raw.rfind("."))
    if last >= 0 and len(raw) - last - 1 in (1, 2):
        return float(re.sub(r"[.,]", "", raw[:last]) + "." + raw[last + 1:])
    return float(re.sub(r"[.,]", "", raw))


def _nearest(sentence, at, end, *, wanted=None):
    """The magnitude named closest before the figure, or after it, in its sentence."""
    best = None
    for m in _WORD.finditer(sentence):
        label = _WORDS.get(fold(m.group()))
        if label is None or (wanted and label not in wanted):
            continue
        distance = at - m.end() if m.end() <= at else (m.start() - end) * 2 + 12
        if 0 <= distance <= 90 and (best is None or distance < best[0]):
            best = (distance, label)
    return best[1] if best else None


def _named_by(title, wanted=None):
    for m in _WORD.finditer(str(title or "")):
        label = _WORDS.get(fold(m.group()))
        if label and (wanted is None or label in wanted):
            return label
    return None


DATED = ("delivery", "start", "warranty", "visit", "birth")
MONEY = ("budget", "rent", "price", "total", "deposit", "salary")


def figures(text, title="") -> list[dict]:
    """``[{label, unit, value, shown, quote, start}]`` of a text; ``title`` names a figure its sentence does not."""
    text = str(text or "")[:60_000]
    out = []
    for piece in _SENTENCE.finditer(text):
        sentence, base = piece.group(), piece.start()
        taken = []

        def add(match, label, unit, value):
            if label is None or any(a < match.end() and match.start() < b for a, b in taken):
                return
            taken.append(match.span())
            out.append({"label": label, "unit": unit, "value": value, "shown": " ".join(match.group().split()),
                        "quote": " ".join(sentence.split())[:240], "start": base + match.start()})

        for m in _MONEY.finditer(sentence):
            label = _nearest(sentence, m.start(), m.end(), wanted=MONEY) or _named_by(title, MONEY)
            sign = fold(m.group("pre") or m.group("post"))
            unit = "$" if sign in ("$", "dolares", "dollars", "usd") else "£" if sign == "£" else "€"
            add(m, label, unit, round(_amount(m.group("a") or m.group("b")), 2))
        for m in _DATE.finditer(sentence):
            if m.group("iso"):
                value = m.group("iso")[5:]
            else:
                month = MONTHS.get(fold(m.group("month")))
                if not month or not 1 <= int(m.group("day")) <= 31:
                    continue
                value = f"{month:02d}-{int(m.group('day')):02d}"
            add(m, _nearest(sentence, m.start(), m.end(), wanted=DATED), "date", value)
        for m in _COUNT.finditer(sentence):
            unit = _UNIT.get(fold(m.group("unit")))
            if unit:
                add(m, unit[0], unit[0], int(m.group("n")))
        for m in _PHONE.finditer(sentence):
            digits = re.sub(r"\D", "", m.group())
            if 9 <= len(digits) <= 13:
                add(m, _nearest(sentence, m.start(), m.end(), wanted=("phone",)), "phone", digits[-9:])
    return out


def label_name(label, lang="es") -> str:
    es, en = _NAMES.get(label, (label, label))
    return es if lang == "es" else en


def compare(here, there) -> list[dict]:
    """Figures of ``there`` (``[(source, figures)]``) that disagree with one of ``here`` about the same magnitude:
    ``[{label, unit, here: figure, there: [{**source, ...figure}], agree: [source]}]``. A magnitude with several
    values in the same text is a list of things, not one datum, and is left out."""
    mine = {}
    for figure in here:
        mine.setdefault((figure["label"], figure["unit"]), []).append(figure)
    out = []
    for key, rows in mine.items():
        if len({row["value"] for row in rows}) != 1:
            continue
        others, agree = [], []
        for source, found in there:
            values = {}
            for figure in found:
                if (figure["label"], figure["unit"]) == key:
                    values.setdefault(figure["value"], figure)
            if rows[0]["value"] in values:
                agree.append(source)
            elif len(values) == 1:
                figure = next(iter(values.values()))
                others.append({**source, "shown": figure["shown"], "value": figure["value"], "quote": figure["quote"]})
        if others:
            out.append({"label": key[0], "unit": key[1], "here": rows[0], "there": others, "agree": agree})
    return out
