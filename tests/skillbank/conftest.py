import pytest

from mopple_hoard.skillbank import open_bank
from tests.skill_fixtures import make_library


@pytest.fixture
def library(tmp_path):
    return make_library(tmp_path / "library")


@pytest.fixture
def bank(tmp_path):
    return open_bank(tmp_path / "data")


@pytest.fixture
def stocked(bank, library):
    bank.add_source("folder", str(library), label="Own library", license="own", state="shelved")
    bank.scan()
    return bank
