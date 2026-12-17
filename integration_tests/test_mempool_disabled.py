from pathlib import Path

import pytest
import web3

from .network import setup_custom_mantra
from .utils import ADDRS, DEFAULT_DENOM, MEMPOOL_DISABLED, send_transaction


@pytest.fixture(scope="module")
def mantra_no_evm_mempool(request, tmp_path_factory):
    path = tmp_path_factory.mktemp("mantra-no-evm-mempool")
    cfg = Path(__file__).parent / "configs/receipt-indexer-off-mempool-off.jsonnet"
    chain = request.config.getoption("chain_config")
    yield from setup_custom_mantra(path, 26340, cfg, chain=chain)


def test_disabled_evm_mempool(mantra_no_evm_mempool):
    """Without the EVM mempool, comet's flood mempool carries cosmos txs.

    GetMempool hands json-rpc an untyped nil, so it serves queries and refuses
    submission instead of panicking on a nil pool.
    """
    c = mantra_no_evm_mempool
    cli = c.cosmos_cli()
    rsp = cli.transfer(
        cli.address("community"), cli.address("signer1"), f"1{DEFAULT_DENOM}"
    )
    assert rsp["code"] == 0, rsp["raw_log"]

    w3 = c.w3
    assert w3.eth.get_block("latest")["number"] > 0
    with pytest.raises(web3.exceptions.Web3RPCError, match=MEMPOOL_DISABLED):
        send_transaction(w3, {"to": ADDRS["signer1"], "value": 1})
    assert w3.provider.make_request("txpool_status", [])["result"]["queued"] == "0x0"
