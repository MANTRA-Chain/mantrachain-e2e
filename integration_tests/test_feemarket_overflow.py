import asyncio
import json
import math
from decimal import Decimal

import pytest
from eth_contract.utils import sign_transaction

from .network import setup_mantra
from .utils import ACCOUNTS, CHAIN_ID, DEFAULT_DENOM, w3_wait_for_new_blocks_async

pytestmark = pytest.mark.asyncio

# ValidateBasic caps a single tx's declared gas at MaxInt64.
MAX_INT64 = (1 << 63) - 1
# Largest LegacyDec in 1e-18 units (cosmossdk.io/math legacy_dec.go upperLimit).
LEGACY_DEC_MAX = 2**256 * 10**18 - 1


@pytest.fixture(scope="module")
def overflow_mantra(request, tmp_path_factory):
    yield from setup_mantra(request, tmp_path_factory, "feemarket_overflow", 27500)


@pytest.fixture(scope="module")
def recheck_mantra(request, tmp_path_factory):
    yield from setup_mantra(request, tmp_path_factory, "fee_recheck_overflow", 27600)


def sign_send(cli, sender, tx_file, price, **kwargs):
    "Sign a bank send from `sender` at `price` per gas and write it to `tx_file`."
    unsigned = cli.transfer(
        cli.address(sender),
        cli.address("signer2"),
        f"1{DEFAULT_DENOM}",
        gas_prices=f"{price}{DEFAULT_DENOM}",
        generate_only=True,
        **kwargs,
    )
    tx_file.write_text(json.dumps(cli.sign_tx_json(unsigned, cli.address(sender))))
    return tx_file


def broadcast(cli, tx_file):
    "Broadcast without waiting for inclusion and return the tx hash."
    rsp = json.loads(
        cli.raw("tx", "broadcast", tx_file, node=cli.node_rpc, output="json")
    )
    assert rsp["code"] == 0, rsp["raw_log"]
    return rsp["txhash"]


async def test_feemarket_gaswanted_overflow_no_halt(overflow_mantra, tmp_path):
    """Txs whose declared gas sums past MaxInt64 must not halt the chain.

    Osaka caps an EVM tx at 2**24 gas (EIP-7825), so the gas is declared by
    Cosmos txs, which have no such cap.
    """
    w3 = overflow_mantra.async_w3
    cli = overflow_mantra.cosmos_cli()

    # both txs must land in one block to overflow gasWanted; retry if they are
    # split across blocks
    for _ in range(5):
        price = max(math.ceil(Decimal(cli.query_base_fee())), 1)
        # a Cosmos tx pays gas * price in full, there is no refund
        balance = cli.balance(cli.address("community"))
        assert MAX_INT64 * price <= balance, (MAX_INT64, price, balance)
        tx_files = [
            sign_send(cli, "community", tmp_path / "max.json", price, gas=MAX_INT64),
            sign_send(cli, "signer1", tmp_path / "plain.json", price),
        ]
        hashes = await asyncio.gather(
            *(asyncio.to_thread(broadcast, cli, tx_file) for tx_file in tx_files)
        )
        results = [cli.event_query_tx_for(h) for h in hashes]
        assert all(r["code"] == 0 for r in results), results
        if results[0]["height"] == results[1]["height"]:
            break
    else:
        pytest.fail("could not land both txs in the same block")

    # advancing past the overflowing block proves the clamp works — a vulnerable
    # node would have halted in that block's EndBlock
    await asyncio.wait_for(w3_wait_for_new_blocks_async(w3, 3), timeout=60)


async def flood_block(w3, acct, nonce, base_fee, count=25):
    """Overfill a block with high-tip transfers from `nonce`, raising the base
    fee. Returns the next nonce: evmd's pending nonce ignores queued txs.
    `base_fee` is x/feemarket's: the latest eth block errors until cometbft
    has indexed its txs."""
    base_fee = math.ceil(base_fee)
    for i in range(count):
        signed = await sign_transaction(
            w3,
            acct,
            to=acct.address,
            value=0,
            gas=21000,
            maxFeePerGas=base_fee * 4 + 10,
            maxPriorityFeePerGas=base_fee * 2 + 10,
            nonce=nonce + i,
        )
        await w3.eth.send_raw_transaction(signed.raw_transaction)
    return nonce + count


def node_pids(mantra):
    "The nodes' pids; supervisord restarts a crashed node under a new one."
    nodes = [f"{CHAIN_ID}-node{i}" for i in range(len(mantra.config["validators"]))]
    return mantra.supervisorctl("pid", *nodes).split()


async def test_dynamic_fee_recheck_overflow_no_halt(recheck_mantra, tmp_path):
    """A pending near-max tip cap must not crash nodes on recheck (GHSA-2m6r-q6x4-4w5g).

    The fee checker formed baseFee + tipCap, which overflows LegacyDec once the
    base fee rises after admission, and the async recheck ran it without a
    recover.
    """
    w3 = recheck_mantra.async_w3
    cli = recheck_mantra.cosmos_cli()
    base_fee = Decimal(cli.query_base_fee())

    # baseFee + tipCap sits one unit below the max, so any rise overflows it
    tip_cap = LEGACY_DEC_MAX - int(base_fee.scaleb(18)) - 1
    sender = cli.address("community")
    # a fee cap 5 above the base fee prices the tx below the flood's tip of 10,
    # yet keeps it valid, and overflowing, through the first rises of 1 a block
    unsigned = cli.transfer(
        sender,
        cli.address("signer2"),
        f"1{DEFAULT_DENOM}",
        gas=200000,
        gas_prices=f"{base_fee + 5}{DEFAULT_DENOM}",
        generate_only=True,
    )
    signed = cli.sign_tx_json(
        unsigned,
        sender,
        max_priority_price=f"{tip_cap // 10**18}.{tip_cap % 10**18:018d}",
    )

    # queue the backlog first, so the tx is starved from its first block on
    flood = ACCOUNTS["signer1"]
    nonce = await w3.eth.get_transaction_count(flood.address)
    nonce = await flood_block(w3, flood, nonce, base_fee, count=50)
    pids = node_pids(recheck_mantra)
    # broadcast_tx_json would wait for an inclusion that must not happen
    tx_file = tmp_path / "tx.json"
    tx_file.write_text(json.dumps(signed))
    rsp = json.loads(
        cli.raw("tx", "broadcast", tx_file, node=cli.node_rpc, output="json")
    )
    assert rsp["code"] == 0, rsp["raw_log"]

    for _ in range(40):
        nonce = await flood_block(w3, flood, nonce, base_fee)
        await w3_wait_for_new_blocks_async(w3, 1)
        if Decimal(cli.query_base_fee()) > base_fee:
            break
    else:
        pytest.fail("base fee never rose")
    # not included, so it was rechecked at the raised base fee
    assert not cli.tx_search_rpc(f"tx.hash='{rsp['txhash']}'")

    await asyncio.wait_for(w3_wait_for_new_blocks_async(w3, 5), timeout=120)
    # a vulnerable node panics in that recheck
    assert node_pids(recheck_mantra) == pids
