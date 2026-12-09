import json
import sys
from types import SimpleNamespace

import pytest

from mopple_hoard.migrate import IMPORTERS, Importer
from mopple_hoard.migrate.__main__ import main


@pytest.fixture
def cli(tmp_path, monkeypatch):
    source = tmp_path / "snapshot"
    destination = tmp_path / "destination"
    calls = []

    def plan(path, **options):
        calls.append(("plan", path, options))
        return {"planned": 1}

    def run(path, store, dry_run=True, **options):
        calls.append(("run", path, store, dry_run, options))
        return {"complete": True, "dry_run": dry_run}

    monkeypatch.setattr(Importer, "load", lambda self: SimpleNamespace(plan=plan, run=run))
    monkeypatch.setenv("MOPPLE_DATA_DIR", str(destination))
    return source, destination, calls


@pytest.mark.parametrize("command,flags", [("plan", []), ("run", []), ("run", ["--dry-run"])])
def test_preview_never_opens_store(cli, command, flags, monkeypatch, capsys):
    source, destination, calls = cli
    monkeypatch.setitem(sys.modules, "mopple_hoard.store", None)
    assert main([command, "--source", "hub", "--source-path", str(source), *flags]) == 0
    report = json.loads(capsys.readouterr().out)
    if command == "plan":
        assert calls == [("plan", source, {})]
        assert report == {"planned": 1}
    else:
        assert calls == [("run", source, None, True, {})]
        assert report["dry_run"] is True
    assert not destination.exists()


def test_apply_opens_only_explicit_store(cli, monkeypatch, capsys):
    source, implicit, calls = cli
    explicit = source.parent / "explicit"
    opened = []
    store = object()

    def open_store(path):
        opened.append(path)
        return store

    monkeypatch.setitem(sys.modules, "mopple_hoard.store", SimpleNamespace(open_store=open_store))
    assert main(["run", "--source", "hub", "--source-path", str(source),
                 "--apply", "--data-dir", str(explicit)]) == 0
    assert opened == [explicit]
    assert calls == [("run", source, store, False, {})]
    assert json.loads(capsys.readouterr().out)["dry_run"] is False
    assert not implicit.exists()


@pytest.mark.parametrize("command,source_key,flags", [
    ("plan", "hub", ["--apply"]),
    ("run", "hub", ["--apply"]),
    ("run", "hub", ["--data-dir", "unused"]),
    ("run", "hub", ["--apply", "--dry-run"]),
    ("run", "hub", ["--output-dir", "unused"]),
    ("plan", "hub", ["--catalog-data-dir", "unused"]),
    ("run", "operational-a", ["--apply"]),
    ("run", "operational-b", ["--apply"]),
    ("run", "unknown", []),
])
def test_invalid_arguments_never_dispatch(cli, command, source_key, flags):
    source, destination, calls = cli
    with pytest.raises(SystemExit) as error:
        main([command, "--source", source_key, "--source-path", str(source), *flags])
    assert error.value.code == 2
    assert calls == []
    assert not destination.exists()


def test_operational_destinations(cli):
    source, destination, calls = cli
    args = ["run", "--source", "operational-a", "--source-path", str(source),
            "--output-dir", str(destination)]
    assert main(args) == 0
    assert main([*args, "--apply"]) == 0
    assert main(["plan", "--source", "operational-b", "--source-path", str(source),
                 "--catalog-data-dir", str(destination)]) == 0
    assert calls == [
        ("run", source, destination, True, {}),
        ("run", source, destination, False, {}),
        ("plan", source, {"data_dir": destination}),
    ]


@pytest.mark.parametrize("source_key", ["links", "talos", "agents"])
def test_preview_for_importers_that_require_destination_reads(cli, source_key, capsys):
    source, destination, calls = cli
    assert main(["run", "--source", source_key, "--source-path", str(source)]) == 0
    assert calls == [("plan", source, {})]
    assert json.loads(capsys.readouterr().out) == {"planned": 1, "dry_run": True}
    assert not destination.exists()


def test_report_preserved_when_importer_reports_failure(cli, monkeypatch, capsys):
    report = {"complete": False, "pending": 2}
    monkeypatch.setattr(Importer, "load",
                        lambda self: SimpleNamespace(run=lambda *args, **kwargs: report))
    assert main(["run", "--source", "hub", "--source-path", "fixture"]) == 1
    assert json.loads(capsys.readouterr().out) == report


def test_registry_resolves_only_selected_source(monkeypatch):
    imports = []

    def import_module(module, package):
        imports.append((module, package))
        return SimpleNamespace()

    monkeypatch.setattr("mopple_hoard.migrate.import_module", import_module)
    assert len(IMPORTERS) == 17
    assert not imports
    IMPORTERS["data-files-photos"].load()
    assert imports == [(".data_files_photos", "mopple_hoard.migrate")]
