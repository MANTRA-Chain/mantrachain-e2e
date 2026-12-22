import base64
import json
import math
from decimal import Decimal

import pytest
import requests
from eth_account import Account
from pystarport.utils import w3_wait_for_new_blocks, wait_for_fn, wait_for_new_blocks
from web3 import Web3

from .network import setup_mantra
from .utils import (
    ACCOUNTS,
    ADDRS,
    DEFAULT_DENOM,
    DEFAULT_GAS,
    KEYS,
    Greeter,
    broadcast_tx_sync,
    module_address,
    send_raw_transactions,
    send_txs,
    sign_transaction,
    submit_gov_proposal,
)

SPAM_TXS = 4
EVM_SPAMMERS = 3
TRANSFER_GAS = 21_000
TX_GAS_CAP = 16_777_216  # EIP-7825


@pytest.fixture(scope="module")
def mantra_mempool(request, tmp_path_factory):
    yield from setup_mantra(request, tmp_path_factory, "long_timeout_commit", 26300)


@pytest.fixture(scope="module")
def mantra_mempool_off(request, tmp_path_factory):
    yield from setup_mantra(request, tmp_path_factory, "mempool_off", 27800)


@pytest.mark.flaky(max_runs=5)
def test_mempool(mantra_mempool):
    w3: Web3 = mantra_mempool.w3
    filter = w3.eth.filter("pending")
    assert filter.get_new_entries() == []

    cli = mantra_mempool.cosmos_cli(0)
    # test contract
    wait_for_new_blocks(cli, 1, sleep=0.1)
    block_num_2 = w3.eth.get_block_number()
    print(f"block number contract begin at height: {block_num_2}")
    greeter = Greeter("Greeter")
    greeter.deploy(w3)
    contract = greeter.contract
    tx = contract.functions.setGreeting("world").build_transaction()
    signed = sign_transaction(w3, tx)
    txhash = w3.eth.send_raw_transaction(signed.raw_transaction)
    w3.eth.wait_for_transaction_receipt(txhash)
    # check tx in mempool
    new_txs = filter.get_new_entries()
    assert txhash in new_txs

    greeter_call_result = contract.caller.greet()
    assert "world" == greeter_call_result

    # check mempool
    all_pending = w3.eth.get_filter_changes(filter.filter_id)
    print(f"all pending tx hash after block: {all_pending}")
    assert len(all_pending) == 0

    to = ADDRS["community"]
    params = {"gasPrice": w3.eth.gas_price}
    block_num_0, sended_hash_set = send_txs(
        w3, cli, to, [v for k, v in KEYS.items() if k != "signer1"], params
    )
    print(f"all send tx hash: {sended_hash_set} at {block_num_0}")

    all_pending = w3.eth.get_filter_changes(filter.filter_id)
    assert len(all_pending) == len(KEYS.items()) - 1

    block_num_1 = w3.eth.get_block_number()
    print(f"block_num_1 {block_num_1}")

    # check after max 10 blocks
    for i in range(10):
        all_pending = w3.eth.get_filter_changes(filter.filter_id)
        if len(all_pending) == 0:
            break
        wait_for_new_blocks(cli, 1, sleep=0.1)
    assert len(all_pending) == 0
    # get_filter_changes only reports new hashes, so wait for the txs here:
    # a pending one breaks the sequence of next test's tx
    for txhash in sended_hash_set:
        w3.eth.wait_for_transaction_receipt(txhash)


def test_left_out_spam_txs_take_no_block_gas(mantra_mempool, tmp_path):
    """
    A tx is charged 10 gas per byte before its fee is found unpaid: 12 spam txs
    of 690 KB cost a block of gas, which they must not keep once left out. They
    need full-size blocks, so this runs before test_mempool_nonce.
    """
    spam_cosmos(mantra_mempool, tmp_path, spammers=12, txs=1, gas=16_000_000, msgs=4800)


@pytest.mark.flaky(max_runs=5)
def test_mempool_nonce(mantra_mempool, tmp_path):
    """
    test the nonce logic in check-tx after new block is created.

    we'll insert several transactions into mempool with increasing nonces,
    the tx body is so large that they won't be included in next block at the same time,
    then we'll try to send a new tx with local nonce to see if it still get accepted
    even if check-tx state get reset.

    the expected behavior is when mempool.recheck=true, this test should pass, because
    although check-tx state get reset when new blocks generated, but recheck logic will
    bring it back in sync with pending txs, so the client can keep sending new
    transactions with local nonce.
    """
    w3: Web3 = mantra_mempool.w3
    cli = mantra_mempool.cosmos_cli()
    p = cli.get_params("consensus")
    # adjust to 128KB txMaxSize to avoid oversized data when broadcast
    max_bytes = 131072
    p["block"]["max_bytes"] = max_bytes
    p["evidence"]["max_bytes"] = max_bytes
    p.pop("version", None)
    submit_gov_proposal(
        mantra_mempool,
        tmp_path,
        messages=[
            {
                "@type": "/cosmos.consensus.v1.MsgUpdateParams",
                "authority": module_address("gov"),
                **p,
            }
        ],
        event_query_tx=False,
    )
    p = cli.get_params("consensus")
    assert int(p["block"]["max_bytes"]) == max_bytes
    sender = ADDRS["community"]
    # read once: it fails on a block whose txs comet has not indexed yet
    gas_price = w3.eth.gas_price

    def next_height():
        "The app's height: comet reports a block before the app commits it."
        w3_wait_for_new_blocks(w3, 1, sleep=0.1)
        return w3.eth.get_block_number()

    height = next_height()  # a fresh block, the next proposal is a block time away
    orig_nonce = w3.eth.get_transaction_count(sender)
    local_nonce = orig_nonce
    tx_bytes = max_bytes // 2 + 1  # can only include one tx at a time

    def send_with_nonce(nonce):
        tx = {
            "to": ADDRS["signer1"],
            "value": 1,
            "gas": 4121000,
            "gasPrice": gas_price,
            "data": "0x" + "00" * tx_bytes,
            "nonce": nonce,
        }
        signed = sign_transaction(w3, tx, KEYS["community"])
        txhash = w3.eth.send_raw_transaction(signed.raw_transaction)
        return txhash

    for i in range(3):
        txhash = send_with_nonce(local_nonce)
        print(f"txhash: {txhash.hex()}")
        local_nonce += 1

    new_height = next_height()
    assert orig_nonce + (new_height - height) == w3.eth.get_transaction_count(sender)
    assert orig_nonce + 3 == local_nonce

    for i in range(3):
        # send a new tx with the next nonce
        txhash = send_with_nonce(local_nonce)
        print(f"txhash: {txhash.hex()}")
        local_nonce += 1

        new_height = next_height()
        assert orig_nonce + (new_height - height) == w3.eth.get_transaction_count(
            sender
        )
        assert orig_nonce + 4 + i == local_nonce


def fee_gas_price(cli):
    "the lowest gas price that CheckTx and DeliverTx accept in the next block"
    params = cli.get_params("feemarket")
    return max(
        math.ceil(Decimal(cli.query_base_fee())),
        math.ceil(Decimal(params.get("min_gas_price", 0))),
    )


def signed_transfer(
    cli, tmp_path, sender, to, amount, price, number, sequence, gas=DEFAULT_GAS, msgs=1
):
    "msgs bank sends in a tx signed for a sequence the node has not seen committed yet"
    unsigned = cli.transfer(
        sender,
        to,
        f"{amount}{DEFAULT_DENOM}",
        generate_only=True,
        gas=gas,
        gas_prices=f"{price}{DEFAULT_DENOM}",
    )
    unsigned["body"]["messages"] *= msgs
    # --offline keeps the sequence from the flags instead of the committed one
    signed = cli.sign_tx_json(
        unsigned, sender, offline=True, account_number=number, sequence=sequence
    )
    path = tmp_path / f"{sender}-{sequence}.json"
    path.write_text(json.dumps(signed))
    return base64.b64decode(cli.encode_signed_tx(path))


def assert_spam_left_out(cli, broadcast, drained):
    """
    CheckTx only takes a tx's fee off its own state, never what its messages
    spend (cosmos-sdk#4695). So an account can send a tx that drains it and,
    behind it, spam txs whose fees it can then not pay: in a block those take
    their gas and fail without paying.

    PrepareProposal executes the txs it selects, so it leaves the spam out.
    broadcast sends both kinds of tx within one block time and drained tells
    when the drain txs have run: no tx may fail in a block by then, nor in the
    two after. Returns the last height before the broadcast.
    """
    start = wait_for_new_blocks(cli, 1, sleep=0.1)
    broadcast()
    wait_for_fn("drain txs", drained)
    end = wait_for_new_blocks(cli, 2)
    failed = []
    for height in range(start + 1, end + 1):
        url = f"{cli.node_rpc_http}/block_results?height={height}"
        failed += [
            (height, result["log"].strip().splitlines()[-1])
            for result in requests.get(url).json()["result"]["txs_results"] or []
            if result["code"]
        ]
    assert not failed, f"{len(failed)} txs failed in a block, unpaid: {failed[:3]}"
    return start


def spam_cosmos(chain, tmp_path, spammers=1, txs=SPAM_TXS, gas=DEFAULT_GAS, msgs=1):
    """
    assert_spam_left_out with Cosmos txs: every spammer sends a drain tx with
    txs spam txs of msgs bank sends behind it, then a cheaper tx must make the
    next block.
    """
    cli = chain.cosmos_cli()
    # a Cosmos tx pays gas * price in full, there is no refund
    price = fee_gas_price(cli)
    spam_price = 2 * price  # proposed ahead of the cheaper tx
    drain = txs * gas * spam_price  # the fees of the spam txs
    # CheckTx takes the fees of all txs off its own state; the drain leaves one
    # unit behind, which cannot pay a fee
    fund = DEFAULT_GAS * spam_price + drain + 1

    def sign(*args):
        return signed_transfer(cli, tmp_path, *args)

    # signer1 funds throwaway accounts: no other test of this module spends it
    funder, sink = cli.address("signer1"), cli.address("signer2")
    account = cli.account(funder)["account"]["value"]
    number, sequence = account["account_number"], int(account.get("sequence", 0))
    addrs = []
    for i in range(spammers):
        addrs.append(cli.create_account(f"{tmp_path.name}-{i}")["address"])
        raw = sign(funder, addrs[i], fund, price, number, sequence + i)
        assert broadcast_tx_sync(cli, raw)["code"] == 0
    wait_for_fn("funds", lambda: cli.balance(addrs[-1]) == fund)
    honest = sign(funder, funder, 1, price, number, sequence + spammers)

    raw_txs = []
    for addr in addrs:
        number = cli.account(addr)["account"]["value"]["account_number"]
        raw_txs.append(sign(addr, sink, drain, spam_price, number, 0))
        raw_txs += [
            sign(addr, addr, 1, spam_price, number, n + 1, gas, msgs)
            for n in range(txs)
        ]

    def broadcast():
        for i, raw in enumerate(raw_txs + [honest]):
            rsp = broadcast_tx_sync(cli, raw)
            assert rsp["code"] == 0, f"tx{i} rejected by CheckTx: {rsp}"

    drained = cli.balance(sink) + spammers * drain
    start = assert_spam_left_out(cli, broadcast, lambda: cli.balance(sink) == drained)
    block = requests.get(f"{cli.node_rpc_http}/block?height={start + 1}").json()
    landed = block["result"]["block"]["data"]["txs"]
    assert base64.b64encode(honest).decode() in landed, "the honest tx waited"


def test_spam_txs_are_left_out_of_the_block(mantra_mempool, tmp_path):
    "Cosmos txs: CheckTx admits them all."
    spam_cosmos(mantra_mempool, tmp_path)


def spam_evm(chain, queued_first=False):
    """
    assert_spam_left_out with EVM txs, from a few accounts whose spam txs
    declare the rest of the block, then a tx that must make the next block.
    queued_first sends the spam before the drains, behind a nonce gap, and to
    every node, as such txs are not gossiped.
    """
    w3, cli = chain.w3, chain.cosmos_cli()
    max_gas = int(cli.get_params("consensus")["block"]["max_gas"])
    price = w3.eth.gas_price
    funds = max_gas * price + 10**16  # pays the fees of a block of gas
    drain = funds - TRANSFER_GAS * price
    n, last = divmod(max_gas - TRANSFER_GAS, TX_GAS_CAP)
    spam_gas = [TX_GAS_CAP] * n + ([last] if last else [])
    sink = Account.create().address

    def sign(acct, nonce, to, value, gas):
        tx = {"nonce": nonce, "to": to, "value": value, "gas": gas, "gasPrice": price}
        return sign_transaction(w3, tx, acct.key).raw_transaction

    spammers = [Account.create() for _ in range(EVM_SPAMMERS)]
    funder = ACCOUNTS["signer1"]
    nonce = w3.eth.get_transaction_count(funder.address)
    hashes = [
        w3.eth.send_raw_transaction(
            sign(funder, nonce + i, acct.address, funds, TRANSFER_GAS)
        )
        for i, acct in enumerate(spammers)
    ]
    for txhash in hashes:
        assert w3.eth.wait_for_transaction_receipt(txhash).status == 1

    drains = [sign(acct, 0, sink, drain, TRANSFER_GAS) for acct in spammers]
    spam = [
        sign(acct, i, acct.address, 0, gas)
        for acct in spammers
        for i, gas in enumerate(spam_gas, 1)
    ]
    honest_tx = sign(funder, nonce + EVM_SPAMMERS, funder.address, 0, TRANSFER_GAS)
    nodes = [w3]
    if queued_first:
        nodes = [chain.node_w3(i) for i in range(len(chain.config["validators"]))]

    def broadcast():
        if not queued_first:
            send_raw_transactions(w3, drains)
        for node in nodes:
            for raw in spam:
                node.eth.send_raw_transaction(raw)
        if queued_first:
            send_raw_transactions(w3, drains)
        w3.eth.send_raw_transaction(honest_tx)

    start = assert_spam_left_out(
        cli, broadcast, lambda: w3.eth.get_balance(sink) >= EVM_SPAMMERS * drain
    )
    landed = w3.eth.wait_for_transaction_receipt(Web3.keccak(honest_tx)).blockNumber
    assert landed == start + 1, f"honest tx waited {landed - start} blocks"


def test_queued_evm_spam_txs_are_left_out_of_the_block(mantra_mempool):
    """
    Spam txs queued behind a nonce gap skip the EVM mempool's count of what
    an account's pending txs spend, so only the proposal selector stops them.
    """
    spam_evm(mantra_mempool, queued_first=True)


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,  # not a refused send
    reason="needs the app mempool, off by default",
)
def test_evm_spam_txs_are_left_out_without_app_mempool(mantra_mempool_off):
    "The node default: CometBFT fills the block by declared gas, the app can't."
    spam_evm(mantra_mempool_off)
