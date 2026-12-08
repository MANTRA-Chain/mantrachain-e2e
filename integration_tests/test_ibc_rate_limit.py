import pytest

from .ibc_utils import (
    assert_rate_limited_transfer,
    prepare_network,
)


@pytest.fixture(scope="module")
def ibc(request, tmp_path_factory):
    "prepare-network"
    name = "ibc"
    chain = request.config.getoption("chain_config")
    path = tmp_path_factory.mktemp("ibc-rate-limit")
    yield from prepare_network(path, name, chain)


def test_rate_limited_transfer(ibc, tmp_path):
    """Sends over the quota are rejected on the ICS4 send path.

    The middleware only sees outgoing transfers when it is wired as the ICS4
    wrapper of the callbacks middleware, so the rejection pins that wiring.
    """
    assert_rate_limited_transfer(ibc.ibc1, ibc.ibc2, tmp_path)
