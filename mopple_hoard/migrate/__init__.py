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
    #: The apps whose items the importer writes: the ``<app>`` of the ``hoard://<app>/...`` URIs it creates, which
    #: becomes their ``origin_app``. An importer that reads one of several apps (by the tables it finds) lists them all;
    #: a refresh plan may name the ones a source holds. Empty for importers that do not write to the store.
    apps: tuple[str, ...] = ()

    def load(self) -> ModuleType:
        return import_module(f".{self.key.replace('-', '_')}", __name__)


IMPORTERS = {
    importer.key: importer
    for importer in (
        Importer("faustus-brain", apps=("faustus",)),
        Importer("faustus-memory", apps=("faustus",)),
        Importer("faustus-documents", apps=("faustus",)),
        Importer("faustus-context", apps=("faustus",)),
        Importer("hub", apps=("agora",)),
        Importer("writer-library", apps=("borges", "scheherazade", "writer")),
        Importer("hypatia", apps=("hypatia",)),
        Importer("darwin", apps=("darwin",)),
        Importer("personal", apps=("people", "dorian")),
        Importer("links", preview_needs_store=True, apps=("links",)),
        Importer("vitruvius", apps=("vitruvius", "babel")),
        Importer("documents", apps=("kafka", "coase", "cicero")),
        Importer("talos", preview_needs_store=True, apps=("talos",)),
        Importer("data-files-photos", apps=("nightingale", "atlas", "daguerre")),
        Importer("operational-a", destination="fragments"),
        Importer("operational-b", destination="report", catalog=True),
        Importer("agents", preview_needs_store=True, apps=("agents",)),
    )
}
