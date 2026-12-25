import pytest
from lookup_site import catalog, contract, local_only, write

from browser_to_mcp import load_workflow


@pytest.fixture(scope="module")
def site():
    with catalog() as site:
        yield site


@pytest.fixture
def loaded(tmp_path, site):
    return load_workflow(write(tmp_path, contract(site)))


@pytest.fixture
def launches(site):
    site.requests.clear()
    with local_only() as count:
        yield count
