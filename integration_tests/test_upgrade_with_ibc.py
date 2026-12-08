import pytest

from .ibc_utils import (
    assert_hermes_transfer,
    assert_ibc_transfer_flow,
    prepare_network,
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
    ensure_comet_mempool_app,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.skipped]

WAIT_HEIGHT = 16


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


async def test_cosmovisor_upgrade(custom_mantra: Mantra):
    c = custom_mantra

    def upgrade(plan):
        do_upgrade(c.ibc1, plan, c.ibc1.cosmos_cli().block_height() + WAIT_HEIGHT)

    # upgrade mid-flow, so the transfers back exercise a migrated chain
    await assert_ibc_transfer_flow(c, upgrade_cb=lambda: upgrade("v8.8.0"))
    # v8.10.0-pre.1 removes the ICA module and its IBC routes
    upgrade("v8.10.0-pre.1")
    # v8.11.0 brings ibc-go v11 and the app-side mempool; transfers still relay
    ensure_comet_mempool_app(c.ibc1.base_dir)
    upgrade("v8.11.0")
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
