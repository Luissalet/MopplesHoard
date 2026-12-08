"""One ranked pool out of several retrieval signals.

Each signal (text match, tag match, the skill's own name, meaning) proposes skills with a score. A skill's strength blends how much of the
need its headline covers with the signal's own score, fades with its position inside the signal, and grows when
other signals propose it too. Weak proposals are cut relative to the strongest one, not at a fixed threshold, and a
single budget is spent across all signals. Pure functions: no storage, no clock.
"""

from __future__ import annotations

from ._text import containment

DEFAULTS = {
    "coverage_weight": 0.55,   # weight of need coverage against the signal's score
    "rank_decay": 0.95,        # fade per position inside one signal
    "agree_gain": 0.35,        # boost per other signal that proposes the same skill, scaled by strength
    "agree_cap": 0.5,
    "prune_ratio": 0.35,       # keep what reaches this share of the strongest
    "twin_overlap": 0.92,      # headline overlap above which two skills count as the same suggestion
}


def pool(signals: dict[str, list[tuple[str, float]]], coverage: dict[str, float], priors: dict[str, float],
         **tune) -> list[dict]:
    """Every proposed skill with its strength, strongest first. ``signals`` maps a signal name to (slug, score in
    0..1) ordered best first; ``coverage`` and ``priors`` are per slug."""
    t = {**DEFAULTS, **tune}
    w = min(max(t["coverage_weight"], 0.0), 1.0)
    by_slug: dict[str, dict] = {}
    for signal, proposals in signals.items():
        position, previous = -1, None
        for slug, score in proposals:
            score = min(max(float(score), 0.0), 1.0)
            if previous is None or score < previous - 1e-9:  # equal scores share a position
                position, previous = position + 1, score
            strength = (w * coverage.get(slug, 0.0) + (1.0 - w) * score) * t["rank_decay"] ** position
            entry = by_slug.setdefault(slug, {"slug": slug, "signals": {}, "base": 0.0})
            entry["signals"][signal] = round(score, 4)
            entry["base"] = max(entry["base"], strength)
    out = []
    for entry in by_slug.values():
        agree = len(entry["signals"]) - 1
        boost = min(agree * t["agree_gain"] * entry["base"], t["agree_cap"])
        entry["agreement"] = agree
        entry["score"] = entry["base"] * (1.0 + boost) * priors.get(entry["slug"], 1.0)
        out.append(entry)
    out.sort(key=lambda e: (-e["score"], e["slug"]))
    return out


def select(ranked: list[dict], heads: dict[str, frozenset], limit: int, **tune) -> list[dict]:
    """The survivors: at most ``limit``, none far weaker than the best, no two that say the same thing."""
    t = {**DEFAULTS, **tune}
    if limit <= 0 or not ranked:
        return []
    floor = ranked[0]["score"] * t["prune_ratio"]
    kept: list[dict] = []
    for entry in ranked:
        if len(kept) >= limit or entry["score"] < floor or entry["score"] <= 0:
            break
        head = heads.get(entry["slug"], frozenset())
        if any(containment(head, heads.get(k["slug"], frozenset())) >= t["twin_overlap"] for k in kept):
            continue
        kept.append(entry)
    return kept
