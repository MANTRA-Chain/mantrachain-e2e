import pytest
import requests

from .network import setup_mantra
from .upgrade_utils import do_upgrade, setup_mantra_upgrade

WAIT_HEIGHT = 16


@pytest.fixture(scope="module")
def mantra(request, tmp_path_factory):
    yield from setup_mantra(request, tmp_path_factory, "median-time", 27700)


@pytest.fixture(scope="module")
def unpatched(request, tmp_path_factory):
    "Two equal validators too, starting on v8.8.0, which predates the patch."
    chain = request.config.getoption("chain_config")
    yield from setup_mantra_upgrade(tmp_path_factory, chain, 27720, genesis="v8.8.0")


def nanos(ts):
    "An RFC 3339 timestamp padded to nanoseconds, so that strings sort by time."
    seconds, _, fraction = ts.rstrip("Z").partition(".")
    return f"{seconds}.{fraction:0<9}"


def takes_later_vote(cli, height):
    "Whether block `height` took the later of its last commit's two vote times."

    def rpc(path, **params):
        return requests.get(f"{cli.node_rpc_http}/{path}", params=params).json()

    validators = rpc("validators", height=height - 1)["result"]["validators"]
    assert len(validators) == 2, validators
    assert len({v["voting_power"] for v in validators}) == 1, validators
    block = rpc("block", height=height)["result"]["block"]
    votes = block["last_commit"]["signatures"]
    earlier, later = sorted(nanos(vote["timestamp"]) for vote in votes)
    time = nanos(block["header"]["time"])
    assert earlier < later and time in (earlier, later), (earlier, later, time)
    return time == later


def test_block_time_needs_more_than_half_the_power(mantra):
    """
    A block's time is the power-weighted median of the last commit's vote times.
    Before the GHSA-xhmq-g59g-c4cv patch half the power was enough, so of two
    equal validators the earlier vote set the time alone.
    """
    cli = mantra.cosmos_cli()
    assert takes_later_vote(cli, cli.block_height())


@pytest.mark.slow
@pytest.mark.skipped
def test_patched_binary_accepts_unpatched_block_times(unpatched):
    """
    The patch still accepts the unpatched median when validating, or the patched
    binary could not replay the block an upgrade stopped at.
    """
    cli = unpatched.cosmos_cli()
    target = cli.block_height() + WAIT_HEIGHT
    cli = do_upgrade(unpatched, "v8.10.0-pre.1", target)
    # an unpatched validator built the block at the upgrade height
    assert not takes_later_vote(cli, target)
    assert takes_later_vote(cli, target + 1)
