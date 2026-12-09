"""Registry for the snapshot importers and operational manifest generators."""

from dataclasses import dataclass
from importlib import import_module
from types import ModuleType


@dataclass(frozen=True)
class Importer:
    key: str
    destination: str = "store"
    catalog: bool = False
    preview_needs_store: bool = False

    def load(self) -> ModuleType:
        return import_module(f".{self.key.replace('-', '_')}", __name__)


IMPORTERS = {
    importer.key: importer
    for importer in (
        Importer("faustus-brain"),
        Importer("faustus-memory"),
        Importer("faustus-documents"),
        Importer("faustus-context"),
        Importer("hub"),
        Importer("writer-library"),
        Importer("hypatia"),
        Importer("darwin"),
        Importer("personal"),
        Importer("links", preview_needs_store=True),
        Importer("vitruvius"),
        Importer("documents"),
        Importer("talos", preview_needs_store=True),
        Importer("data-files-photos"),
        Importer("operational-a", destination="fragments"),
        Importer("operational-b", destination="report", catalog=True),
        Importer("agents", preview_needs_store=True),
    )
}
