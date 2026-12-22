import json

import pytest
from eth_contract.contract import Contract
from eth_contract.erc20 import ERC20
from pystarport.utils import wait_for_fn, wait_for_fn_async
from web3.logs import DISCARD

from .ibc_utils import (
    RATE_LIMIT_CHANNEL,
    assert_hermes_transfer,
    assert_ibc_transfer_flow,
    build_ics20_tx,
    ibc_denom_hash,
    ibc_timeout_ns,
    prepare_network,
    prepare_src_callback,
    query_rate_limit,
    run_hermes_transfer,
    wait_for_balance_change_async,
)
from .test_sanction import GOV, full_sanctioner, propose, require_sanction
from .utils import (
    ACCOUNTS,
    ADDRESS_PREFIX,
    ADDRS,
    DEFAULT_DENOM,
    KEYS,
    WETH_ADDRESS,
    assert_burn_tokenfactory_denom,
    assert_create_erc20_denom,
    assert_create_tokenfactory_denom,
    assert_mint_tokenfactory_denom,
    assert_tf_flow,
    assert_transfer_tokenfactory_denom,
    build_and_deploy_contract_async,
    build_contract,
    denom_to_erc20_address,
    derive_new_account,
    escrow_address,
    eth_to_bech32,
    generate_isolated_address,
    module_address,
    send_transaction_async,
    submit_gov_proposal,
    wait_for_balance_change,
)

pytestmark = pytest.mark.slow

PRECOMPILE = Contract(build_contract("ICS20I")["abi"])
ICS20 = "0x0000000000000000000000000000000000000802"
gas = 400_000
MAX_PERCENT_SEND = 1


async def ics20_send(w3, denom, amt):
    "ICS20 precompile transfer from signer1 to signer2 over channel-0."
    res = await PRECOMPILE.fns.transfer(
        "transfer",
        "channel-0",
        denom,
        amt,
        ADDRS["signer1"],
        eth_to_bech32(ADDRS["signer2"]),
        (0, 0),
        ibc_timeout_ns(),
        "",
    ).transact(w3, ACCOUNTS["signer1"], to=ICS20, gas=gas)
    assert res.status == 1
    sequence = int.from_bytes(res.logs[0].data, "big")
    assert sequence > 0


@pytest.fixture(scope="module")
def ibc(request, tmp_path_factory):
    "prepare-network"
    name = "ibc"
    chain = request.config.getoption("chain_config")
    path = tmp_path_factory.mktemp(name)
    yield from prepare_network(path, name, chain)


async def assert_tokenfactory_flow(cli, w3, signer1, receiver):
    subdenom = "test"
    gas = 300000
    tf_amt = 10**6
    transfer_amt = 1
    burn_amt = 10**3
    addr_signer1 = eth_to_bech32(signer1)
    addr_receiver = eth_to_bech32(receiver)
    tf_denom = assert_create_tokenfactory_denom(
        cli, subdenom, _from=addr_signer1, gas=620000
    )
    tf_erc20_addr = denom_to_erc20_address(tf_denom)
    assert (await ERC20.fns.decimals().call(w3, to=tf_erc20_addr)) == 0
    total = await ERC20.fns.totalSupply().call(w3, to=tf_erc20_addr)
    signer1_balance_eth = await ERC20.fns.balanceOf(signer1).call(w3, to=tf_erc20_addr)
    balance = cli.balance(addr_signer1, tf_denom)
    assert total == balance == signer1_balance_eth == 0

    balance = assert_mint_tokenfactory_denom(
        cli, tf_denom, tf_amt, _from=addr_signer1, gas=gas
    )
    signer1_balance_eth = await ERC20.fns.balanceOf(signer1).call(w3, to=tf_erc20_addr)
    total = await ERC20.fns.totalSupply().call(w3, to=tf_erc20_addr)
    assert total == balance == signer1_balance_eth == tf_amt

    balance = assert_transfer_tokenfactory_denom(
        cli, tf_denom, addr_receiver, transfer_amt, _from=addr_signer1, gas=gas
    )
    signer1_balance_eth = await ERC20.fns.balanceOf(signer1).call(w3, to=tf_erc20_addr)
    assert balance == signer1_balance_eth == tf_amt - transfer_amt

    balance = assert_burn_tokenfactory_denom(
        cli, tf_denom, burn_amt, _from=addr_signer1, gas=gas
    )
    signer1_balance_eth = await ERC20.fns.balanceOf(signer1).call(w3, to=tf_erc20_addr)
    assert balance == signer1_balance_eth == tf_amt - transfer_amt - burn_amt

    balance = cli.balance(addr_receiver, tf_denom)
    signer1_balance_eth = await ERC20.fns.balanceOf(receiver).call(w3, to=tf_erc20_addr)
    assert balance == signer1_balance_eth == transfer_amt
    return tf_denom, tf_erc20_addr


async def test_ibc_transfer(ibc):
    w3 = ibc.ibc1.async_w3
    cli = ibc.ibc1.cosmos_cli()
    cli2 = ibc.ibc2.cosmos_cli()
    signer1 = ADDRS["signer1"]
    signer2 = ADDRS["signer2"]
    addr_signer2 = eth_to_bech32(signer2)
    addr_signer1 = eth_to_bech32(signer1)
    ibc_erc20_addr = await assert_ibc_transfer_flow(
        ibc,
        chain2_denom=DEFAULT_DENOM,
        chain2_prefix=ADDRESS_PREFIX,
        return_ratio=0.5,
    )
    receiver = derive_new_account(4).address

    await assert_tf_flow(w3, receiver, signer1, signer2, ibc_erc20_addr)
    # check create mint transfer and burn tokenfactory denom
    tf_denom, tf_erc20_addr = await assert_tokenfactory_flow(cli, w3, signer1, receiver)

    transfer_amt = 50
    print(f"chain1 signer1 -> chain2 signer2 {transfer_amt}{tf_denom}")
    dst_denom, signer2_balance = assert_hermes_transfer(
        ibc.hermes,
        cli,
        "signer1",
        transfer_amt,
        cli2,
        addr_signer2,
        denom=tf_denom,
    )

    print(f"chain2 signer2 -> chain1 signer1 {transfer_amt}{dst_denom}")
    balance_bf = await ERC20.fns.balanceOf(signer1).call(w3, to=tf_erc20_addr)
    assert balance_bf == cli.balance(addr_signer1, tf_denom)
    run_hermes_transfer(
        ibc.hermes,
        cli2,
        "signer2",
        transfer_amt,
        cli,
        addr_signer1,
        denom=dst_denom,
    )
    assert cli2.balance(addr_signer2, dst_denom) == signer2_balance - transfer_amt
    balance_af = await wait_for_balance_change_async(
        w3, signer1, tf_erc20_addr, balance_bf
    )
    assert (
        balance_af == cli.balance(addr_signer1, tf_denom) == balance_bf + transfer_amt
    )
    assert cli2.balance(addr_signer2, dst_denom) == 0

    print(f"ibc precompile: chain1 signer1 -> chain2 signer2 {transfer_amt}{tf_denom}")
    balance_bf = await ERC20.fns.balanceOf(signer1).call(w3, to=tf_erc20_addr)
    signer2_balance_bf = cli2.balance(addr_signer2, dst_denom)
    await ics20_send(w3, tf_denom, transfer_amt)

    balance_af = await wait_for_balance_change_async(
        w3, signer1, tf_erc20_addr, balance_bf
    )
    assert balance_af == balance_bf - transfer_amt
    dst_balance = wait_for_balance_change(
        cli2, addr_signer2, dst_denom, signer2_balance_bf
    )
    assert dst_balance == signer2_balance_bf + transfer_amt


async def prepare_dest_callback(w3, sender, amt):
    # deploy cb contract
    contract = await build_and_deploy_contract_async(
        w3, "CounterWithCallbacks", key=KEYS["signer1"]
    )
    calldata = await contract.functions.add(WETH_ADDRESS, amt).build_transaction(
        {"from": sender, "gas": 210000}
    )
    calldata = calldata["data"][2:]
    dest_cb = {
        "dest_callback": {
            "address": contract.address,
            "gas_limit": "1000000",
            "calldata": calldata,
        }
    }
    return contract.address, json.dumps(dest_cb)


async def test_ibc_cb(ibc):
    w3 = ibc.ibc1.async_w3
    cli = ibc.ibc1.cosmos_cli()
    cli2 = ibc.ibc2.cosmos_cli()
    signer1 = ADDRS["signer1"]
    signer2 = ADDRS["signer2"]
    addr_signer1 = eth_to_bech32(signer1)
    addr_signer2 = eth_to_bech32(signer2)
    erc20_denom, total = await assert_create_erc20_denom(w3, signer1)

    # check native erc20 transfer
    res = cli.register_erc20(WETH_ADDRESS, _from="community", gas=400_000)
    assert res["code"] == 0
    erc20_denom = f"erc20:{WETH_ADDRESS}"
    res = cli.query_erc20_token_pair(erc20_denom)
    assert res["erc20_address"] == WETH_ADDRESS, res

    transfer_amt = total // 2
    print(f"chain1 signer1 -> chain2 signer2 {transfer_amt}{erc20_denom}")
    port = "transfer"
    channel = "channel-0"
    isolated = generate_isolated_address(channel, addr_signer2)
    path = f"{port}/{channel}/{erc20_denom}"
    dst_denom = f"ibc/{ibc_denom_hash(path)}"
    signer2_balance_bf = cli2.balance(addr_signer2, dst_denom)
    await ics20_send(w3, erc20_denom, transfer_amt)

    signer2_balance = wait_for_balance_change(
        cli2,
        addr_signer2,
        dst_denom,
        signer2_balance_bf,
    )
    assert signer2_balance == signer2_balance_bf + transfer_amt

    signer1_balance_eth = await ERC20.fns.balanceOf(signer1).call(w3, to=WETH_ADDRESS)
    assert signer1_balance_eth == total - transfer_amt

    # deploy cb contract
    transfer_amt = total // 2
    cb_contract, dest_cb = await prepare_dest_callback(w3, signer1, transfer_amt)
    cb_balance_bf = await ERC20.fns.balanceOf(cb_contract).call(w3, to=WETH_ADDRESS)

    print(f"chain2 signer2 -> chain1 signer1 {transfer_amt}{dst_denom}")
    run_hermes_transfer(
        ibc.hermes,
        cli2,
        "signer2",
        transfer_amt,
        cli,
        isolated,
        denom=dst_denom,
        memo=dest_cb,
    )
    assert cli2.balance(addr_signer2, dst_denom) == signer2_balance - transfer_amt
    cb_balance = await wait_for_balance_change_async(
        w3, cb_contract, WETH_ADDRESS, cb_balance_bf
    )
    assert cb_balance == cb_balance_bf + transfer_amt
    escrow_addr = escrow_address(port, channel)
    assert cli.balance(escrow_addr, erc20_denom) == 0
    assert cli2.balance(addr_signer2, dst_denom) == 0

    # malformed dest_callback: dest chain writes error ack, sender voucher refunded
    mal_amt = 10
    print(f"chain1 signer1 -> chain2 signer2 {mal_amt}{erc20_denom} (mint vouchers)")
    await ics20_send(w3, erc20_denom, mal_amt)
    voucher_bf = wait_for_balance_change(cli2, addr_signer2, dst_denom, 0)
    assert voucher_bf == mal_amt

    cb_balance_pre_mal = await ERC20.fns.balanceOf(cb_contract).call(
        w3, to=WETH_ADDRESS
    )
    escrow_pre_mal = cli.balance(escrow_addr, erc20_denom)

    # calldata is not valid hex: must fail GetDestCallbackData on the dest chain.
    mal_memo = json.dumps(
        {"dest_callback": {"address": cb_contract, "calldata": "not_hex!"}}
    )
    print(f"chain2 signer2 -> chain1 (malformed dest_callback) {mal_amt}{dst_denom}")
    run_hermes_transfer(
        ibc.hermes,
        cli2,
        "signer2",
        mal_amt,
        cli,
        addr_signer1,
        denom=dst_denom,
        memo=mal_memo,
    )

    # After error ack is relayed back, chain2 refunds signer2's voucher.
    wait_for_fn(
        "voucher refund", lambda: cli2.balance(addr_signer2, dst_denom) == voucher_bf
    )

    # chain1 escrow must be unchanged: error ack reverts the un-escrow on recv.
    assert (
        cli.balance(escrow_addr, erc20_denom) == escrow_pre_mal
    ), "escrow on source chain changed after malformed dest_callback"
    # cb contract must not have received any funds: callback never executed.
    cb_balance_post_mal = await ERC20.fns.balanceOf(cb_contract).call(
        w3, to=WETH_ADDRESS
    )
    assert (
        cb_balance_post_mal == cb_balance_pre_mal
    ), "cb contract balance changed despite malformed dest_callback"


async def test_ibc_src_ack_callback(ibc):
    w3 = ibc.ibc2.async_w3
    cli = ibc.ibc2.cosmos_cli()
    signer2 = ADDRS["signer2"]

    erc20_denom, total = await assert_create_erc20_denom(w3, signer2)

    res = cli.register_erc20(WETH_ADDRESS, _from="community", gas=400_000)
    assert res["code"] == 0, res

    send_amt = total // 10
    cb, src_cb_memo = await prepare_src_callback(w3, "signer2", send_amt)

    addr_signer1 = eth_to_bech32(ADDRS["signer1"])

    tx = await build_ics20_tx(
        cb.functions.ibcTransfer,
        sender=signer2,
        denom=erc20_denom,
        amt=send_amt,
        receiver=addr_signer1,
        memo=src_cb_memo,
    )

    txreceipt = await send_transaction_async(w3, ACCOUNTS["signer2"], **tx)
    assert txreceipt["status"] == 1

    # ack callback increments counter on the source contract
    async def check_ack():
        val = await cb.functions.counter().call()
        return val if val >= 1 else None

    ack_counter = await wait_for_fn_async("ack callback", check_ack)
    assert ack_counter >= 1


async def test_ibc_src_ack_callback_out_of_gas(ibc):
    """A failed callback is charged its gas (GHSA-g4j8-fp3x-266f).

    IBC-Go detects a callback that the relayer starved of gas through the
    callback gas meter. Unpatched, x/ibc/callbacks dropped the gas of a failed
    EVM call, so a callback that ran out of gas looked like one that barely ran
    and was never retried. Fixed in evm v0.6.6-rc15.
    """
    w3 = ibc.ibc2.async_w3
    cli = ibc.ibc2.cosmos_cli()
    signer2 = ADDRS["signer2"]

    # earlier tests in this module may have set up WETH already
    if not await w3.eth.get_code(WETH_ADDRESS):
        await assert_create_erc20_denom(w3, signer2)
    res = cli.register_erc20(WETH_ADDRESS, _from="community", gas=400_000)
    assert res["code"] == 0 or "already registered" in res["raw_log"], res

    erc20_denom = f"erc20:{WETH_ADDRESS}"
    send_amt = 10
    cb, src_cb_memo = await prepare_src_callback(w3, "signer2", send_amt)
    callback_gas = int(json.loads(src_cb_memo)["src_callback"]["gas_limit"])
    tx = await cb.functions.setBurnGasOnAck(True).build_transaction(
        {"from": signer2, "gas": 100_000}
    )
    await send_transaction_async(w3, ACCOUNTS["signer2"], **tx)

    tx = await build_ics20_tx(
        cb.functions.ibcTransfer,
        sender=signer2,
        denom=erc20_denom,
        amt=send_amt,
        receiver=eth_to_bech32(ADDRS["signer1"]),
        memo=src_cb_memo,
    )
    receipt = await send_transaction_async(w3, ACCOUNTS["signer2"], **tx)
    logs = cb.events.IBCTransferSent().process_receipt(receipt, errors=DISCARD)
    seq = logs[0]["args"]["sequence"]

    query = (
        "acknowledge_packet.packet_src_channel='channel-0' AND "
        f"acknowledge_packet.packet_sequence='{seq}'"
    )
    txs = wait_for_fn("ack relayed", lambda: cli.tx_search_rpc(query))
    gas_used = int(txs[0]["tx_result"]["gas_used"])
    assert gas_used > callback_gas, f"the ack tx used only {gas_used} gas"


async def test_ibc_refund_keeps_coins_when_reconversion_fails(ibc):
    """A refund whose conversion back to ERC20 fails still reaches the sender.

    On an error ack or a timeout, x/erc20 converts the refunded coins of a
    native ERC20 back to the token. Unpatched, a failed conversion used up all
    its gas, so here the ack could not be relayed at all; given the gas, it kept
    the coins it had escrowed. Fixed in evm v0.6.6-rc19 (GHSA-98f2-79f2-3p5p).
    """
    w3 = ibc.ibc1.async_w3
    cli = ibc.ibc1.cosmos_cli()
    signer1 = eth_to_bech32(ADDRS["signer1"])
    token = await build_and_deploy_contract_async(
        w3, "FreezableToken", key=KEYS["signer1"]
    )
    res = cli.register_erc20(token.address, _from="community", gas=400_000)
    assert res["code"] == 0, res["raw_log"]
    denom, amt = f"erc20:{token.address}", 1000
    res = cli.convert_erc20(token.address, amt, _from="signer1", gas=400_000)
    assert res["code"] == 0, res["raw_log"]
    # the token now rejects the transfer that converts the refund back
    tx = await token.functions.setFrozen(True).build_transaction(
        {"from": ADDRS["signer1"], "gas": 100_000}
    )
    await send_transaction_async(w3, ACCOUNTS["signer1"], **tx)

    escrow = escrow_address("transfer", "channel-0")
    escrowed = cli.balance(escrow, denom)
    balance = cli.balance(signer1, denom)
    # the counterparty acknowledges a transfer to an invalid receiver with an error
    res = cli.ibc_transfer("invalid", f"{amt}{denom}", "channel-0", _from="signer1")
    assert res["code"] == 0, res["raw_log"]
    wait_for_fn("refund relayed", lambda: cli.balance(escrow, denom) == escrowed)
    assert cli.balance(signer1, denom) == balance, "the sender lost the refund"


def test_rate_limited_transfer(ibc, tmp_path):
    """Sends over the quota are rejected on the ICS4 send path.

    Kept among the tests that relay: hermes stops a channel's workers after 50
    idle blocks, and does not relay a packet sent as they stop.
    """
    cli = ibc.ibc1.cosmos_cli()
    cli2 = ibc.ibc2.cosmos_cli()
    community = cli.address("community")
    receiver = cli2.address("community")

    msg = {
        "@type": "/ratelimit.v1.MsgAddRateLimit",
        "authority": module_address("gov"),
        "denom": DEFAULT_DENOM,
        "channel_or_client_id": RATE_LIMIT_CHANNEL,
        "max_percent_send": str(MAX_PERCENT_SEND),
        "max_percent_recv": "100",
        "duration_hours": "24",
    }
    # the default 200k gas falls just short of the proposal's deposit write
    submit_gov_proposal(ibc.ibc1, tmp_path, [msg], gas=300000)

    limit = query_rate_limit(ibc.ibc1)
    assert limit["quota"]["max_percent_send"] == str(MAX_PERCENT_SEND), limit
    quota = int(limit["flow"]["channel_value"]) * MAX_PERCENT_SEND // 100
    balance = cli.balance(community)
    assert (
        balance > quota + 10**18
    ), f"community balance {balance} cannot exceed the {quota} send quota"

    # one send over the quota is rejected by the rate-limiting middleware
    rsp = cli.ibc_transfer(
        receiver, f"{quota + 1}{DEFAULT_DENOM}", RATE_LIMIT_CHANNEL, from_=community
    )
    assert rsp["code"] != 0, rsp
    assert "quota" in rsp["raw_log"], rsp["raw_log"]

    # an in-quota send passes and its outflow is recorded
    amt = 10**18
    path = f"transfer/{RATE_LIMIT_CHANNEL}/{DEFAULT_DENOM}"
    dst_denom = f"ibc/{ibc_denom_hash(path)}"
    balance_bf = cli2.balance(receiver, dst_denom)
    rsp = cli.ibc_transfer(
        receiver, f"{amt}{DEFAULT_DENOM}", RATE_LIMIT_CHANNEL, from_=community
    )
    assert rsp["code"] == 0, rsp["raw_log"]
    assert wait_for_balance_change(cli2, receiver, dst_denom, balance_bf) == (
        balance_bf + amt
    )
    assert int(query_rate_limit(ibc.ibc1)["flow"]["outflow"]) == amt


async def test_ibc_src_callback_malformed_memo(ibc):
    """Malformed src_callback memos must fail at SendPacket time (EVM tx reverts)."""
    w3 = ibc.ibc2.async_w3
    signer2 = ADDRS["signer2"]

    erc20_denom = f"erc20:{WETH_ADDRESS}"
    send_amt = 10
    cb, _ = await prepare_src_callback(w3, "signer2", send_amt)
    cb_balance_bf = await ERC20.fns.balanceOf(cb.address).call(w3, to=WETH_ADDRESS)

    addr_signer1 = eth_to_bech32(ADDRS["signer1"])
    cases = [
        ("empty-callback-address", '{"src_callback": {"address": ""}}'),
        (
            "gas-limit-not-string",
            f'{{"src_callback": {{"address": "{cb.address}", "gas_limit": 500000}}}}',
        ),
        (
            "calldata-not-hex",
            f'{{"src_callback": {{"address": "{cb.address}", "calldata": "not_hex"}}}}',
        ),
    ]

    for name, memo in cases:
        print(f"case {name}: memo={memo}")

        tx = await build_ics20_tx(
            cb.functions.ibcTransfer,
            sender=signer2,
            denom=erc20_denom,
            amt=send_amt,
            receiver=addr_signer1,
            memo=memo,
        )

        receipt = await send_transaction_async(
            w3, ACCOUNTS["signer2"], check=False, **tx
        )
        assert receipt["status"] == 0, (
            f"[{name}] expected revert at SendPacket for memo {memo!r}, "
            f"got success: {receipt}"
        )

        # Contract WETH balance must be unchanged from the post-funding pin — the
        # EVM revert should have rolled back any escrow attempt.
        cb_balance = await ERC20.fns.balanceOf(cb.address).call(w3, to=WETH_ADDRESS)
        assert cb_balance == cb_balance_bf, (
            f"[{name}] contract balance changed despite revert: "
            f"{cb_balance} != {cb_balance_bf}"
        )


def test_sanction_escrow(ibc, tmp_path):
    "Only governance can sanction the escrow account of an open channel."
    mantra = ibc.ibc1
    cli = mantra.cosmos_cli()
    require_sanction(cli)
    escrow = escrow_address("transfer", "channel-0")
    sanctioners = [
        full_sanctioner(cli.address("signer1")),
        {"address": cli.address("signer2"), "role": "SANCTIONER_ROLE_ADD_ONLY"},
    ]
    propose(
        mantra, tmp_path, "UpdateSanctioners", authority=GOV, sanctioners=sanctioners
    )
    for name in ["signer1", "signer2"]:
        rsp = cli.sanction_addresses([escrow], "e2e", from_=name)
        assert rsp["code"] != 0 and "IBC escrow account" in rsp["raw_log"], rsp
    assert escrow not in cli.query_blacklist()

    fields = {"signer": GOV, "addresses": [escrow], "reason": "e2e"}
    propose(mantra, tmp_path, "SanctionAddresses", **fields)
    assert escrow in cli.query_blacklist()
    propose(mantra, tmp_path, "UnsanctionAddresses", **fields)
