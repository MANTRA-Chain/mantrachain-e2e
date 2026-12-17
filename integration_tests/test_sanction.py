import pytest
import web3
from eth_account import Account
from eth_contract.contract import Contract
from eth_contract.erc20 import ERC20
from eth_contract.utils import get_initcode
from eth_contract.weth import WETH, WETH9_ARTIFACT
from pystarport.utils import wait_for_block

from .utils import (
    ACCOUNTS,
    DEFAULT_DENOM,
    WEI_PER_DENOM,
    WOM,
    assert_transfer,
    bech32_to_eth,
    build_contract,
    eth_to_bech32,
    fund_acc,
    module_address,
    send_transaction,
    submit_gov_proposal,
    wait_for_eth_tx_result,
)

pytestmark = pytest.mark.slow

GOV = module_address("gov")
# code-less delegation target, so calling a delegated account runs nothing
DELEGATE = "0xdeadbeef00000000000000000000000000000000"
DESIGNATOR = bytes.fromhex("ef0100" + DELEGATE[2:])


def require_sanction(cli):
    if not cli.has_module("wasm"):
        pytest.skip("sanction module not enabled")


def propose(mantra, tmp_path, kind, **fields):
    msg = {"@type": f"/mantrachain.sanction.v1.Msg{kind}", **fields}
    # the default 200k gas falls just short of the proposal's deposit write
    submit_gov_proposal(mantra, tmp_path, [msg], gas=300_000)


def full_sanctioner(address):
    return {"address": address, "role": "SANCTIONER_ROLE_FULL"}


def new_user(cli, name):
    user = cli.create_account(name)["address"]
    # enough for eth_estimateGas, which wants gasLimit * baseFee covered
    amt = 90_000_000_000_000_000 // WEI_PER_DENOM
    assert_transfer(cli, cli.address("community"), user, amt=amt)
    return user


def assert_never_mined(mantra, txhash):
    "JSON-RPC returns the hash before the ante runs; the ante drops it at recheck."
    cli = mantra.cosmos_cli()
    wait_for_block(cli, cli.block_height() + 3)
    with pytest.raises(web3.exceptions.TransactionNotFound):
        mantra.w3.eth.get_transaction_receipt(txhash)
    # dropped, not just pending
    with pytest.raises(web3.exceptions.TransactionNotFound):
        mantra.w3.eth.get_transaction(txhash)


def test_blacklist(mantra, tmp_path):
    cli = mantra.cosmos_cli()
    require_sanction(cli)
    community = cli.address("community")
    user = new_user(cli, "user")
    # upper-case bech32 used to be stored as typed and never matched
    fields = {"signer": GOV, "addresses": [user.upper()], "reason": "e2e"}
    propose(mantra, tmp_path, "SanctionAddresses", **fields)
    assert user in cli.query_blacklist()

    recipient = bech32_to_eth(cli.create_account("recipient")["address"])
    tx = {"from": bech32_to_eth(user), "to": recipient, "value": 1000}
    assert_never_mined(mantra, mantra.w3.eth.send_transaction(tx))
    assert mantra.w3.eth.get_balance(recipient) == 0
    rsp = cli.transfer(user, community, f"1{DEFAULT_DENOM}")
    assert rsp["code"] != 0 and "is blacklisted" in rsp["raw_log"], rsp
    # receiving still works
    assert_transfer(cli, community, user)

    propose(mantra, tmp_path, "UnsanctionAddresses", **fields)
    assert_transfer(cli, user, community)


def test_single_msg_exec_per_tx(mantra):
    cli = mantra.cosmos_cli()
    granter = cli.address("signer1")
    grantee = cli.address("signer2")
    receiver = cli.address("community")

    tx = cli.transfer(granter, receiver, f"1{DEFAULT_DENOM}", generate_only=True)
    send_msg = tx["body"]["messages"][0]
    exec_msg = {
        "@type": "/cosmos.authz.v1beta1.MsgExec",
        "grantee": grantee,
        "msgs": [send_msg],
    }
    tx["body"]["messages"] = [exec_msg, exec_msg]

    signed = cli.sign_tx_json(tx, "signer2")
    rsp = cli.broadcast_tx_json(signed)
    assert rsp.get("code") != 0, rsp
    assert "only a single MsgExec" in rsp.get("raw_log", ""), rsp


def funded_account(w3):
    acct = Account.create()
    # enough for its own gas; community's balance is shared by the whole suite
    fund_acc(w3, acct, fund=10**17)
    return acct


def deploy(w3, artifact):
    return send_transaction(w3, {"data": get_initcode(artifact)})["contractAddress"]


def delegate(w3, authority, target, data="0x", check=True):
    "Delegate `authority` to `target` and call it, with community paying the gas."
    auth = authority.sign_authorization(
        {
            "chainId": w3.eth.chain_id,
            "address": target,
            "nonce": w3.eth.get_transaction_count(authority.address),
        }
    )
    tx = {
        "to": authority.address,
        "value": 0,
        "data": data,
        "gas": 200_000,
        "authorizationList": [auth],
    }
    return send_transaction(w3, tx, check=check)


@pytest.fixture(scope="module")
def sanction(mantra, tmp_path_factory):
    "Sanction an address in one tx, as a sanctioner appointed for the module."
    cli = mantra.cosmos_cli()
    require_sanction(cli)
    tmp_path = tmp_path_factory.mktemp("sanctioner")
    sanctioner = full_sanctioner(cli.address("signer1"))
    propose(
        mantra, tmp_path, "UpdateSanctioners", authority=GOV, sanctioners=[sanctioner]
    )

    def sanction(address):
        rsp = cli.sanction_addresses([eth_to_bech32(address)], "e2e", from_="signer1")
        assert rsp["code"] == 0, rsp["raw_log"]

    yield sanction
    propose(mantra, tmp_path, "UpdateSanctioners", authority=GOV, sanctioners=[])


def test_appointment_unsanctions(mantra, tmp_path, sanction):
    "A sanction placed while an address's appointment votes can't lock it out."
    cli = mantra.cosmos_cli()
    community = cli.address("community")
    candidate = new_user(cli, "candidate")
    # not a sanctioner yet, so not protected
    sanction(bech32_to_eth(candidate))
    rsp = cli.transfer(candidate, community, f"1{DEFAULT_DENOM}")
    assert rsp["code"] != 0 and "is blacklisted" in rsp["raw_log"], rsp

    sanctioners = [full_sanctioner(cli.address("signer1")), full_sanctioner(candidate)]
    propose(
        mantra, tmp_path, "UpdateSanctioners", authority=GOV, sanctioners=sanctioners
    )
    assert candidate not in cli.query_blacklist()
    assert_transfer(cli, candidate, community)


def test_eip7702_delegation_cleared(mantra, sanction):
    w3 = mantra.w3
    acct = funded_account(w3)
    assert delegate(w3, acct, DELEGATE)["status"] == 1
    assert w3.eth.get_code(acct.address) == DESIGNATOR
    balance = w3.eth.get_balance(acct.address)

    # a 32-byte address only ends in the account's 20 bytes
    sanction(bytes(12) + bytes.fromhex(acct.address[2:]))
    assert w3.eth.get_code(acct.address) == DESIGNATOR

    sanction(acct.address)
    assert not w3.eth.get_code(acct.address)
    assert w3.eth.get_balance(acct.address) == balance


def test_eip7702_sweep(mantra, sanction):
    "A sponsored delegation to Sweeper drains an account unless it is sanctioned."
    w3 = mantra.w3
    artifact = build_contract("Sweeper")
    sweeper = deploy(w3, artifact)
    attacker = Account.create().address
    sweep = Contract(artifact["abi"]).fns.sweep(attacker).data

    victim = funded_account(w3)
    stolen = w3.eth.get_balance(victim.address)
    assert delegate(w3, victim, sweeper, sweep)["status"] == 1
    assert w3.eth.get_balance(victim.address) == 0
    assert w3.eth.get_balance(attacker) == stolen

    victim = funded_account(w3)
    held = w3.eth.get_balance(victim.address)
    sanction(victim.address)
    assert_never_mined(mantra, delegate(w3, victim, sweeper, sweep, check=False))
    assert w3.eth.get_balance(victim.address) == held


def test_allowance_from_blacklisted(mantra, sanction):
    "An allowance granted before the sanction can't move the owner's funds."
    w3 = mantra.w3
    owner = funded_account(w3)
    spender = ACCOUNTS["signer1"]
    amt = 10**16 // WEI_PER_DENOM
    # WOM is the bank-backed precompile of the EVM denom
    approve = {"to": WOM, "data": ERC20.fns.approve(spender.address, 2 * amt).data}
    assert send_transaction(w3, approve, key=owner.key)["status"] == 1

    def transfer_from():
        data = ERC20.fns.transferFrom(owner.address, spender.address, amt).data
        tx = {"to": WOM, "data": data, "gas": 200_000}
        return send_transaction(w3, tx, key=spender.key)["status"]

    before = w3.eth.get_balance(owner.address)
    assert transfer_from() == 1
    after = w3.eth.get_balance(owner.address)
    assert after < before

    sanction(owner.address)
    assert transfer_from() == 0
    assert w3.eth.get_balance(owner.address) == after


async def test_contract_funds_blacklisted(mantra, sanction):
    "A sanctioned contract can't send the funds it holds, whoever calls it."
    w3 = mantra.w3
    cli = mantra.cosmos_cli()
    weth = deploy(w3, WETH9_ARTIFACT)
    owner = funded_account(w3)
    deposit = {"to": weth, "data": WETH.fns.deposit().data, "value": 10**16}
    assert send_transaction(w3, deposit, key=owner.key)["status"] == 1
    withdraw = {"to": weth, "data": WETH.fns.withdraw(10**15).data, "gas": 200_000}
    assert send_transaction(w3, withdraw, key=owner.key)["status"] == 1

    sanction(weth)
    held = w3.eth.get_balance(weth)
    # the outflow commits as a bank send, which the send restriction rejects
    height = cli.block_height()
    txhash = send_transaction(w3, withdraw, key=owner.key, check=False)
    res = await wait_for_eth_tx_result(cli, mantra.async_w3, txhash, height)
    assert (res["codespace"], res["code"]) == ("sanction", 500), res
    assert w3.eth.get_balance(weth) == held
