"""Which embedding model the bank searches by meaning with."""

from __future__ import annotations

import os


class FamilyEmbedder:
    """The family's shared embedding model, asked through the hub. Says it is unavailable instead of waiting when
    the hub or the app that keeps the model is closed."""

    def _ready(self) -> bool:
        from ..hoard_link import fam_embed
        return fam_embed.available()

    def embed_texts(self, texts, kind: str = "document") -> dict:
        from ..hoard_link import fam_embed
        if not self._ready():
            return {"ok": False, "kind": "not_available", "error": "The family embedding model is not running."}
        return fam_embed.embed_texts(list(texts), kind=kind, local_fallback=False)

    def embed_query(self, text: str) -> dict:
        from ..hoard_link import fam_embed
        if not self._ready():
            return {"ok": False, "kind": "not_available", "error": "The family embedding model is not running."}
        return fam_embed.embed_query(text, local_fallback=False)


def default_embedder():
    """This instance's own model when one is configured, else the family's; None when MOPPLE_FAMILY_EMBED=0."""
    from .. import embed
    provider = embed.provider()
    if provider.embed_status().get("ok"):
        return provider
    if os.environ.get("MOPPLE_FAMILY_EMBED", "1").strip().lower() in ("0", "false", "no", "off"):
        return None
    return FamilyEmbedder()
