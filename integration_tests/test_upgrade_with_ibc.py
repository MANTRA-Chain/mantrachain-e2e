import pytest
import requests

from .ibc_utils import (
    LEGACY_RATE_LIMIT_URL,
    RATE_LIMIT_CHANNEL,
    assert_hermes_transfer,
    assert_ibc_transfer_flow,
    prepare_network,
    query_rate_limit,
    query_rate_limits,
    submit_rate_limit,
)
from .network import Mantra
from .upgrade_utils import (
    build_upgrade_package,
    do_upgrade,
    post_init,
    remove_upgrades,
)
from .utils import (
    CMD,
    api_url,
    ensure_comet_mempool_app,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.skipped]

WAIT_HEIGHT = 16
MAX_PERCENT_SEND = 30
MAX_PERCENT_RECV = 50


def add_legacy_rate_limit(chain, tmp_path):
    "Set a limit through ibc-apps' ratelimit.v1 msg, before the swap."
    submit_rate_limit(
        chain,
        tmp_path,
        "Add",
        legacy=True,
        channel_or_client_id=RATE_LIMIT_CHANNEL,
        max_percent_send=str(MAX_PERCENT_SEND),
        max_percent_recv=str(MAX_PERCENT_RECV),
        duration_hours="24",
    )
    assert query_rate_limits(chain, LEGACY_RATE_LIMIT_URL)


def assert_rate_limit_migrated(chain):
    "The pre-swap limit survives the move to ibc-go v11's module."
    limit = query_rate_limit(chain)
    assert limit["quota"]["max_percent_send"] == str(MAX_PERCENT_SEND), limit
    assert limit["quota"]["max_percent_recv"] == str(MAX_PERCENT_RECV), limit
    # ibc-apps' module reported consensus version 1, so the upgrade runs
    # ibc-go's Migrate1to2 and the module lands on ibc-go's version
    path = "/cosmos/upgrade/v1beta1/module_versions?module_name=ratelimit"
    rsp = requests.get(api_url(chain, path)).json()
    assert rsp.get("module_versions") == [{"name": "ratelimit", "version": "2"}], rsp


@pytest.fixture(scope="module")
def custom_mantra(request, tmp_path_factory):
    chain = request.config.getoption("chain_config")
    name = "cosmovisor_with_ibc"
    path = tmp_path_factory.mktemp(name)
    upgrades = path / "upgrades"
    build_upgrade_package(upgrades)
    genesis = "v8.7.0-pre.1"
    binary = str(upgrades / f"{genesis}/bin/{CMD}")
    yield from prepare_network(
        path,
        name,
        chain=chain,
        b_chain="evm-canary-net-1",
        cmd="evmd",
        post_init=post_init,
        chain_binary=f"evmd,{binary}",
        genesis=genesis,
    )
    remove_upgrades(upgrades)


async def test_cosmovisor_upgrade(custom_mantra: Mantra, tmp_path):
    c = custom_mantra

    def upgrade(plan):
        do_upgrade(c.ibc1, plan, c.ibc1.cosmos_cli().block_height() + WAIT_HEIGHT)

    # upgrade mid-flow, so the transfers back exercise a migrated chain
    await assert_ibc_transfer_flow(c, upgrade_cb=lambda: upgrade("v8.8.0"))
    add_legacy_rate_limit(c.ibc1, tmp_path)
    # v8.10.0-pre.1 removes the ICA module and its IBC routes
    upgrade("v8.10.0-pre.1")
    # v8.11.0 swaps in ibc-go v11's rate limiting and the app-side mempool;
    # transfers still relay
    ensure_comet_mempool_app(c.ibc1.base_dir)
    upgrade("v8.11.0")
    assert_rate_limit_migrated(c.ibc1)
    cli1, cli2 = c.ibc1.cosmos_cli(), c.ibc2.cosmos_cli()
    assert_hermes_transfer(
        c.hermes,
        cli2,
        "signer2",
        5,
        cli1,
        cli1.address("signer1"),
        denom="atest",
        prefix="cosmos",
    )
    assert_hermes_transfer(c.hermes, cli1, "signer1", 6, cli2, cli2.address("signer2"))
