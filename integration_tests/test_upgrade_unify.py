import json
import subprocess
import time
from datetime import datetime, timedelta, timezone

import pytest
import requests
import tomlkit
from eth_contract.contract import Contract
from eth_contract.erc20 import ERC20
from pystarport import ports
from pystarport.utils import wait_for_new_blocks, wait_for_port

from .network import Mantra
from .upgrade_utils import (
    do_upgrade,
    setup_mantra_upgrade,
)
from .utils import (
    ACCOUNTS,
    ADDRS,
    CHAIN_ID,
    DEFAULT_DENOM,
    FIELD_IBC2_PORT_ID,
    WASM_GAS,
    AsyncGreeter,
    Greeter,
    abci_query,
    account_meta,
    api_url,
    assert_create_tokenfactory_denom,
    assert_fee_burned,
    assert_grant_authorizations,
    assert_mint_tokenfactory_denom,
    assert_set_tokenfactory_denom,
    assert_transfer,
    assert_transfer_tokenfactory_denom,
    assert_withdraw_rewards,
    bech32_to_eth,
    build_contract,
    call_with_retry_async,
    create_consumer_chain,
    create_periodic_vesting_acct,
    denom_to_erc20_address,
    derive_new_account,
    ensure_comet_mempool_app,
    eth_to_bech32,
    instantiate_contract_pair,
    module_address,
    send_grant_spend_limit,
    send_transaction_async,
    store_query,
    update_consumer_chain,
    update_node_cmd,
    verify_contract_info,
    verify_tax_distribution,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.skipped]

STAKING = "0x0000000000000000000000000000000000000800"
WAIT_HEIGHT = 16
# blacklisted in genesis, see cosmovisor.jsonnet
V8_4_EXPLOITER = "mantra13n9sk3p8x7tpq9adgxvzv9q0qev953mld0hwva"
# how long an allowance granted before the v8.11.0 hop outlives it
ALLOWANCE_TTL = 90


@pytest.fixture(scope="module")
def custom_mantra(request, tmp_path_factory):
    chain = request.config.getoption("chain_config")
    yield from setup_mantra_upgrade(
        tmp_path_factory, chain, 27010, genesis="v8.7.0-pre.1"
    )


async def test_cosmovisor_upgrade(custom_mantra: Mantra, tmp_path):
    c = custom_mantra
    cli = c.cosmos_cli()
    w3 = c.async_w3
    grpc_cmd = cli.raw.cmd
    community = "community"  # cli key name
    community_addr = ADDRS["community"]  # eth address

    # capture an early height + state for the grpc-only archive checks below
    greeter = AsyncGreeter()
    await greeter.deploy(w3)
    old_height = cli.block_height()
    assert "Hello" == await greeter.greet(block_identifier=old_height)
    balance_bf = await w3.eth.get_balance(community_addr, block_identifier=old_height)

    # pre-v8 state: everything below has to survive the v8.x upgrade chain
    addr_a = cli.address(community)
    subdenom = f"admin{time.time()}"
    gas = 300000
    # the genesis binary pairs an erc20 with the denom, so these write through to
    # the contract too; a mint alone measures ~305k, well over the plain 300k
    tf_gas = 620000
    denom = assert_create_tokenfactory_denom(cli, subdenom, _from=addr_a, gas=tf_gas)
    assert_set_tokenfactory_denom(cli, tmp_path, denom, _from=addr_a, gas=tf_gas)

    # fund a fresh eth account, deploy a contract and delegate later via it
    acc_c = derive_new_account(101)
    addr_c = eth_to_bech32(acc_c.address)
    delegate_amt = 5_000_000_000_000_000_000
    assert_transfer(
        cli,
        addr_a,
        addr_c,
        amt=10**18 + delegate_amt,
    )
    contract = Greeter("Greeter", acc_c.key)
    contract.deploy(c.w3)
    assert contract.contract.caller.greet() == "Hello"

    addr_b = cli.create_account("recover")["address"]
    sender = bech32_to_eth(addr_b)
    tf_erc20_addr = denom_to_erc20_address(denom)
    tf_amt = 10**6
    transfer_amt = 1000

    # addr_b sends the erc20 tx below, so fund it for gas rather than with tf_amt
    assert_transfer(cli, addr_a, addr_b, amt=10**18)
    assert_mint_tokenfactory_denom(cli, denom, tf_amt, _from=addr_a, gas=tf_gas)
    assert_transfer_tokenfactory_denom(
        cli,
        denom,
        addr_b,
        transfer_amt,
        _from=addr_a,
        gas=tf_gas,
    )

    balance = cli.balance(addr_b, denom)
    balance_eth = await ERC20.fns.balanceOf(sender).call(w3, to=tf_erc20_addr)
    total = await ERC20.fns.totalSupply().call(w3, to=tf_erc20_addr)
    assert total == tf_amt and balance == balance_eth == transfer_amt

    transfer_amt2 = 5
    receiver = derive_new_account(4).address
    await ERC20.fns.transfer(receiver, transfer_amt2).transact(
        w3, sender, to=tf_erc20_addr, gasPrice=(await w3.eth.gas_price)
    )
    assert (
        cli.balance(addr_b, denom)
        == await ERC20.fns.balanceOf(sender).call(w3, to=tf_erc20_addr)
        == transfer_amt - transfer_amt2
    )
    assert (
        cli.balance(eth_to_bech32(receiver), denom)
        == await ERC20.fns.balanceOf(receiver).call(w3, to=tf_erc20_addr)
        == transfer_amt2
    )

    # historical anchor for pre-v8 contract/erc20 state
    hist_height = cli.block_height()

    # the genesis binary already stores the ibc2 port at the new field, which
    # v8.8.0's ContractInfo migration has to leave alone
    _, legacy_contracts = instantiate_contract_pair(cli)
    verify_contract_pair(cli, legacy_contracts, FIELD_IBC2_PORT_ID)

    # fee grant + authorization grants, checked again after the upgrades
    granter = cli.address("signer1")
    grantee = cli.address("signer2")
    rsp = cli.grant_fee_allowance(granter, grantee)
    assert rsp["code"] == 0, rsp["raw_log"]
    rsp = cli.revoke_fee_grant(granter, grantee)
    assert rsp["code"] == 0, rsp["raw_log"]

    fee_grant_spend_limit = 5
    rsp = cli.grant_fee_allowance(
        granter,
        grantee,
        spend_limit=f"{fee_grant_spend_limit}{DEFAULT_DENOM}",
    )
    assert rsp["code"] == 0, rsp["raw_log"]

    spend_limit = 200
    val_ops = assert_grant_authorizations(cli, granter, grantee, spend_limit)

    rsp = cli.delegate_amount(
        val_ops[0],
        f"{delegate_amt}{DEFAULT_DENOM}",
        _from="signer1",
    )
    assert rsp["code"] == 0, rsp["raw_log"]

    periodic_amt = 1
    coin = f"{periodic_amt}{DEFAULT_DENOM}"
    periodic_addr = create_periodic_vesting_acct(cli, tmp_path, coin, from_=community)

    # first upgrade, triggered inside withdraw-rewards flow, cb freezes node2 at
    # its pre-upgrade state as the grpc-only archive node used later
    def cb(cli):
        wait_for_new_blocks(cli, 2)
        stop_height = cli.block_height()
        c.supervisorctl("stop", f"{CHAIN_ID}-node2")
        update_node_cmd(c.base_dir, grpc_cmd, 2, grpc_only=True)
        target_height = stop_height + WAIT_HEIGHT
        cli = do_upgrade(c, "v8.8.0", target_height)
        return cli, target_height

    # validator self-delegation needs more than the cli's 200k default
    target_height = assert_withdraw_rewards(c, cb, gas=gas)
    stop_height = target_height - WAIT_HEIGHT
    cli = c.cosmos_cli()

    verify_tax_distribution(cli, target_height)

    # delegate via precompile after the upgrade
    staking = Contract(build_contract("StakingI")["abi"])
    res = await staking.fns.delegate(acc_c.address, val_ops[0], delegate_amt).transact(
        w3, acc_c, to=STAKING, gas=gas
    )
    assert res.status == 1

    # tokenfactory erc20 transfer still works after the upgrade
    await ERC20.fns.transfer(receiver, transfer_amt2).transact(
        w3, sender, to=tf_erc20_addr, gasPrice=(await w3.eth.gas_price)
    )
    assert (
        cli.balance(addr_b, denom)
        == await ERC20.fns.balanceOf(sender).call(w3, to=tf_erc20_addr)
        == transfer_amt - transfer_amt2 * 2
    )

    # historical contract/erc20 calls against pre-v8 state
    assert contract.contract.caller(block_identifier=hist_height).greet() == "Hello"
    hist_balance = await ERC20.fns.balanceOf(sender).call(
        w3, to=tf_erc20_addr, block_identifier=hist_height
    )
    assert hist_balance == transfer_amt - transfer_amt2

    # periodic vesting, fee grant and send authorization survive the upgrade
    acct = cli.account(periodic_addr)["account"]
    assert acct["type"] == "/cosmos.vesting.v1beta1.PeriodicVestingAccount"
    expected_coin = {"denom": DEFAULT_DENOM, "amount": f"{periodic_amt}"}
    assert acct["value"]["base_vesting_account"]["original_vesting"] == [expected_coin]
    assert acct["value"]["vesting_periods"][0]["amount"] == [expected_coin]

    grant_detail = cli.query_grant(granter, grantee)
    assert grant_detail["allowance"]["value"] == {
        "spend_limit": [
            {
                "denom": DEFAULT_DENOM,
                "amount": str(fee_grant_spend_limit),
            }
        ]
    }

    assert send_grant_spend_limit(cli, granter, grantee) == spend_limit

    # block events survive the upgrade and can be pruned afterwards
    def get_block_events():
        rsp = requests.get(
            f"{cli.node_rpc_http}/block_results?height={target_height}"
        ).json()
        result = rsp.get("result")
        if result is None:
            return []
        return result.get("finalize_block_events") or []

    assert len(get_block_events()) > 0

    # node2 is frozen as the grpc-only archive node, so only restart the
    # two validators for the block-events check.
    nodes = [f"{CHAIN_ID}-node{i}" for i in range(2)]
    c.supervisorctl("stop", "all")
    cli.cleanup_block_events(target_height)
    c.supervisorctl("start", *nodes)
    wait_for_new_blocks(cli, 1)
    assert len(get_block_events()) == 0

    verify_removed_modules(cli)
    opt_in = verify_provider(cli)
    verify_contract_pair(cli, legacy_contracts, FIELD_IBC2_PORT_ID)

    # v8.10.0-pre.1 migrates x/sanction to v2 and removes the ICA module, as
    # v8.9.0-pre.4 did on mainnet and Dukong
    verify_ica_present(cli)
    cli = do_upgrade(c, "v8.10.0-pre.1", cli.block_height() + WAIT_HEIGHT)
    blacklist = cli.query_blacklist()
    assert V8_4_EXPLOITER in blacklist, f"blacklist fail in v8.10.0-pre.1: {blacklist}"
    verify_ica_removed(cli, tmp_path)

    # v8.11.0 brings sdk v0.55 and the app-side mempool, and removes the
    # interchain security provider
    numbered = cli.address("signer2")
    number, _ = account_meta(cli, numbered)
    allowance = grant_expiring_allowance(cli)
    assert {PROVIDER, PARAMS} <= module_versions(cli)
    store_query(cli, PARAMS_QUERY, b"")  # served until the hop
    assert_transfer(cli, cli.address("community"), PROVIDER_POOL)  # to sweep
    ensure_comet_mempool_app(c.base_dir)
    cli = do_upgrade(c, "v8.11.0", cli.block_height() + WAIT_HEIGHT)
    assert allowance_granted(c, *allowance[:2]), "expired before the hop"
    verify_contract_pair(cli, legacy_contracts, FIELD_IBC2_PORT_ID)
    verify_account_numbers(cli, numbered, number)
    await verify_evm_fees(cli, w3)
    verify_provider_removed(cli, opt_in)
    verify_sdk55(cli)
    verify_staking_drives_valset(cli)

    # grpc-only historical queries via the frozen node2 archive (backend for node0)
    grpc_node = 2
    api_port = ports.api_port(c.base_port(grpc_node))
    grpc_port = ports.grpc_port(c.base_port(grpc_node))

    def start_grpc_node(logfile):
        return subprocess.Popen(
            [
                grpc_cmd,
                "start",
                "--grpc-only",
                "--home",
                c.base_dir / f"node{grpc_node}",
            ],
            stdout=logfile,
            stderr=subprocess.STDOUT,
        )

    async def test_historical_queries():
        data = greeter.contract.fns.setGreeting("world").data
        tx = {"to": greeter.address, "from": community_addr, "data": data}
        assert await greeter.greet(block_identifier=old_height) == "Hello"
        assert await w3.eth.estimate_gas(tx, block_identifier=old_height) > 0
        assert (
            await w3.eth.get_balance(community_addr, block_identifier=old_height)
            == balance_bf
        )

    async def query_greeter():
        return await greeter.greet(block_identifier=old_height)

    with (c.base_dir / f"node{grpc_node}.log").open("a") as logfile:
        proc = start_grpc_node(logfile)

        try:
            for port in (grpc_port, api_port):
                wait_for_port(port)

            cli = c.cosmos_cli()
            c.supervisorctl("stop", f"{CHAIN_ID}-node0")
            path = cli.data_dir / "config/app.toml"
            cfg = tomlkit.parse(path.read_text())
            backup_config = json.dumps({f"127.0.0.1:{grpc_port}": [0, stop_height]})
            cfg["grpc"]["historical-grpc-address-block-range"] = backup_config
            path.write_text(tomlkit.dumps(cfg))
            c.supervisorctl("start", f"{CHAIN_ID}-node0")
            wait_for_new_blocks(cli, 1)

            evmrpc_port = ports.evmrpc_port(c.base_port(0))
            wait_for_port(evmrpc_port)

            await test_historical_queries()

            # restart the grpc-only node
            proc.terminate()
            proc.wait(timeout=5)
            assert await call_with_retry_async(query_greeter, expect_error=True)

            balance = await w3.eth.get_balance(community_addr)
            proc = start_grpc_node(logfile)
            for port in (grpc_port, api_port):
                wait_for_port(port)
            wait_for_new_blocks(cli, 1)

            assert await call_with_retry_async(query_greeter, expect_error=False)
            await test_historical_queries()
            assert await w3.eth.get_balance(community_addr) == balance
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait()

    # the allowance expires on the new binary only now
    verify_allowance_pruned(c, *allowance)


def verify_provider(cli):
    params = cli.get_params("provider")
    assert params["blocks_per_epoch"] == "10"
    assert params["number_of_epochs_to_start_receiving_rewards"] == "2"
    fee = params.get("consumer_reward_denom_registration_fee")
    assert fee == {"denom": DEFAULT_DENOM, "amount": "4000000000000000000"}
    assert int(params.get("max_provider_consensus_validators")) > 0
    consumer_id = create_consumer_chain(cli, "test-consumer-1", from_="validator")
    rsp = cli.provider_opt_in(consumer_id, from_="validator")
    assert rsp["code"] == 0, rsp["raw_log"]

    authority = module_address("gov")
    owner_address = cli.address("validator")
    update_consumer_chain(
        cli,
        consumer_id,
        cli.data_dir.parent,
        owner_address,
        authority,
        from_="validator",
    )

    wait_for_new_blocks(cli, 1)
    assert cli.provider_consumer_genesis(consumer_id) is not None
    return rsp["txhash"]


def verify_contract_pair(cli, addrs, field, name="signer1"):
    "Both ContractInfos sit at `field`, and a cross-contract call decodes them."
    for addr in addrs:
        verify_contract_info(cli, addr, field)
    caller, callee = addrs
    res = cli.wasm_execute(
        caller,
        {"call_contract": {"contract": callee, "reply": True}},
        f"10{DEFAULT_DENOM}",
        _from=name,
        gas=WASM_GAS,
    )
    assert res["code"] == 0, res["raw_log"]


async def verify_evm_fees(cli, w3):
    "Virtual fee collection needs an 18-decimal display unit to charge the fee."
    metadata = cli.query_bank_denom_metadata(DEFAULT_DENOM)
    units = {u["denom"]: int(u.get("exponent", 0)) for u in metadata["denom_units"]}
    assert units.get(metadata["display"]) == 18, metadata

    receipt = await send_transaction_async(
        w3, ACCOUNTS["community"], to=ADDRS["signer1"], value=1000
    )
    assert receipt.status == 1
    assert_fee_burned(cli, receipt)


def verify_account_numbers(cli, addr, number):
    "Existing numbers stay; a new account draws a pseudorandom one and signs with it."
    assert account_meta(cli, addr)[0] == number
    community = cli.address("community")
    new = cli.create_account(f"post_sdk54_{time.time_ns()}")["address"]
    assert_transfer(cli, community, new, amt=10**17)
    assert account_meta(cli, new)[0] >= 1 << 63
    assert_transfer(cli, new, community)


def grant_expiring_allowance(cli):
    "An allowance with an expiry, so its queue entry predates feegrant v3."
    granter, grantee = cli.address("signer1"), cli.address("community")
    expiry = datetime.now(timezone.utc) + timedelta(seconds=ALLOWANCE_TTL)
    expiration = expiry.strftime("%Y-%m-%dT%H:%M:%SZ")
    rsp = cli.grant_fee_allowance(granter, grantee, expiration=expiration)
    assert rsp["code"] == 0, rsp["raw_log"]
    return granter, grantee, expiry


def allowance_granted(c, granter, grantee):
    rsp = requests.get(api_url(c, f"/cosmos/feegrant/v1beta1/allowances/{grantee}"))
    return any(a["granter"] == granter for a in rsp.json()["allowances"])


def verify_allowance_pruned(c, granter, grantee, expiry):
    "Pruning decodes the migrated queue entry; a bad one would halt the chain."
    time.sleep(max(0, (expiry - datetime.now(timezone.utc)).total_seconds()))
    wait_for_new_blocks(c.cosmos_cli(), 2)
    assert not allowance_granted(c, granter, grantee)


ICA_STORES = ["icahost", "icacontroller"]
ICA_MODULE = "interchainaccounts"
ICA_HOST_PARAMS = "/ibc.applications.interchain_accounts.host.v1.Query/Params"


def module_versions(cli):
    rsp = cli._query("upgrade", "module-versions")
    return {m["name"] for m in rsp["module_versions"]}


def verify_ica_present(cli):
    assert ICA_MODULE in module_versions(cli)
    store_query(cli, ICA_HOST_PARAMS, b"")
    for store in ICA_STORES:
        store_query(cli, f"/store/{store}/key", b"params")


def verify_module_removed(cli, module, query, stores):
    "The module's version entry, `query` and `stores` are gone."
    assert module not in module_versions(cli)
    rsp = abci_query(cli, query)
    assert rsp["code"] != 0, f"{query} still served: {rsp}"
    for store in stores:
        rsp = abci_query(cli, f"/store/{store}/key", b"params")
        assert f"no such store: {store}" in rsp["log"], rsp


def verify_ica_removed(cli, tmp_path):
    "The interchain accounts module is gone."
    verify_module_removed(cli, ICA_MODULE, ICA_HOST_PARAMS, ICA_STORES)

    # the ICA msg types still decode, but no handler routes them
    proposal = tmp_path / "ica_proposal.json"
    msg = {
        "@type": "/ibc.applications.interchain_accounts.host.v1.MsgUpdateParams",
        "signer": module_address("gov"),
        "params": {"host_enabled": False, "allow_messages": ["*"]},
    }
    proposal.write_text(
        json.dumps(
            {
                "title": "ica",
                "summary": "ica",
                "deposit": f"1{DEFAULT_DENOM}",
                "messages": [msg],
            }
        )
    )
    # explicit gas: simulating would fail before the tx is sent
    rsp = cli.submit_gov_proposal(proposal, from_="community", gas=300_000)
    assert rsp["code"] != 0, f"ICA proposal was accepted: {rsp}"
    assert "proposal message not recognized by router" in rsp["raw_log"], rsp


PROVIDER = "provider"
PROVIDER_PARAMS = "/interchain_security.ccv.provider.v1.Query/QueryParams"
PROVIDER_POOL = module_address("consumer_rewards_pool")
PARAMS = "params"
PARAMS_QUERY = "/cosmos.params.v1beta1.Query/Subspaces"
KEY_ROTATION_POOL = module_address("key_rotation_fee_pool")


def verify_sdk55(cli):
    "sdk v0.55 drops x/params and adds the key rotation fee and ML-DSA-65 sig cost."
    verify_module_removed(cli, PARAMS, PARAMS_QUERY, [PARAMS])
    staking = cli.get_params("staking")
    # 1 MANTRA
    fee = {"denom": staking["bond_denom"], "amount": str(10**18)}
    assert staking["key_rotation_fee"] == fee, staking
    assert cli.get_params("auth")["sig_verify_cost_mldsa65"] == "750"
    # a module account, so blocked
    rsp = cli.transfer(cli.address("community"), KEY_ROTATION_POOL, f"1{DEFAULT_DENOM}")
    assert "is not allowed to receive funds" in rsp["raw_log"], rsp


def verify_provider_removed(cli, opt_in):
    "The provider is gone: its msg types still decode, its pool is swept and blocked."
    verify_module_removed(cli, PROVIDER, PROVIDER_PARAMS, [PROVIDER])
    msg = cli.query_tx("hash", opt_in)["tx"]["body"]["messages"][0]
    assert msg["@type"] == "/interchain_security.ccv.provider.v1.MsgOptIn", msg
    assert cli.balance(PROVIDER_POOL) == 0
    rsp = cli.transfer(cli.address("community"), PROVIDER_POOL, f"1{DEFAULT_DENOM}")
    assert "is not allowed to receive funds" in rsp["raw_log"], rsp


def voting_powers(cli):
    "Voting power by consensus pubkey, in CometBFT's validator set and x/staking's."
    rsp = requests.get(f"{cli.node_rpc_http}/validators", params={"per_page": 100})
    comet = {
        v["pub_key"]["value"]: int(v["voting_power"])
        for v in rsp.json()["result"]["validators"]
    }
    staking = {
        v["consensus_pubkey"]["value"]: int(v["tokens"]) // 10**18
        for v in cli.validators()
        if v["status"] == "BOND_STATUS_BONDED"
    }
    return comet, staking


def verify_staking_drives_valset(cli):
    "x/staking returns the validator updates, so CometBFT follows a delegation."
    comet, before = voting_powers(cli)
    assert comet == before
    val = cli.validators()[0]
    amount = f"{3 * 10**18}{DEFAULT_DENOM}"
    rsp = cli.delegate_amount(val["operator_address"], amount, _from="community")
    assert rsp["code"] == 0, rsp["raw_log"]
    wait_for_new_blocks(cli, 3)  # validator updates apply two blocks later
    comet, after = voting_powers(cli)
    assert comet == after != before


def verify_removed_modules(cli):
    assert not cli.has_module("oracle")
    assert not cli.has_module("marketmap")

    with pytest.raises(AssertionError):
        cli.get_params("oracle")

    with pytest.raises(AssertionError):
        cli.get_params("marketmap")
