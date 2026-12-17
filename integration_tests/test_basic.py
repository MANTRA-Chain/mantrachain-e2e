import asyncio
import base64
import json
import time

import pytest
import requests
import web3
from eth_account import Account
from eth_contract.utils import sign_transaction
from hexbytes import HexBytes
from web3.utils.address import get_create_address

from .utils import (
    ACCOUNTS,
    ADDRS,
    DEFAULT_DENOM,
    EVM_CHAIN_ID,
    KEYS,
    WEI_PER_DENOM,
    AsyncGreeter,
    AsyncTestRevert,
    Contract,
    assert_erc20_transfer_log,
    assert_fee_burned,
    assert_transfer,
    bech32_to_eth,
    broadcast_tx_sync,
    build_and_deploy_contract_async,
    build_batch_tx,
    build_contract,
    create_periodic_vesting_acct,
    do_multisig,
    module_address,
    proto_field,
    proto_iter,
    send_transaction,
    send_transaction_async,
    transfer_via_cosmos,
    w3_wait_for_new_blocks_async,
    wait_for_new_blocks,
    wait_for_promoted_tx,
)


@pytest.mark.connect
def test_connect_simple(connect_mantra, tmp_path):
    test_simple(None, connect_mantra, tmp_path)


def test_simple(mantra, connect_mantra, tmp_path):
    """
    check number of validators
    """
    cli = connect_mantra.cosmos_cli(tmp_path)
    assert len(cli.validators()) > 0
    if mantra is not None:
        # check vesting account
        cli = mantra.cosmos_cli()
        if cli.has_module("evm"):
            denom = cli.get_params("evm")["evm_denom"]
            addr = cli.address("reserve")
            account = cli.account(addr)["account"]
            assert account["type"] == "/cosmos.vesting.v1beta1.DelayedVestingAccount"
            assert account["value"]["base_vesting_account"]["original_vesting"] == [
                {"denom": denom, "amount": "100000000000000000000"}
            ]


@pytest.mark.connect
def test_connect_vesting(connect_mantra, tmp_path):
    test_vesting(None, connect_mantra, tmp_path)


def test_vesting(mantra, connect_mantra, tmp_path):
    cli = connect_mantra.cosmos_cli(tmp_path)
    start_time = int(time.time())
    end_time = start_time + 3000
    name = f"vesting{start_time}"
    addr = cli.create_account(name)["address"]
    coin = f"1{DEFAULT_DENOM}"
    community = cli.address("community")
    rsp = cli.create_periodic_vesting_acct(addr, coin, end_time, from_=community)
    assert rsp["code"] == 0, rsp["raw_log"]
    create_periodic_vesting_acct(cli, tmp_path, coin, from_=community)


@pytest.mark.connect
def test_connect_transfer(connect_mantra, tmp_path):
    test_transfer(None, connect_mantra, tmp_path)


def test_transfer(mantra, connect_mantra, tmp_path):
    """
    check simple transfer tx success
    """
    cli = connect_mantra.cosmos_cli(tmp_path)
    addr_a = cli.address("community")
    addr_b = cli.address("reserve")
    assert_transfer(cli, addr_a, addr_b)


@pytest.mark.connect
async def test_connect_send_transaction(connect_mantra):
    await test_send_transaction(None, connect_mantra)


async def test_send_transaction(mantra, connect_mantra):
    tx = {"to": ADDRS["signer1"], "value": 1000}
    receipt = await send_transaction_async(
        connect_mantra.async_w3, ACCOUNTS["community"], **tx
    )
    if mantra is not None:
        assert receipt.gasUsed == 21000


@pytest.mark.connect
async def test_connect_send_transaction_mempool_mix(connect_mantra, tmp_path):
    await test_send_transaction_mempool_mix(None, connect_mantra, tmp_path)


async def test_send_transaction_mempool_mix(mantra, connect_mantra, tmp_path):
    cli = connect_mantra.cosmos_cli(tmp_path)
    sender = cli.address("signer2")
    receiver = cli.address("signer1")
    tx = cli.transfer(
        sender,
        receiver,
        f"1{DEFAULT_DENOM}",
        generate_only=True,
        chain_id=cli.chain_id,
    )
    tx_json = cli.sign_tx_json(
        tx,
        sender,
        home=cli.data_dir,
        node=cli.node_rpc,
        chain_id=cli.chain_id,
    )
    tx_file = tmp_path / "cosmos_async_broadcast_tx.json"
    tx_file.write_text(json.dumps(tx_json))
    rsp = json.loads(
        cli.raw(
            "tx",
            "broadcast",
            str(tx_file),
            node=cli.node_rpc,
            broadcast_mode="async",
            output="json",
        )
    )
    assert "txhash" in rsp, rsp
    tx = {"to": ADDRS["signer1"], "value": 1000}
    receipt = await send_transaction_async(
        connect_mantra.async_w3, ACCOUNTS["community"], **tx
    )
    assert receipt.status == 1
    # an async broadcast returns before CheckTx, so check the cosmos tx committed
    rsp = cli.event_query_tx_for(rsp["txhash"])
    assert rsp["code"] == 0, rsp["raw_log"]


@pytest.mark.connect
def test_connect_events(connect_mantra):
    test_events(None, connect_mantra)


def test_events(mantra, connect_mantra):
    w3 = connect_mantra.w3
    sender = ADDRS["community"]
    receiver = ADDRS["signer1"]
    contract = Contract("TestERC20A")
    contract.deploy(w3, exp_gas_used=778887 if mantra is not None else None)
    erc20 = contract.contract
    amt = 10
    tx = erc20.functions.transfer(receiver, amt).build_transaction({"from": sender})
    txreceipt = send_transaction(w3, tx)
    expect_log = assert_erc20_transfer_log(
        w3, txreceipt, erc20.address, sender, receiver, amt
    )

    block_logs = w3.eth.get_block_receipts(txreceipt.blockNumber)[0].logs[0]
    call = w3.provider.make_request
    tx_logs = call("eth_getTransactionLogs", [txreceipt.transactionHash])["result"][0]
    for k in expect_log:
        assert expect_log[k] == block_logs[k]
        if k == "address":
            assert expect_log[k] == w3.to_checksum_address(tx_logs[k])
        elif k == "data":
            assert expect_log[k].hex() == block_logs[k].hex() == tx_logs[k][2:]
        elif k == "topics":
            assert expect_log[k] == [HexBytes(t) for t in tx_logs[k]]
        elif k in ("transactionIndex", "logIndex"):
            assert expect_log[k] == int(tx_logs[k], 16)
        else:
            assert expect_log[k] == tx_logs[k]


@pytest.mark.connect
async def test_connect_minimal_gas_price(connect_mantra):
    await test_minimal_gas_price(None, connect_mantra)


@pytest.mark.asyncio
async def test_minimal_gas_price(mantra, connect_mantra):
    w3 = connect_mantra.async_w3
    tx = {
        "to": "0x0000000000000000000000000000000000000000",
        "value": 10000,
        "gasPrice": 1,
    }
    with pytest.raises(web3.exceptions.Web3RPCError, match="insufficient fee"):
        await send_transaction_async(w3, ACCOUNTS["community"], **tx)
    tx["gasPrice"] = await w3.eth.gas_price
    receipt = await send_transaction_async(w3, ACCOUNTS["signer1"], **tx)
    assert receipt.status == 1


@pytest.mark.connect
async def test_connect_transaction(connect_mantra):
    await test_transaction(None, connect_mantra)


async def test_transaction(mantra, connect_mantra):
    w3 = connect_mantra.async_w3
    gas_price = await w3.eth.gas_price
    gas = 21000
    acct = ACCOUNTS["community"]
    sender = acct.address
    receiver = ADDRS["signer1"]

    data = {"to": ADDRS["community"], "value": 10000, "gasPrice": gas_price, "gas": gas}
    res = await send_transaction_async(w3, acct, **data)

    # nonce-ordering semantics need a local node with exclusive nonce control;
    # a shared live RPC races the nonce, so skip it in connect mode (mantra=None)
    if mantra is not None:
        assert res["transactionIndex"] == 0
        res = await w3.eth.get_transaction(res["transactionHash"])
        assert res["transactionIndex"] == 0

        # "nonce too low" when a fee bump made the first send differ from this resend
        with pytest.raises(
            web3.exceptions.Web3RPCError, match="tx already in mempool|nonce too low"
        ):
            data["nonce"] = await w3.eth.get_transaction_count(sender) - 1
            await send_transaction_async(w3, acct, **data)

        # nonce gap keeps this tx pending until the gap is filled below
        data["nonce"] = await w3.eth.get_transaction_count(sender) + 1
        signed = await sign_transaction(w3, acct, **data)
        txhash = await w3.eth.send_raw_transaction(signed.raw_transaction)

        # still pending, so resend is "already known" rather than "nonce too low"
        with pytest.raises(web3.exceptions.Web3RPCError, match="already known"):
            await w3.eth.send_raw_transaction(signed.raw_transaction)

        data["nonce"] = await w3.eth.get_transaction_count(sender)
        receipt = await send_transaction_async(w3, acct, **data)
        assert receipt["status"] == 1

        receipt = await wait_for_promoted_tx(w3, acct, txhash, data)
        assert receipt["status"] == 1

    with pytest.raises(web3.exceptions.Web3RPCError, match="intrinsic gas too low"):
        await send_transaction_async(
            w3,
            acct,
            to=receiver,
            value=10000,
            gasPrice=gas_price,
            gas=1,
        )

    with pytest.raises(web3.exceptions.Web3RPCError, match="insufficient fee"):
        await send_transaction_async(
            w3,
            acct,
            to=receiver,
            value=10000,
            gas=gas,
            gasPrice=1,
        )

    contracts = {
        "test_revert_1": AsyncTestRevert(KEYS["validator"]),
        "test_revert_2": AsyncTestRevert(KEYS["community"]),
        "greeter_1": AsyncGreeter(KEYS["signer1"]),
        "greeter_2": AsyncGreeter(KEYS["signer2"]),
    }
    await w3_wait_for_new_blocks_async(w3, 1)

    deployment_tasks = [contract.deploy(w3) for contract in contracts.values()]
    await asyncio.gather(*deployment_tasks)
    await w3_wait_for_new_blocks_async(w3, 1)

    call_tasks = []
    call_tasks.append(contracts["test_revert_1"].transfer(5 * (10**18) - 1))
    call_tasks.append(contracts["test_revert_2"].transfer(5 * (10**18)))
    call_tasks.append(contracts["greeter_1"].set_greeting("hello"))
    call_tasks.append(contracts["greeter_2"].set_greeting("world"))
    results = await asyncio.gather(*call_tasks, return_exceptions=True)

    # revert transaction for 1st, normal transaction for others
    statuses = [0, 1, 1, 1]
    valid_receipts = []

    for i, result in enumerate(results):
        if isinstance(result, Exception):
            if i != 0:
                raise result
        else:
            assert result["status"] == statuses[i]
            if result["status"] == 1:
                valid_receipts.append(result)

    await assert_receipt_transaction_and_block(w3, valid_receipts)


async def assert_receipt_transaction_and_block(w3, receipts):
    assert len(receipts) >= 1, "should have at least 1 valid receipt"
    # concurrent txs from different senders can straddle adjacent blocks on a live
    # chain, so check each receipt against the block it actually landed in
    by_block = {}
    for receipt in receipts:
        by_block.setdefault(receipt["blockNumber"], []).append(receipt)

    for block_number, block_receipts in by_block.items():
        tx_indexes = [receipt["transactionIndex"] for receipt in block_receipts]
        assert len(tx_indexes) == len(set(tx_indexes)), "duplicate index found"
        block = await w3.eth.get_block(block_number)

        for receipt in block_receipts:
            tx_index = receipt["transactionIndex"]
            tx = await w3.eth.get_transaction_by_block(block_number, tx_index)
            assert tx["blockNumber"] == block_number
            assert tx["transactionIndex"] == receipt["transactionIndex"]
            assert tx["hash"] == receipt["transactionHash"]
            assert tx["hash"] in block["transactions"]
            assert tx["blockNumber"] == block["number"]


@pytest.mark.connect
def test_connect_exception(connect_mantra):
    test_exception(None, connect_mantra)


def test_exception(mantra, connect_mantra):
    w3 = connect_mantra.w3
    key = KEYS["community"]
    revert = Contract("TestRevert")
    revert.deploy(w3)
    contract = revert.contract
    with pytest.raises(web3.exceptions.ContractLogicError):
        send_transaction(
            w3,
            contract.functions.transfer(5 * (10**18) - 1).build_transaction(),
            key=key,
        )
    assert 0 == contract.caller.query()

    receipt = send_transaction(
        w3, contract.functions.transfer(5 * (10**18)).build_transaction(), key=key
    )
    assert receipt.status == 1, "should be successfully"
    assert 5 * (10**18) == contract.caller.query()


@pytest.mark.connect
async def test_connect_message_call(connect_mantra):
    test_message_call(None, connect_mantra)


def test_message_call(mantra, connect_mantra):
    "stress test the evm by doing message calls as much as possible"
    w3 = connect_mantra.w3
    key = KEYS["community"]
    msg = Contract("TestMessageCall", private_key=key)
    msg.deploy(w3)
    iterations = 9000  # stays under the EIP-7825 per-tx gas cap of 2**24
    addr = ADDRS["community"]
    tx = msg.contract.functions.test(iterations).build_transaction(
        {
            "from": addr,
            "nonce": w3.eth.get_transaction_count(addr),
        }
    )

    begin = time.time()
    tx["gas"] = w3.eth.estimate_gas(tx)
    elapsed = time.time() - begin
    print("elapsed:", elapsed)
    assert elapsed < 10  # should finish in reasonable time

    receipt = send_transaction(w3, tx, key=key)
    assert 15376274 == receipt.cumulativeGasUsed
    assert receipt.status == 1, "shouldn't fail"
    assert len(receipt.logs) == iterations


@pytest.mark.connect
def test_connect_log0(connect_mantra):
    test_log0(None, connect_mantra)


def test_log0(mantra, connect_mantra):
    """
    test compliance of empty topics behavior
    """
    w3 = connect_mantra.w3
    key = KEYS["community"]
    empty = Contract("TestERC20A", private_key=key)
    empty.deploy(w3)
    contract = empty.contract
    tx = contract.functions.test_log0().build_transaction({"from": ADDRS["community"]})
    receipt = send_transaction(w3, tx, key=key)
    assert len(receipt.logs) == 1
    log = receipt.logs[0]
    assert log.topics == []
    data = "0x68656c6c6f20776f726c64000000000000000000000000000000000000000000"
    assert log.data == HexBytes(data)


@pytest.mark.connect
async def test_connect_contract(connect_mantra, tmp_path):
    await test_contract(None, connect_mantra, tmp_path)


async def test_contract(mantra, connect_mantra, tmp_path):
    "test Greeter contract"
    w3 = connect_mantra.async_w3
    greeter = AsyncGreeter()
    await greeter.deploy(w3)
    assert "Hello" == await greeter.greet()
    # change
    receipt = await greeter.set_greeting("world")
    assert "world" == await greeter.greet()
    assert receipt.status == 1


@pytest.mark.connect
def test_connect_batch_tx(connect_mantra, tmp_path):
    test_batch_tx(None, connect_mantra, tmp_path)


def test_batch_tx(mantra, connect_mantra, tmp_path):
    "send multiple eth txs in single cosmos tx should be disabled"
    w3 = connect_mantra.w3
    cli = connect_mantra.cosmos_cli(tmp_path)
    sender = ADDRS["community"]
    recipient = ADDRS["signer1"]
    nonce = w3.eth.get_transaction_count(sender)
    res = build_contract("TestERC20A")
    contract = w3.eth.contract(abi=res["abi"], bytecode=res["bytecode"])
    deploy_tx = contract.constructor().build_transaction(
        {"from": sender, "nonce": nonce}
    )
    contract = w3.eth.contract(
        address=get_create_address(sender, nonce), abi=res["abi"]
    )
    transfer_tx1 = contract.functions.transfer(recipient, 1000).build_transaction(
        {"from": sender, "nonce": nonce + 1, "gas": 200000}
    )
    transfer_tx2 = contract.functions.transfer(recipient, 1000).build_transaction(
        {"from": sender, "nonce": nonce + 2, "gas": 200000}
    )

    cosmos_tx, _ = build_batch_tx(
        w3, cli, [deploy_tx, transfer_tx1, transfer_tx2], key=KEYS["community"]
    )
    # batching is refused by the EVM mempool, or by the ante on a node without it
    rsp = cli.broadcast_tx_json(cosmos_tx)
    assert rsp["code"] != 0, rsp
    assert (
        "transaction contains multiple messages with an EVM msg" in rsp["raw_log"]
        or "expected 1 message, got 3" in rsp["raw_log"]
    ), rsp


def test_dispatched_ethereum_tx_refused(mantra):
    """An eth tx wrapped in an authz MsgExec is refused at the ante.

    This is the authz path of GHSA-rr88-2jvc-fqwm. The authz limiter blocked it
    before the fix too, so the fix's x/vm msg-server check is not reached here.
    """
    cli = mantra.cosmos_cli()
    grantee = cli.address("signer2")
    eth_tx, _ = build_batch_tx(mantra.w3, cli, [{"to": ADDRS["signer1"], "value": 1}])
    tx = cli.transfer(
        cli.address("community"), grantee, f"1{DEFAULT_DENOM}", generate_only=True
    )
    tx["body"]["messages"] = [
        {
            "@type": "/cosmos.authz.v1beta1.MsgExec",
            "grantee": grantee,
            "msgs": eth_tx["body"]["messages"],
        }
    ]
    rsp = cli.broadcast_tx_json(cli.sign_tx_json(tx, "signer2"))
    msg = "found disabled msg type: /cosmos.evm.vm.v1.MsgEthereumTx"
    assert msg in rsp["raw_log"], rsp


async def test_evm_cannot_squat_module_address(mantra):
    """No EVM tx creates an account at a module address (GHSA-m8j9-7x4m-73vw).

    x/auth creates a module account the first time its module asks for it, so
    feemarket, which holds no funds, has none yet. Unpatched, a selfdestruct
    naming that address as beneficiary stored a BaseAccount there, and the
    module's first GetModuleAccount would then panic. Fixed in evm v0.6.6-rc14.
    """
    cli = mantra.cosmos_cli()
    addr = module_address("feemarket")

    def account():
        try:
            return cli.account(addr)["account"]
        except AssertionError as e:
            if "not found" not in str(e):
                raise
            return None

    assert account() is None, "the feemarket module account already exists"
    contract = await build_and_deploy_contract_async(mantra.async_w3, "SelfdestructTo")
    # it sends a 0 balance, which the blocked address check lets through
    data = contract.encode_abi("destroy", [bech32_to_eth(addr)])
    tx = {"to": contract.address, "data": data, "gas": 100_000}
    # patched, the tx fails as x/vm commits its state, so it gets no receipt
    send_transaction(mantra.w3, tx, check=False)
    wait_for_new_blocks(cli, 3)
    created = account()
    assert created is None, f"an EVM tx created {created} at the feemarket address"


def test_evm_rejects_padded_tx_envelope(mantra, tmp_path):
    """
    The Ethereum signature does not cover the Cosmos tx that carries it, so
    anyone could pad that tx with unsigned bytes and fill blocks for 21000 gas.
    The app-side mempool keeps only the signed Ethereum tx and re-encodes it for
    the block, so the padding never lands (GHSA-vpqf-rvwx-h9gr).
    """
    cli = mantra.cosmos_cli()
    w3 = mantra.w3
    sender = ACCOUNTS["signer1"]
    signed = sender.sign_transaction(
        {
            "to": ADDRS["signer2"],
            "value": 1,
            "gas": 21_000,
            "gasPrice": w3.eth.gas_price,
            "nonce": w3.eth.get_transaction_count(sender.address),
            "chainId": w3.eth.chain_id,
        }
    )
    raw_tx = f"0x{signed.raw_transaction.hex()}"
    envelope = tmp_path / "evm_tx.json"
    envelope.write_text(json.dumps(cli.build_evm_tx(raw_tx, chain_id=EVM_CHAIN_ID)))
    canonical = base64.b64decode(cli.encode_signed_tx(envelope))
    body, auth_info = dict(proto_iter(canonical)).values()
    # 100 KB under TxBody field 1024, which the tx decoder skips as non-critical
    padding = proto_field(1024, bytes(100_000))
    padded = proto_field(1, body + padding) + proto_field(2, auth_info)

    rsp = broadcast_tx_sync(cli, padded)
    assert rsp["code"] == 0, rsp
    receipt = w3.eth.wait_for_transaction_receipt(signed.hash)
    assert receipt.status == 1
    block = requests.get(f"{cli.node_rpc_http}/block?height={receipt.blockNumber}")
    txs = [
        base64.b64decode(tx) for tx in block.json()["result"]["block"]["data"]["txs"]
    ]
    assert canonical in txs, [len(tx) for tx in txs]


def test_checktx_rejects_tx_expiring_at_current_height(mantra, tmp_path):
    """
    CheckTx runs on the last committed height, and a tx runs no earlier than the
    next one, so a tx that times out at the current height can never execute.
    Unpatched, CheckTx still admitted it. Fixed by the cosmos-sdk patch for
    GHSA-m5cv-cwvp-25hg.
    """
    cli = mantra.cosmos_cli()

    def height():
        "The height the app last committed, which CheckTx runs on."
        info = requests.get(f"{cli.node_rpc_http}/abci_info").json()
        return int(info["result"]["response"]["last_block_height"])

    timeout = height() + 3
    tx = cli.transfer(
        cli.address("signer1"),
        cli.address("signer2"),
        f"1{DEFAULT_DENOM}",
        generate_only=True,
    )
    tx["body"]["timeout_height"] = str(timeout)
    # copies that differ only in memo, as the mempool remembers a tx it has seen
    copies = []
    for i in range(4):
        tx["body"]["memo"] = str(i)
        signed = tmp_path / f"timeout_tx_{i}.json"
        signed.write_text(json.dumps(cli.sign_tx_json(tx, "signer1")))
        copies.append(base64.b64decode(cli.encode_signed_tx(signed)))

    # send it once the timeout height commits, well before the next block. The
    # app-side mempool checks a cosmos tx against its recheck context, which only
    # reaches the new height when the post-commit recheck starts, so send the
    # copies in turn until one is checked at that height.
    while height() < timeout:
        time.sleep(0.05)
    expected = f"block height: {timeout}, timeout height: {timeout}"
    for tx_bytes in copies:
        rsp = broadcast_tx_sync(cli, tx_bytes)
        if expected in rsp["log"] or height() > timeout:
            break
        time.sleep(0.2)
    assert expected in rsp["log"], rsp


@pytest.mark.connect
def test_connect_refund_unused_gas_when_contract_tx_reverted(connect_mantra):
    test_refund_unused_gas_when_contract_tx_reverted(None, connect_mantra)


def test_refund_unused_gas_when_contract_tx_reverted(mantra, connect_mantra):
    """
    Call a smart contract method that reverts with very high gas limit

    Call tx receipt should be status 0 (fail)
    Fee is gasUsed * effectiveGasPrice
    """
    w3 = connect_mantra.w3
    key = KEYS["community"]
    sender = ADDRS["community"]
    revert = Contract("TestRevert")
    revert.deploy(w3)
    contract = revert.contract
    more_than_enough_gas = 1000000

    balance_bef = w3.eth.get_balance(sender)
    receipt = send_transaction(
        w3,
        contract.functions.transfer(5 * (10**18) - 1).build_transaction(
            {"gas": more_than_enough_gas}
        ),
        key=key,
    )
    balance_aft = w3.eth.get_balance(sender)

    assert receipt["status"] == 0, "should be a failed tx"
    assert receipt["gasUsed"] != more_than_enough_gas
    assert (
        balance_bef - balance_aft == receipt["gasUsed"] * receipt["effectiveGasPrice"]
    )


@pytest.mark.skip(reason="skipping batch tx test")
def test_failed_transfer_tx(mantra):
    """
    It's possible to include a failed transfer transaction in batch tx
    """
    w3 = mantra.w3
    cli = mantra.cosmos_cli()
    sender = ADDRS["community"]
    recipient = ADDRS["signer1"]
    nonce = w3.eth.get_transaction_count(sender)
    half_balance = w3.eth.get_balance(sender) // 3 + 1

    # build batch tx, the third tx will fail, but will be included in block
    # because of the batch tx.
    transfer1 = {"from": sender, "nonce": nonce, "to": recipient, "value": half_balance}
    transfer2 = {
        "from": sender,
        "nonce": nonce + 1,
        "to": recipient,
        "value": half_balance,
    }
    transfer3 = {
        "from": sender,
        "nonce": nonce + 2,
        "to": recipient,
        "value": half_balance,
    }
    cosmos_tx, tx_hashes = build_batch_tx(
        w3, cli, [transfer1, transfer2, transfer3], KEYS["community"]
    )
    rsp = cli.broadcast_tx_json(cosmos_tx)
    assert rsp["code"] == 0, rsp["raw_log"]

    receipts = [w3.eth.wait_for_transaction_receipt(h) for h in tx_hashes]
    assert receipts[0].status == receipts[1].status == 1
    assert receipts[2].status == 0

    # check traceTransaction
    rsps = [
        w3.provider.make_request("debug_traceTransaction", [h.hex()]) for h in tx_hashes
    ]
    for rsp, receipt in zip(rsps, receipts):
        if receipt.status == 1:
            result = rsp["result"]
            assert not result["failed"]
            assert receipt.gasUsed == result["gas"]
        else:
            assert rsp["result"] == {
                "failed": True,
                "gas": 0,
                # "gas": 21000, TODO: mmsqe
                "returnValue": "0x",
                "structLogs": [],
            }


def test_multisig(mantra, tmp_path):
    cli = mantra.cosmos_cli()
    do_multisig(cli, tmp_path, "signer1", "signer2", "multitest1")


def test_multisig_cosmos(mantra, tmp_path):
    cli = mantra.cosmos_cli()
    recover1 = "recover1"
    recover2 = "recover2"
    amt = 6_000_000_000_000_000_000 // WEI_PER_DENOM
    addr_recover1 = cli.create_account(
        recover1,
        coin_type=118,
        key_type="secp256k1",
    )["address"]
    addr_recover2 = cli.create_account(
        recover2,
        coin_type=118,
        key_type="secp256k1",
    )["address"]
    sender = cli.address("community")
    transfer_via_cosmos(cli, sender, addr_recover1, amt)
    transfer_via_cosmos(cli, sender, addr_recover2, amt)
    do_multisig(cli, tmp_path, recover1, recover2, "multitest2")


@pytest.mark.connect
def test_connect_key_source(connect_mantra, tmp_path):
    test_key_src(None, connect_mantra, tmp_path)


def test_key_src(mantra, connect_mantra, tmp_path):
    cli = connect_mantra.cosmos_cli(tmp_path)
    acct, mnemonic = Account.create_with_mnemonic(num_words=24)
    src = tmp_path / "mnemonic.txt"
    src.write_text(mnemonic)
    addr = cli.create_account("user", source=src)["address"]
    assert bech32_to_eth(addr) == acct.address


@pytest.mark.connect
def test_connect_comet_validator_set(connect_mantra, tmp_path):
    test_comet_validator_set(None, connect_mantra, tmp_path)


def test_comet_validator_set(mantra, connect_mantra, tmp_path):
    cli = connect_mantra.cosmos_cli(tmp_path)
    res = cli.comet_validator_set(cli.block_height())
    bonded = [v for v in cli.validators() if v["status"] == "BOND_STATUS_BONDED"]
    assert len(res["validators"]) == len(bonded)


@pytest.mark.skip(reason="https://github.com/cosmos/evm/pull/917")
def test_coinbase(mantra):
    w3 = mantra.w3
    contract = Contract("Coinbase")
    contract.deploy(w3)
    height = w3.eth.block_number
    coinbase = contract.contract.functions.getCurrentProposer().call(
        block_identifier=height
    )
    cli = mantra.cosmos_cli()
    val_addr = cli.debug_addr(coinbase, bech="val")
    pubkey = cli.validator(val_addr).get("consensus_pubkey")
    pubkey = cli.debug_pubkey(
        json.dumps({"@type": pubkey["type"], "key": pubkey["value"]})
    )
    res = (
        requests.get(f"{cli.node_rpc_http}/block?height={height}").json().get("result")
    )
    proposer = res.get("block").get("header").get("proposer_address")
    assert proposer.lower() == pubkey.lower()


async def test_patch_txindex(mantra):
    w3 = mantra.async_w3
    latest_block = await w3.eth.get_block("latest")
    blocked_module_eth = bech32_to_eth(module_address("distribution"))

    gas_limit = 21000
    gas_price = int(await w3.eth.gas_price)
    base_fee = int(latest_block.get("baseFeePerGas") or 0)
    max_priority_fee = int(await w3.eth.max_priority_fee)
    fee_cap = max(gas_price, base_fee + max_priority_fee) * 20 + 1

    sender = ACCOUNTS["community"]
    nonce = await w3.eth.get_transaction_count(sender.address)

    # tx0 fails on commit (blocked distribution); tx1 succeeds.
    failed_tx_hash = await w3.eth.send_raw_transaction(
        (
            await sign_transaction(
                w3,
                sender,
                to=blocked_module_eth,
                value=1,
                gas=gas_limit,
                maxFeePerGas=fee_cap,
                maxPriorityFeePerGas=max_priority_fee,
                nonce=nonce,
            )
        ).raw_transaction
    )

    follow_tx_hash = await w3.eth.send_raw_transaction(
        (
            await sign_transaction(
                w3,
                sender,
                to=ADDRS["signer2"],
                value=1,
                gas=gas_limit,
                maxFeePerGas=fee_cap,
                maxPriorityFeePerGas=max_priority_fee,
                nonce=nonce + 1,
            )
        ).raw_transaction
    )

    follow_receipt = await asyncio.wait_for(
        w3.eth.wait_for_transaction_receipt(follow_tx_hash), timeout=60
    )
    block_number = follow_receipt["blockNumber"]
    follow_index = int(follow_receipt["transactionIndex"])

    block = await w3.eth.get_block(block_number)
    follow_tx_by_index = await w3.eth.get_transaction_by_block(
        block_number, follow_index
    )
    assert follow_tx_by_index["hash"] == follow_tx_hash
    assert follow_tx_hash in block["transactions"]
    assert failed_tx_hash not in block["transactions"]

    # eth_getBlockReceipts should include only queryable tx receipts.
    block_receipts = await w3.eth.get_block_receipts(block_number)
    assert any(r["transactionHash"] == follow_tx_hash for r in block_receipts)
    assert all(r["transactionHash"] != failed_tx_hash for r in block_receipts)

    with pytest.raises(web3.exceptions.TransactionNotFound):
        await w3.eth.get_transaction(failed_tx_hash)


def test_evm_send_recipient(mantra):
    "`tx evm send` keeps a valid recipient and rejects a bad one (evm#1277)."
    cli = mantra.cosmos_cli()
    receiver = cli.address("signer2")

    def send(to):
        return cli.raw(
            "tx",
            "evm",
            "send",
            "community",
            to,
            f"1{DEFAULT_DENOM}",
            generate_only=True,
            home=cli.data_dir,
            keyring_backend="test",
            chain_id=cli.chain_id,
        )

    # pre-fix a bech32 recipient was read as hex, sending to a mangled address
    for to in [receiver, ADDRS["signer2"]]:
        msg = json.loads(send(to))["body"]["messages"][0]
        assert msg["to_address"] == receiver, msg

    with pytest.raises(Exception, match="invalid to-address"):
        send("0xdead")


def test_evm_fee_burned(mantra):
    receipt = send_transaction(mantra.w3, {"to": ADDRS["signer1"], "value": 1})
    assert_fee_burned(mantra.cosmos_cli(), receipt)
