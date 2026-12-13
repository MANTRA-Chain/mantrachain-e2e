import base64
import hashlib
import json
import math
from contextlib import suppress
from decimal import Decimal

import pytest
import requests
from eth_account import Account
from pystarport.utils import wait_for_block, wait_for_fn, wait_for_new_blocks
from web3 import Web3
from web3.exceptions import Web3RPCError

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
    retry_on_seq_mismatch,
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
    orig_nonce = w3.eth.get_transaction_count(sender)
    height = w3.eth.get_block_number()
    local_nonce = orig_nonce
    tx_bytes = max_bytes // 2 + 1  # can only include one tx at a time

    def send_with_nonce(nonce):
        tx = {
            "to": ADDRS["signer1"],
            "value": 1,
            "gas": 4121000,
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

    new_height = wait_for_new_blocks(cli, 1, sleep=0.1)
    assert orig_nonce + (new_height - height) == w3.eth.get_transaction_count(sender)
    assert orig_nonce + 3 == local_nonce

    for i in range(3):
        # send a new tx with the next nonce
        txhash = send_with_nonce(local_nonce)
        print(f"txhash: {txhash.hex()}")
        local_nonce += 1

        new_height = wait_for_new_blocks(cli, 1, sleep=0.1)
        assert orig_nonce + (new_height - height) == w3.eth.get_transaction_count(
            sender
        )
        assert orig_nonce + 4 + i == local_nonce


def account_number_and_sequence(cli, addr):
    "the account fields a tx signature commits to"
    account = cli.account(addr)["account"]
    while "base_account" in account:
        account = account["base_account"]
    if "value" in account:  # legacy amino JSON
        account = account["value"]
    # amino JSON omits the zero sequence
    return int(account["account_number"]), int(account.get("sequence", 0))


def fee_gas_price(cli):
    "the lowest gas price that CheckTx and DeliverTx accept in the next block"
    params = cli.get_params("feemarket")
    return max(
        math.ceil(Decimal(cli.query_base_fee())),
        math.ceil(Decimal(params.get("min_gas_price", 0))),
    )


def signed_transfer(cli, path, sender, to, amount, price, account_number, sequence):
    "a bank send signed for a nonce the node has not seen committed yet"
    unsigned = cli.transfer(
        sender,
        to,
        f"{amount}{DEFAULT_DENOM}",
        generate_only=True,
        gas=DEFAULT_GAS,
        gas_prices=f"{price}{DEFAULT_DENOM}",
    )
    path.write_text(json.dumps(unsigned))
    # --offline keeps the sequence from the flags instead of the committed one
    signed = json.loads(
        cli.raw(
            "tx",
            "sign",
            str(path),
            "--offline",
            from_=sender,
            home=cli.data_dir,
            node=cli.node_rpc,
            chain_id=cli.chain_id,
            keyring_backend="test",
            output="json",
            account_number=account_number,
            sequence=sequence,
        )
    )
    signed_path = path.with_suffix(".signed.json")
    signed_path.write_text(json.dumps(signed))
    return base64.b64decode(cli.encode_signed_tx(signed_path))


def block_txs(cli, height):
    "tx hashes and their results, in execution order"
    block = requests.get(
        f"{cli.node_rpc_http}/block", params={"height": height}
    ).json()["result"]["block"]
    results = requests.get(
        f"{cli.node_rpc_http}/block_results", params={"height": height}
    ).json()["result"]
    hashes = [
        hashlib.sha256(base64.b64decode(raw)).hexdigest().upper()
        for raw in block["data"]["txs"] or []
    ]
    return hashes, results["txs_results"] or []


def test_spam_txs_are_left_out_of_the_block(mantra_mempool, tmp_path):
    """
    CheckTx ignores the coins a tx's messages spend (cosmos-sdk#4695).

    CheckTx only deducts the fee from its own state, never what message
    processing would spend. So once one tx drains an account inside a block,
    CheckTx keeps accepting further txs from it whose fees the account can no
    longer pay.

    PrepareProposal executes the txs it selects, so it knows what they spend:
    the spam txs can no longer pay their fee once the drain tx has run and are
    left out of the proposal, instead of taking block space and failing
    DeliverTx for lack of funds.
    """
    cli = mantra_mempool.cosmos_cli()
    # a Cosmos tx pays gas * price in full, there is no refund
    price = fee_gas_price(cli)
    fee = DEFAULT_GAS * price

    # fund a throwaway account from signer1, which no other test of this module
    # spends; the node has to pay the fee of each spam tx from its own state
    cli.create_account("spammer")
    sender = cli.address("spammer")
    receiver = cli.address("signer2")
    fund = (SPAM_TXS + 2) * fee
    rsp = retry_on_seq_mismatch(
        cli.transfer, cli.address("signer1"), sender, f"{fund}{DEFAULT_DENOM}"
    )
    assert rsp["code"] == 0, rsp["raw_log"]

    # let a block commit, so CheckTx checks against the state read here
    wait_for_new_blocks(cli, 1, sleep=0.1)
    balance = cli.balance(sender)
    assert balance == fund
    account_number, sequence = account_number_and_sequence(cli, sender)
    # drain everything but one unit, which cannot pay a fee
    amount = balance - fee - 1
    assert amount > 0

    # sign up front, so all the txs reach the mempool within one block time
    raw_txs = [
        signed_transfer(
            cli,
            tmp_path / f"tx{i}.json",
            sender,
            receiver,
            amount if i == 0 else 1,
            price,
            account_number,
            sequence + i,
        )
        for i in range(SPAM_TXS + 1)
    ]

    start = wait_for_new_blocks(cli, 1, sleep=0.1)
    responses = [broadcast_tx_sync(cli, raw_tx) for raw_tx in raw_txs]
    print(f"fee of one tx: {fee}, balance before: {balance}")
    for i, rsp in enumerate(responses):
        print(f"tx{i} CheckTx code: {rsp['code']}")
        # CheckTx admits the spam txs although only the first one can pay
        assert rsp["code"] == 0, f"tx{i} rejected by CheckTx: {rsp}"

    hashes = [rsp["hash"] for rsp in responses]
    # scan every block after the broadcast, so none of them can hide a tx
    committed = {}
    for height in range(start + 1, start + 4):
        wait_for_block(cli, height)
        block_hashes, results = block_txs(cli, height)
        for h, result in zip(block_hashes, results):
            if h in hashes:
                committed[h] = result
                print(
                    f"block {height} tx {h[:8]}: "
                    f"code {result['code']} {result['log']}"
                )

    # only the drain tx commits, and it commits on its own
    assert hashes[0] in committed, "the drain tx was not committed"
    assert committed[hashes[0]]["code"] == 0, committed[hashes[0]]
    assert [h for h in hashes if h in committed] == [hashes[0]], committed

    # the drain tx left one unit behind, so no spam tx fee was ever collected
    assert cli.balance(sender) == 1


def spam_evm(chain, queued_first=False):
    """
    test_spam_txs_are_left_out_of_the_block with EVM txs, from a few accounts
    whose spam txs declare the rest of the block. queued_first sends those
    before the drain, behind a nonce gap, and to every node, as such txs are
    not gossiped.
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
        tx = {
            "chainId": w3.eth.chain_id,
            "nonce": nonce,
            "to": to,
            "value": value,
            "gas": gas,
            "gasPrice": price,
        }
        return acct.sign_transaction(tx).raw_transaction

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

    sets = [
        (
            sign(acct, 0, sink, drain, TRANSFER_GAS),
            [sign(acct, i, acct.address, 0, g) for i, g in enumerate(spam_gas, 1)],
        )
        for acct in spammers
    ]
    nodes = [w3]
    if queued_first:
        nodes = [chain.node_w3(i) for i in range(len(chain.config["validators"]))]

    start = wait_for_new_blocks(cli, 1, sleep=0.1)
    for drain_tx, spam in sets:
        if not queued_first:
            w3.eth.send_raw_transaction(drain_tx)
        for node in nodes:
            for raw in spam:
                with suppress(Web3RPCError):  # a refusal is fine, landing is not
                    node.eth.send_raw_transaction(raw)
    if queued_first:
        for drain_tx, _ in sets:
            w3.eth.send_raw_transaction(drain_tx)

    wait_for_fn("drains", lambda: w3.eth.get_balance(sink) >= EVM_SPAMMERS * drain)
    wait_for_new_blocks(cli, 2)
    failed = [
        (height, result["log"].strip().splitlines()[-1])
        for height in range(start + 1, w3.eth.block_number + 1)
        for result in block_txs(cli, height)[1]
        if result["code"]
    ]
    assert not failed, f"{len(failed)} txs failed in a block, unpaid: {failed[:3]}"


def test_evm_spam_txs_are_left_out_of_the_block(mantra_mempool):
    "The EVM mempool counts what an account's pending txs spend."
    spam_evm(mantra_mempool)


def test_queued_evm_spam_txs_are_left_out_of_the_block(mantra_mempool):
    "Spam txs queued behind a nonce gap skip that count."
    spam_evm(mantra_mempool, queued_first=True)


@pytest.mark.xfail(strict=True, reason="needs the app mempool, off by default")
def test_evm_spam_txs_are_left_out_without_app_mempool(mantra_mempool_off):
    "The node default: the proposer takes what CometBFT's mempool holds."
    spam_evm(mantra_mempool_off)
