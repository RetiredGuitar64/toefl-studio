import pytest

from app import config


@pytest.fixture(scope="session")
def local_bank():
    """Integration scenarios that exercise the separately installed exam corpus."""
    if not config.bank_source().is_file():
        pytest.skip("requires the local exam corpus")
