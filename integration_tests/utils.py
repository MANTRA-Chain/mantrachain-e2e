import asyncio
import base64
import binascii
import configparser
import datetime
import gzip
import hashlib
import json
import os
import re
import secrets
import subprocess
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from itertools import takewhile
from pathlib import Path

import bech32
import eth_utils
import requests
import solcx
import tomlkit
import web3
from dateutil.parser import isoparse
from dotenv import load_dotenv
from eth_account import Account
from eth_account.signers.base import BaseAccount
from eth_bloom import BloomFilter
from eth_contract.contract import Contract as ContractAsync
from eth_contract.create2 import create2_address
from eth_contract.deploy_utils import (
    ensure_create2_deployed,
    ensure_deployed_by_create2,
)
from eth_contract.erc20 import ERC20
from eth_contract.utils import ZERO_ADDRESS, balance_of, get_initcode
from eth_contract.utils import send_transaction as _send_transaction_async
from eth_contract.weth import WETH, WETH9_ARTIFACT
from eth_utils import big_endian_to_int, to_checksum_address
from hexbytes import HexBytes
from pystarport import cluster, ports
from pystarport.utils import (
    BondStatus,
    wait_for_block_time,
    wait_for_fn,
    wait_for_new_blocks,
)
from web3 import AsyncWeb3
from web3._utils.transactions import fill_nonce, fill_transaction_defaults
from web3.types import RPCEndpoint

load_dotenv(Path(__file__).parent.parent / "scripts/.env")
Account.enable_unaudited_hdwallet_features()
MNEMONICS = {
    "validator": os.getenv("VALIDATOR1_MNEMONIC"),
    "validator2": os.getenv("VALIDATOR2_MNEMONIC"),
    "validator3": os.getenv("VALIDATOR3_MNEMONIC"),
    "community": os.getenv("COMMUNITY_MNEMONIC"),
    "signer1": os.getenv("SIGNER1_MNEMONIC"),
    "signer2": os.getenv("SIGNER2_MNEMONIC"),
    "reserve": os.getenv("RESERVE_MNEMONIC"),
}
ACCOUNTS = {
    name: Account.from_mnemonic(mnemonic) for name, mnemonic in MNEMONICS.items()
}
KEYS = {name: account.key for name, account in ACCOUNTS.items()}
ADDRS = {name: account.address for name, account in ACCOUNTS.items()}

DEFAULT_DENOM = os.getenv("EVM_DENOM", "amantra")
DEFAULT_EXTENDED_DENOM = os.getenv("EVM_EXTENDED_DENOM", "amantra")
CHAIN_ID = os.getenv("CHAIN_ID", "mantra-canary-net-1")
EVM_CHAIN_ID = int(os.getenv("EVM_CHAIN_ID", 7888))
# the default initial base fee used by integration tests
DEFAULT_GAS_AMT = float(os.getenv("DEFAULT_GAS_AMT", 40000000000))
DEFAULT_GAS_PRICE = f"{DEFAULT_GAS_AMT}{DEFAULT_DENOM}"
DEFAULT_GAS = 200000
WEI_PER_ETH = 10**18  # 10^18 wei == 1 ether
WEI_PER_DENOM = int(os.getenv("WEI_PER_DENOM", 1))  # 1 wei == 1 amantra
# without the app-side mempool, json-rpc serves queries but refuses submission
MEMPOOL_DISABLED = "EVM mempool is disabled"
ADDRESS_PREFIX = os.getenv("ADDRESS_PREFIX", "mantra")
CMD = os.getenv("CMD", "mantrachaind")


WETH_SALT = 999
WETH_ADDRESS = create2_address(get_initcode(WETH9_ARTIFACT), WETH_SALT)
WOM = to_checksum_address("0x4200000000000000000000000000000000000006")

MockERC20_ARTIFACT = json.loads(
    Path(__file__).parent.joinpath("contracts/contracts/MockERC20.json").read_text()
)


class AsyncContract:
    def __init__(self, name, key=KEYS["community"]):
        self.acct = Account.from_key(key)
        self.name = name
        self.contract = None
        self.address = None
        self.w3 = None

    async def deploy(self, w3: AsyncWeb3, args=()):
        if self.contract:
            return self.address
        self.w3 = w3
        res = build_contract(self.name)
        tx = await create_contract_transaction(w3, res, args, key=self.acct.key)
        receipt = await send_transaction_async(w3, self.acct, **tx)
        self.contract = ContractAsync(res["abi"])
        self.address = receipt.contractAddress
        return self.address

    def _check_deployed(self):
        if not self.contract:
            raise ValueError("Contract not deployed yet")


class AsyncGreeter(AsyncContract):
    def __init__(self, key=KEYS["community"]):
        super().__init__("Greeter", key)

    async def greet(self, block_identifier=None):
        self._check_deployed()
        return await self.contract.fns.greet().call(
            self.w3, to=self.address, block_identifier=block_identifier
        )

    async def set_greeting(self, message: str):
        self._check_deployed()
        return await self.contract.fns.setGreeting(message).transact(
            self.w3, self.acct, to=self.address
        )


class AsyncTestRevert(AsyncContract):
    def __init__(self, key=KEYS["community"]):
        super().__init__("TestRevert", key)

    async def transfer(self, value):
        self._check_deployed()
        return await self.contract.fns.transfer(value).transact(
            self.w3,
            self.acct,
            to=self.address,
            gas=100000,  # skip estimateGas error
        )


class Contract:
    def __init__(self, name, private_key=KEYS["community"], chain_id=EVM_CHAIN_ID):
        self.chain_id = chain_id
        self.account = Account.from_key(private_key)
        self.owner = self.account.address
        self.private_key = private_key
        res = build_contract(name)
        self.bytecode = res["bytecode"]
        self.code = res["code"]
        self.abi = res["abi"]
        self.contract = None
        self.receipt = None
        self.w3 = None

    def deploy(self, w3, exp_gas_used=None):
        "Deploy contract on `w3` and return the receipt; a redeploy is a no-op."
        if self.contract is not None:
            return self.receipt
        self.w3 = w3
        contract = self.w3.eth.contract(abi=self.abi, bytecode=self.bytecode)
        transaction = contract.constructor().build_transaction(
            {"chainId": self.chain_id, "from": self.owner}
        )
        receipt = send_transaction(self.w3, transaction, self.private_key)
        if exp_gas_used is not None:
            assert (
                exp_gas_used == receipt.gasUsed
            ), f"exp {exp_gas_used}, got {receipt.gasUsed}"
        self.contract = self.w3.eth.contract(
            address=receipt.contractAddress, abi=self.abi
        )
        self.receipt = receipt
        return receipt


class Greeter(Contract):
    "Greeter contract."

    def transfer(self, string):
        "Call contract on `w3` and return the receipt."
        transaction = self.contract.functions.setGreeting(string).build_transaction(
            {
                "chainId": self.chain_id,
                "from": self.owner,
            }
        )
        receipt = send_transaction(self.w3, transaction, self.private_key)
        assert string == self.contract.functions.greet().call()
        return receipt


def find_log_event_attrs(events, ev_type, cond=None):
    for ev in events:
        if ev["type"] == ev_type:
            attrs = {attr["key"]: attr["value"] for attr in ev["attributes"]}
            if cond is None or cond(attrs):
                return attrs
    return None


def find_duplicate(attributes):
    res = set()
    key = attributes[0]["key"]
    for attribute in attributes:
        if attribute["key"] == key:
            value0 = attribute["value"]
        elif attribute["key"] == "amount":
            amount = attribute["value"]
            value_pair = f"{value0}:{amount}"
            if value_pair in res:
                return value_pair
            res.add(value_pair)
    return None


def sign_transaction(w3, tx, key=KEYS["community"]):
    "fill default fields and sign"
    acct = Account.from_key(key)
    tx["from"] = acct.address
    tx = fill_transaction_defaults(w3, tx)
    tx = fill_nonce(w3, tx)
    return acct.sign_transaction(tx)


def send_raw_transactions(w3, raw_transactions):
    with ThreadPoolExecutor(len(raw_transactions)) as executor:
        return set(executor.map(w3.eth.send_raw_transaction, raw_transactions))


# cosmos/evm's go-ethereum txpool can hold a tx at the account's next nonce that
# eth_getTransactionCount("pending") ignores, a resend then collides there and is
# rejected as "replacement transaction underpriced", so bump the fees to evict it.
REPLACEMENT_ERRORS = ("underpriced", "already known")
FEE_FIELDS = ("maxFeePerGas", "maxPriorityFeePerGas", "gasPrice")
# a replacement must beat the incumbent on every fee field by >= 10%, so bump off
# the incumbent's fees, not our own; 2x clears the bar with room to spare
FEE_BUMP = 2
# a tx the node strands in its local pool stays unmined for tens of minutes;
# past this wait, evict-replace it at the same nonce
STALL_TIMEOUT = 30


def _parked_fee_fields(res, nonce):
    for pool in ("pending", "queued"):
        parked = (res.get(pool) or {}).get(str(nonce))
        if parked:
            return {
                f: int(parked[f], 16) for f in FEE_FIELDS if parked.get(f) is not None
            }
    return {}


def parked_tx_fees(w3, sender, nonce):
    "Fees of the tx occupying `nonce` in `sender`'s txpool (pending or queued)."
    try:
        res = w3.manager.request_blocking(
            RPCEndpoint("txpool_contentFrom"), [to_checksum_address(sender)]
        )
    except Exception:
        return {}
    return _parked_fee_fields(res, nonce)


async def parked_tx_fees_async(w3, sender, nonce):
    "Async twin of parked_tx_fees."
    try:
        res = await w3.manager.coro_request(
            RPCEndpoint("txpool_contentFrom"), [to_checksum_address(sender)]
        )
    except Exception:
        return {}
    return _parked_fee_fields(res, nonce)


def bump_fees(tx, parked):
    """Raise tx's fees above the incumbent parked at its nonce."""
    if not any(f in tx for f in FEE_FIELDS):
        # adopt the incumbent's own fee fields so the bump has something to beat
        if "maxFeePerGas" in parked:
            tx["maxFeePerGas"] = parked["maxFeePerGas"]
            tx["maxPriorityFeePerGas"] = parked.get("maxPriorityFeePerGas", 0)
        elif "gasPrice" in parked:
            tx["gasPrice"] = parked["gasPrice"]
    for fee in FEE_FIELDS:
        if fee in tx:
            tx[fee] = max(tx[fee], parked.get(fee, 0)) * FEE_BUMP


def send_transaction(w3, tx, key=KEYS["community"], check=True, retries=6):
    acct = Account.from_key(key)
    tx = fill_transaction_defaults(w3, {**tx, "from": acct.address})
    for attempt in range(retries):
        sent = fill_nonce(w3, tx)  # re-read nonce each attempt
        signed = acct.sign_transaction(sent)
        try:
            txhash = w3.eth.send_raw_transaction(signed.raw_transaction)
        except web3.exceptions.Web3RPCError as e:
            if attempt == retries - 1 or not any(
                s in str(e).lower() for s in REPLACEMENT_ERRORS
            ):
                raise
            bump_fees(tx, parked_tx_fees(w3, acct.address, sent["nonce"]))
            continue
        if not check:
            return txhash
        try:
            return w3.eth.wait_for_transaction_receipt(txhash, timeout=STALL_TIMEOUT)
        except web3.exceptions.TimeExhausted:
            if attempt == retries - 1:
                raise
            try:
                return w3.eth.get_transaction_receipt(txhash)  # mined at the buzzer?
            except web3.exceptions.TransactionNotFound:
                pass
            # stranded in the node's local pool: evict-replace at the same nonce
            bump_fees(tx, parked_tx_fees(w3, acct.address, sent["nonce"]))


async def _bump_off_parked_async(w3, account, tx):
    sender = account.address if isinstance(account, BaseAccount) else account
    nonce = tx.get("nonce")
    if nonce is None:
        nonce = await w3.eth.get_transaction_count(sender)
    bump_fees(tx, await parked_tx_fees_async(w3, sender, nonce))


async def send_transaction_async(w3, account, check=True, retries=6, **tx):
    """eth_contract's send_transaction plus the eviction retries of the sync one:
    on a send collision or a receipt stall, bump fees past the parked tx and resend.
    """
    for attempt in range(retries):
        try:
            return await _send_transaction_async(w3, account, check=check, **tx)
        except web3.exceptions.Web3RPCError as e:
            if attempt == retries - 1 or not any(
                s in str(e).lower() for s in REPLACEMENT_ERRORS
            ):
                raise
            await _bump_off_parked_async(w3, account, tx)
        except web3.exceptions.TimeExhausted as e:
            if attempt == retries - 1:
                raise
            # the library's wait timed out, its exception carries the tx hash
            match = re.search(r"0x[0-9a-fA-F]{64}", str(e))
            if match:
                try:
                    receipt = await w3.eth.get_transaction_receipt(match.group(0))
                    if check:
                        assert receipt["status"] == 1, receipt
                    return receipt  # mined at the buzzer
                except web3.exceptions.TransactionNotFound:
                    pass
            await _bump_off_parked_async(w3, account, tx)


async def wait_for_promoted_tx(w3, account, txhash, tx=None, rescue_after=30):
    """Receipt of a formerly nonce-gapped tx, evicting it if the node strands it.

    The node may never rebroadcast a tx promoted out of its queue, and identical
    bytes are rejected as "already known", so the rescue is a fee-bumped
    replacement of the same call under a new hash; if the pool dropped the tx
    outright, `tx` supplies the call to re-issue at a fresh nonce.
    """
    try:
        return await w3.eth.wait_for_transaction_receipt(txhash, timeout=rescue_after)
    except web3.exceptions.TimeExhausted:
        pass
    try:
        parked = await w3.eth.get_transaction(txhash)
        rescue = {
            "to": parked["to"],
            "value": parked["value"],
            "gas": parked["gas"],
            "nonce": parked["nonce"],
        }
    except web3.exceptions.TransactionNotFound:
        # dropped from the pool entirely; nonce and fees are stale, the call is not
        rescue = {k: v for k, v in (tx or {}).items() if k not in FEE_FIELDS}
        rescue.pop("nonce", None)
        if not rescue:
            raise
    return await send_transaction_async(w3, account, **rescue)


def send_txs(w3, cli, to, keys, params):
    tx = {"to": to, "value": 10000} | params
    # use different sender accounts to be able be send concurrently
    raw_transactions = [sign_transaction(w3, tx, k).raw_transaction for k in keys]

    # wait block update
    block_num_0 = wait_for_new_blocks(cli, 1, sleep=0.1)
    print(f"block number start: {block_num_0}")

    # send transactions
    sended_hash_set = send_raw_transactions(w3, raw_transactions)
    return block_num_0, sended_hash_set


# Global cache for built contracts
CONTRACTS = {}


def build_contract_solcx(name, dir="contracts"):
    source = (Path(__file__).parent / f"contracts/{dir}/{name}.sol").read_text()
    input_json = {
        "language": "Solidity",
        "sources": {"<stdin>": {"content": source}},
        "settings": {
            "outputSelection": {
                "*": {
                    "*": [
                        "abi",
                        "evm.bytecode",
                        "evm.deployedBytecode",
                        "evm.methodIdentifiers",
                    ]
                }
            },
            "optimizer": {"enabled": True, "runs": 200},
            "evmVersion": "istanbul",
        },
    }
    output = solcx.compile_standard(
        input_json, solc_version="0.8.0", solc_binary="solc"
    )
    output = output["contracts"]["<stdin>"]

    # collapse "evm" field for easier access
    for name in output:
        contract = output[name]
        contract.update(contract.pop("evm"))

    return output


def selectors(artifact) -> list[bytes]:
    return [HexBytes(sel) for sel in artifact["methodIdentifiers"].values()]


def build_contract(
    name, dir="contracts", contract=None, optimize_runs=100000, via_ir=True
) -> dict:
    contract = contract or name
    if contract in CONTRACTS:
        return CONTRACTS[contract]

    base_dir = Path(__file__).resolve().parent
    contracts_dir = base_dir / "contracts"
    build_dir = base_dir / "build"
    sol_path = contracts_dir / dir / f"{name}.sol"
    cmd = [
        "solc",
        "--abi",
        "--bin",
        "--bin-runtime",
        str(sol_path),
        "-o",
        str(build_dir),
        "--overwrite",
        "--optimize",
        "--optimize-runs",
        str(optimize_runs),
    ]
    if via_ir:
        cmd.append("--via-ir")
    cmd += [
        "--metadata-hash",
        "none",
        "--no-cbor-metadata",
        "--base-path",
        str(contracts_dir),
        *(contracts_dir / "remappings.txt").read_text().split(),
    ]
    print(*cmd)

    build_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(cmd, check=True, cwd=base_dir)

    bytecode = (build_dir / f"{contract}.bin").read_text().strip()
    code = (build_dir / f"{contract}.bin-runtime").read_text().strip()
    result = {
        "abi": json.loads((build_dir / f"{contract}.abi").read_text()),
        "bytecode": f"0x{bytecode}",
        "code": f"0x{code}",
    }
    CONTRACTS[contract] = result
    return result


async def build_and_deploy_contract_async(
    w3: AsyncWeb3,
    name,
    args=(),
    key=KEYS["community"],
    dir="contracts",
    contract=None,
    optimize_runs=100000,
    via_ir=True,
):
    res = build_contract(
        name, dir=dir, contract=contract, optimize_runs=optimize_runs, via_ir=via_ir
    )
    tx = await create_contract_transaction(w3, res, args, key, dir=dir)
    txreceipt = await send_transaction_async(w3, Account.from_key(key), **tx)
    return w3.eth.contract(address=txreceipt.contractAddress, abi=res["abi"])


def create_contract_transaction(
    w3, name_or_res, args=(), key=KEYS["community"], dir="contracts"
):
    acct = Account.from_key(key)
    if isinstance(name_or_res, str):
        res = build_contract(name_or_res, dir=dir)
    else:
        res = name_or_res
    contract = w3.eth.contract(abi=res["abi"], bytecode=res["bytecode"])
    return contract.constructor(*args).build_transaction({"from": acct.address})


def eth_to_bech32(addr, prefix=ADDRESS_PREFIX):
    bz = bech32.convertbits(HexBytes(addr), 8, 5)
    return bech32.bech32_encode(prefix, bz)


def decode_bech32(addr):
    "Unpadded, so a 32-byte (contract) address decodes to 32 bytes."
    _, bz = bech32.bech32_decode(addr)
    return HexBytes(bytes(bech32.convertbits(bz, 5, 8, False)))


def bech32_to_eth(addr):
    return to_checksum_address(decode_bech32(addr).hex())


def hash_func(address_type_bytes, key):
    "ADR-028 derivation step: sha256(sha256(type) || key)."
    th = hashlib.sha256(address_type_bytes).digest()
    return hashlib.sha256(th + key).digest()


def module_address(name, *derivation_keys, prefix=ADDRESS_PREFIX):
    m_key = name.encode()
    if not derivation_keys:
        address_bytes = hashlib.sha256(m_key).digest()[:20]
    else:
        addr = hash_func(b"module", m_key + b"\x00" + derivation_keys[0])
        for k in derivation_keys[1:]:
            addr = hash_func(addr, k)
        address_bytes = addr[:20]
    return eth_to_bech32(address_bytes, prefix=prefix)


def generate_isolated_address(channel_id, sender):
    name = "ibc-callbacks"
    return module_address(name, channel_id.encode(), sender.encode())


def resolve_address(cli, name):
    "Look `name` up in the keyring, falling back to treating it as an address."
    try:
        return cli.address(name, skip_create=True)
    except Exception as e:
        if "key not found" not in str(e):
            raise
        return name


def get_balance(cli, name):
    return cli.balance(resolve_address(cli, name))


def assert_balance(cli, w3, name, evm=False):
    addr = resolve_address(cli, name)
    balance = cli.balance(addr)
    wei = w3.eth.get_balance(bech32_to_eth(addr))
    assert balance == wei // WEI_PER_DENOM
    print(
        f"wei: {wei}, ether: {wei // WEI_PER_ETH}.",
    )
    return wei if evm else balance


def find_fee(rsp):
    "Fee amount of a tx response, stripped of its denom suffix."
    attrs = find_log_event_attrs(rsp["events"], "tx", lambda attrs: "fee" in attrs)
    return int("".join(takewhile(lambda s: s.isdigit() or s == ".", attrs["fee"])))


def assert_transfer(cli, addr_a, addr_b, amt=1, denom=DEFAULT_DENOM, **kwargs):
    balance_a = cli.balance(addr_a, denom=denom)
    balance_b = cli.balance(addr_b, denom=denom)
    rsp = cli.transfer(addr_a, addr_b, f"{amt}{denom}", **kwargs)
    assert rsp["code"] == 0, rsp["raw_log"]
    fee = find_fee(rsp)
    assert cli.balance(addr_a, denom=denom) == balance_a - amt - fee
    assert cli.balance(addr_b, denom=denom) == balance_b + amt


def denom_to_erc20_address(denom):
    denom_hash = hashlib.sha256(denom.encode()).digest()
    return to_checksum_address("0x" + denom_hash[-20:].hex())


def escrow_address(port, channel, prefix=ADDRESS_PREFIX):
    escrow_addr_version = "ics20-1"
    pre_image = f"{escrow_addr_version}\x00{port}/{channel}"
    return eth_to_bech32(
        hashlib.sha256(pre_image.encode()).digest()[:20], prefix=prefix
    )


def ibc_denom_address(denom):
    if not denom.startswith("ibc/"):
        raise ValueError(f"coin {denom} does not have 'ibc/' prefix")
    if len(denom) < 5 or denom[4:].strip() == "":
        raise ValueError(f"coin {denom} is not a valid IBC voucher hash")
    hash_part = denom[4:]  # remove "ibc/" prefix
    hash_bytes = binascii.unhexlify(hash_part)
    return to_checksum_address("0x" + hash_bytes[-20:].hex())


def retry_on_seq_mismatch(fn, *args, max_retries=3, **kwargs):
    for _ in range(max_retries - 1):
        rsp = fn(*args, **kwargs)
        if rsp["code"] != 32 or "account sequence mismatch" not in rsp["raw_log"]:
            return rsp
    return fn(*args, **kwargs)


async def retry_on_nonce_mismatch(fn, *args, max_retries=3, **kwargs):
    for attempt in range(max_retries):
        try:
            return await fn(*args, **kwargs)
        except Exception as e:
            msg = str(e).lower()
            # "already known": the tx is already in the mempool; "already
            # reserved": a cosmos tx from the same address (e.g. the relayer's)
            # is, until the recheck after it commits. Give both longer.
            wait = "already known" in msg or "already reserved" in msg
            nonce = "nonce" in msg and ("lower" in msg or "invalid" in msg)
            if not (wait or nonce) or attempt == max_retries - 1:
                raise
            await asyncio.sleep(2.0 if wait else 1.0)


async def call_with_retry_async(fn, expect_error=False, max_retries=3, retry_delay=0.1):
    for attempt in range(1, max_retries + 1):
        try:
            await fn()
            if expect_error:
                print(f"no error but query succeeded on attempt {attempt}")
                return False
            print(f"query successful on attempt {attempt}")
            return True
        except web3.exceptions.Web3RPCError as e:
            error_str = str(e)
            if "Error while dialing" in error_str or "connection refused" in error_str:
                if expect_error:
                    return True
                if attempt == max_retries:
                    print(f"failed after {max_retries} attempts")
                    return False
                await asyncio.sleep(retry_delay)
            else:
                raise
    return False


def assert_create_tokenfactory_denom(cli, subdenom, **kwargs):
    # check create tokenfactory denom
    rsp = retry_on_seq_mismatch(cli.create_tokenfactory_denom, subdenom, **kwargs)
    assert rsp["code"] == 0, rsp["raw_log"]
    event = find_log_event_attrs(
        rsp["events"], "create_denom", lambda attrs: "creator" in attrs
    )
    sender = kwargs.get("_from")
    rsp = cli.query_tokenfactory_denoms(sender)
    denom = f"factory/{sender}/{subdenom}"
    assert denom in rsp.get("denoms"), rsp
    erc20_address = denom_to_erc20_address(denom)
    expected = {
        "creator": sender,
        "new_token_denom": denom,
        "new_token_eth_addr": erc20_address,
    }
    assert expected.items() <= event.items()
    assert cli.query_erc20_token_pair(denom) == {
        "erc20_address": erc20_address,
        "denom": denom,
        "enabled": True,
        "contract_owner": "OWNER_MODULE",
    }
    meta = {
        "denom_units": [{"denom": denom}],
        "base": denom,
        "name": denom,
        "display": denom,
        "symbol": denom,
    }
    assert meta.items() <= cli.query_bank_denom_metadata(denom).items()
    rsp = cli.query_denom_authority_metadata(denom, _from=sender).get("Admin")
    assert rsp == sender, rsp
    return denom


def assert_mint_tokenfactory_denom(cli, denom, amt, **kwargs):
    # check mint tokenfactory denom
    sender = kwargs.get("_from")
    balance = cli.balance(sender, denom)
    coin = f"{amt}{denom}"
    rsp = retry_on_seq_mismatch(cli.mint_tokenfactory_denom, coin, **kwargs)
    assert rsp["code"] == 0, rsp["raw_log"]
    event = find_log_event_attrs(
        rsp["events"], "tf_mint", lambda attrs: "mint_to_address" in attrs
    )
    assert {"mint_to_address": sender, "amount": coin}.items() <= event.items()
    current = cli.balance(sender, denom)
    assert current == balance + amt
    return current


def assert_transfer_tokenfactory_denom(cli, denom, receiver, amt, **kwargs):
    # check transfer tokenfactory denom
    sender = kwargs.get("_from")
    balance = cli.balance(sender, denom)
    rsp = cli.transfer(sender, receiver, f"{amt}{denom}", **kwargs)
    assert rsp["code"] == 0, rsp["raw_log"]
    current = cli.balance(sender, denom)
    assert current == balance - amt
    return current


def assert_burn_tokenfactory_denom(cli, denom, amt, **kwargs):
    # check burn tokenfactory denom
    sender = kwargs.get("_from")
    balance = cli.balance(sender, denom)
    coin = f"{amt}{denom}"
    rsp = cli.burn_tokenfactory_denom(coin, **kwargs)
    assert rsp["code"] == 0, rsp["raw_log"]
    event = find_log_event_attrs(
        rsp["events"], "tf_burn", lambda attrs: "burn_from_address" in attrs
    )
    expected = {
        "burn_from_address": sender,
        "amount": coin,
    }
    assert expected.items() <= event.items()
    current = cli.balance(sender, denom)
    assert current == balance - amt
    return current


def assert_set_tokenfactory_denom(cli, tmp_path, denom, **kwargs):
    sender = kwargs.get("_from")
    name = "Dubai"
    symbol = "DLD"
    meta = {
        "description": name,
        "denom_units": [{"denom": denom}, {"denom": symbol, "exponent": 6}],
        "base": denom,
        "display": symbol,
        "name": name,
        "symbol": symbol,
    }
    file_meta = Path(tmp_path) / "meta.json"
    file_meta.write_text(json.dumps(meta))
    rsp = cli.set_tokenfactory_denom(file_meta, **kwargs)
    assert rsp["code"] == 0, rsp["raw_log"]
    assert cli.query_bank_denom_metadata(denom) == meta
    rsp = cli.query_denom_authority_metadata(denom).get("Admin")
    assert rsp == sender, rsp


def transfer_via_cosmos(cli, from_addr, to_addr, amount):
    tx = cli.transfer(
        from_addr, to_addr, f"{amount}{DEFAULT_DENOM}", generate_only=True
    )
    tx_json = cli.sign_tx_json(tx, from_addr)
    rsp = cli.broadcast_tx_json(tx_json, home=cli.data_dir)
    assert rsp["code"] == 0, rsp["raw_log"]
    return find_fee(rsp)


def build_batch_tx(w3, cli, txs, key=KEYS["community"]):
    "return cosmos batch tx and eth tx hashes"
    signed_txs = [sign_transaction(w3, tx, key) for tx in txs]
    tmp_txs = [
        cli.build_evm_tx(f"0x{s.raw_transaction.hex()}", chain_id=EVM_CHAIN_ID)
        for s in signed_txs
    ]

    msgs = [tx["body"]["messages"][0] for tx in tmp_txs]
    # a zero-fee chain (feemarket no_base_fee=true) yields an empty fee.amount
    fee = sum(
        int(amt[0]["amount"]) if (amt := tx["auth_info"]["fee"]["amount"]) else 0
        for tx in tmp_txs
    )
    gas_limit = sum(int(tx["auth_info"]["fee"]["gas_limit"]) for tx in tmp_txs)

    tx_hashes = [signed.hash for signed in signed_txs]

    # build batch cosmos tx
    return {
        "body": {
            "messages": msgs,
            "memo": "",
            "timeout_height": "0",
            "extension_options": [
                {"@type": "/cosmos.evm.vm.v1.ExtensionOptionsEthereumTx"}
            ],
            "non_critical_extension_options": [],
        },
        "auth_info": {
            "signer_infos": [],
            "fee": {
                # zero fee must serialize as an empty list (a 0-coin is invalid)
                "amount": (
                    [{"denom": DEFAULT_EXTENDED_DENOM, "amount": str(fee)}]
                    if fee
                    else []
                ),
                "gas_limit": str(gas_limit),
                "payer": "",
                "granter": "",
            },
        },
        "signatures": [],
    }, tx_hashes


def approve_proposal(n, events, **kwargs):
    cli = n.cosmos_cli()
    # get proposal_id
    ev = find_log_event_attrs(
        events, "submit_proposal", lambda attrs: "proposal_id" in attrs
    )
    proposal_id = ev["proposal_id"]
    voters = []
    for i, node in enumerate(n.config["validators"]):
        # skip fullnodes
        if "staked" not in node:
            continue
        account_name = node.get("name", "validator")
        # waiting for each vote to commit can outlast the voting period
        rsp = n.cosmos_cli(i).gov_vote(
            account_name,
            proposal_id,
            "yes",
            event_query_tx=False,
            **kwargs,
        )
        assert rsp["code"] == 0, rsp["raw_log"]
        voters.append(n.cosmos_cli(i).address(account_name, bech="val"))
    # not the whole bonded pool: a validator that joined later doesn't vote
    yes = sum(
        int(v["tokens"])
        for v in map(cli.validator, voters)
        if v["status"] == "BOND_STATUS_BONDED"
    )
    wait_for_fn(
        "all validators to vote yes",
        lambda: int(cli.query_tally(proposal_id)["yes_count"]) == yes,
        interval=0.5,
    )
    proposal = cli.query_proposal(proposal_id)
    end = isoparse(proposal["voting_end_time"])
    print(f"wait for proposal to be activated after {end}")
    height_bf = cli.block_height()
    wait_for_block_time(cli, end, sleep=0.01)
    height_af = cli.block_height()
    proposal = cli.query_proposal(proposal_id)
    assert proposal["status"] == "PROPOSAL_STATUS_PASSED", proposal
    return [height_bf, height_af]


def submit_gov_proposal(mantra, tmp_path, messages, **kwargs):
    proposal = tmp_path / "proposal.json"
    proposal_src = {
        "title": "title",
        "summary": "summary",
        "deposit": f"1{DEFAULT_DENOM}",
        "messages": messages,
    }
    proposal.write_text(json.dumps(proposal_src))
    rsp = mantra.cosmos_cli().submit_gov_proposal(proposal, from_="community", **kwargs)
    assert rsp["code"] == 0, rsp["raw_log"]
    heights = approve_proposal(mantra, rsp["events"])
    print(f"check params have been updated now after {heights}")
    return heights


def update_consensus_params(mantra, tmp_path, params, **kwargs):
    "Pass a gov MsgUpdateParams for x/consensus, from params as queried."
    params = {k: v for k, v in params.items() if k != "version"}
    # the query returns the AuthorityParams as "authority", the msg calls it "auth"
    params["auth"] = params.pop("authority", None)
    msg = {
        "@type": "/cosmos.consensus.v1.MsgUpdateParams",
        "authority": module_address("gov"),
        **params,
    }
    return submit_gov_proposal(mantra, tmp_path, messages=[msg], **kwargs)


def create_periodic_vesting_acct(cli, tmp_path, coin, **kwargs):
    start_time = int(time.time())
    periods = tmp_path / "periods.json"
    src = {
        "start_time": start_time,
        "periods": [{"coins": coin, "length_seconds": 2592000}],
    }
    periods.write_text(json.dumps(src))
    name = f"periodic_vesting{start_time}"
    addr = cli.create_account(name)["address"]
    rsp = cli.create_periodic_vesting_account(addr, periods, **kwargs)
    assert rsp["code"] == 0, rsp["raw_log"]
    return addr


def find_grant(cli, granter, grantee, auth_type):
    "The value of the granter->grantee authorization of `auth_type`."
    return next(
        g["authorization"]["value"]
        for g in cli.query_grants(granter, grantee)
        if g["authorization"]["type"] == auth_type
    )


def send_grant_spend_limit(cli, granter, grantee):
    "Remaining spend limit of the granter->grantee send authorization."
    grant = find_grant(cli, granter, grantee, "/cosmos.bank.v1beta1.SendAuthorization")
    return int(grant["spend_limit"][0]["amount"])


def assert_grant_authorizations(cli, granter, grantee, spend_limit):
    "Grant delegate (first validator only) and send authorizations, returning val_ops."
    max_tokens = 10
    val_ops = [v["operator_address"] for v in cli.validators()[:2]]
    rsp = cli.grant_authorization(
        grantee,
        "delegate",
        from_=granter,
        spend_limit=f"{max_tokens}{DEFAULT_DENOM}",
        allow_list=[val_ops[0]],
        deny_validators=val_ops[1],
    )
    assert rsp["code"] == 0, rsp["raw_log"]
    stake_grant = find_grant(
        cli, granter, grantee, "/cosmos.staking.v1beta1.StakeAuthorization"
    )
    assert stake_grant["max_tokens"]["amount"] == str(max_tokens)

    rsp = cli.grant_authorization(
        grantee, "send", from_=granter, spend_limit=f"{spend_limit}{DEFAULT_DENOM}"
    )
    assert rsp["code"] == 0, rsp["raw_log"]
    assert send_grant_spend_limit(cli, granter, grantee) == spend_limit
    return val_ops


def derive_new_account(n=1, mnemonic="SIGNER1_MNEMONIC"):
    # derive a new address
    account_path = f"m/44'/60'/0'/0/{n}"
    return Account.from_mnemonic(os.getenv(mnemonic), account_path=account_path)


def derive_random_account():
    return derive_new_account(secrets.randbelow(10000) + 1)


def edit_ini_sections(chain_id, ini_path, callback):
    ini = configparser.RawConfigParser()
    ini.read(ini_path)
    reg = re.compile(rf"^program:{chain_id}-node(\d+)")
    for section in ini.sections():
        m = reg.match(section)
        if m:
            i = m.group(1)
            old = ini[section]
            ini[section].update(callback(i, old))
    with ini_path.open("w") as fp:
        ini.write(fp)


def adjust_base_fee(parent_fee, gas_limit, gas_used, params):
    "spec: https://eips.ethereum.org/EIPS/eip-1559#specification"
    params = {k: float(v) for k, v in params.items()}
    change_denominator = params.get("base_fee_change_denominator", 8)
    elasticity_multiplier = params.get("elasticity_multiplier", 2)
    gas_target = gas_limit // elasticity_multiplier
    if gas_used == gas_target:
        return parent_fee
    delta = parent_fee * abs(gas_target - gas_used) // gas_target // change_denominator
    # https://github.com/cosmos/evm/blob/0e511d32206b1ac709a0eb0ddb1aa21d29e833b8/x/feemarket/keeper/eip1559.go#L93
    if gas_target > gas_used:
        min_gas_price = float(params.get("min_gas_price", 0)) * WEI_PER_DENOM
        return max(parent_fee - delta, min_gas_price)
    else:
        return parent_fee + max(delta, 1)


def intrinsic_gas(data):
    "Gas of a call before execution: 21000 plus 4 per zero and 16 per other byte."
    zeros = data.count(0)
    return 21000 + 4 * zeros + 16 * (len(data) - zeros)


def assert_duplicate(rpc, height):
    res = requests.get(f"{rpc}/block_results?height={height}").json().get("result")
    res = next((tx for tx in res.get("txs_results") if tx["code"] == 0), None)
    values = set()
    for event in res.get("events", []):
        if event["type"] != "transfer":
            continue
        ev = json.dumps(event)
        assert ev not in values, f"dup event find: {ev}"
        values.add(ev)


def fund_acc(w3, acc, fund=4_000_000_000_000_000_000):
    addr = acc.address
    bal = w3.eth.get_balance(addr, "latest")
    if bal < fund:
        tx = {"to": addr, "value": fund - bal, "gasPrice": w3.eth.gas_price}
        send_transaction(w3, tx)
        assert w3.eth.get_balance(addr, "latest") == fund


def setup_multisig(
    cli,
    signer1_name,
    signer2_name,
    multisig_name,
    denom=DEFAULT_DENOM,
    gas_prices=None,
    fund_amt=9_000_000_000_000_000,
):
    """Create a 2-of-2 multisig from the given signer keys and fund it."""
    cli.make_multisig(multisig_name, signer1_name, signer2_name)
    multi_addr = cli.address(multisig_name)
    extra = {"gas_prices": gas_prices} if gas_prices else {}
    amt = fund_amt // WEI_PER_DENOM
    rsp = cli.transfer(cli.address(signer1_name), multi_addr, f"{amt}{denom}", **extra)
    assert rsp["code"] == 0, rsp["raw_log"]
    acc = cli.account(multi_addr)
    res = cli.account_by_num(acc["account"]["value"]["account_number"])
    assert res["account_address"] == multi_addr
    return multi_addr


def multisig_sign_and_broadcast(
    cli,
    tmp_path,
    unsigned_tx,
    multisig_name,
    multi_addr,
    signer1_name,
    signer2_name,
):
    m_txt = tmp_path / "m.json"
    p1_txt = tmp_path / "p1.json"
    p2_txt = tmp_path / "p2.json"
    tx_txt = tmp_path / "tx.json"
    m_txt.write_text(json.dumps(unsigned_tx))
    signature1 = cli.sign_multisig_tx(m_txt, multi_addr, signer1_name)
    p1_txt.write_text(json.dumps(signature1))
    signature2 = cli.sign_multisig_tx(m_txt, multi_addr, signer2_name)
    p2_txt.write_text(json.dumps(signature2))
    final_multi_tx = cli.combine_multisig_tx(m_txt, multisig_name, p1_txt, p2_txt)
    tx_txt.write_text(json.dumps(final_multi_tx))
    rsp = cli.broadcast_tx(tx_txt)
    assert rsp["code"] == 0, rsp["raw_log"]
    return rsp


def do_multisig(cli, tmp_path, signer1_name, signer2_name, multisig_name):
    multi_addr = setup_multisig(cli, signer1_name, signer2_name, multisig_name)
    unsigned = cli.transfer(
        multi_addr, cli.address(signer2_name), f"1{DEFAULT_DENOM}", generate_only=True
    )
    multisig_sign_and_broadcast(
        cli,
        tmp_path,
        unsigned,
        multisig_name,
        multi_addr,
        signer1_name,
        signer2_name,
    )
    assert cli.account(multi_addr)["account"]["value"]["address"] == multi_addr


def decode_base64(raw):
    try:
        return base64.b64decode(raw.encode()).decode()
    except Exception:
        return raw


def parse_events_rpc(events):
    result = defaultdict(dict)
    for ev in events:
        for attr in ev["attributes"]:
            if attr["key"] is None:
                continue
            key = decode_base64(attr["key"])
            if attr["value"] is not None:
                value = decode_base64(attr["value"])
            else:
                value = None
            result[ev["type"]][key] = value
    return result


async def assert_create_erc20_denom(w3, signer):
    await ensure_create2_deployed(w3, signer)
    await ensure_deployed_by_create2(
        w3, signer, get_initcode(WETH9_ARTIFACT), salt=WETH_SALT
    )
    assert (await ERC20.fns.decimals().call(w3, to=WETH_ADDRESS)) == 18
    total_bf = await ERC20.fns.totalSupply().call(w3, to=WETH_ADDRESS)
    balance_bf = await ERC20.fns.balanceOf(signer).call(w3, to=WETH_ADDRESS)
    assert total_bf == balance_bf

    weth = WETH(to=WETH_ADDRESS)
    erc20_denom = f"erc20:{WETH_ADDRESS}"
    deposit_amt = 100
    res = await weth.fns.deposit().transact(w3, signer, value=deposit_amt)
    assert res.status == 1
    total = await ERC20.fns.totalSupply().call(w3, to=WETH_ADDRESS)
    balance = await ERC20.fns.balanceOf(signer).call(w3, to=WETH_ADDRESS)
    assert total == balance
    assert (total - total_bf) == (balance - balance_bf) == deposit_amt
    return erc20_denom, total


async def assert_weth_flow(w3, weth_addr, owner, account):
    weth = WETH(to=weth_addr)
    before = await balance_of(w3, ZERO_ADDRESS, owner)
    weth_before = await balance_of(w3, weth_addr, owner)
    receipt = await weth.fns.deposit().transact(w3, account, value=1000)
    fee = receipt["effectiveGasPrice"] * receipt["gasUsed"]
    assert await balance_of(w3, weth_addr, owner) == weth_before + 1000
    receipt = await weth.fns.withdraw(1000).transact(w3, account)
    fee += receipt["effectiveGasPrice"] * receipt["gasUsed"]
    assert await balance_of(w3, weth_addr, owner) == weth_before
    assert await balance_of(w3, ZERO_ADDRESS, owner) == before - fee
    assert await weth.fns.decimals().call(w3) == 18
    assert await weth.fns.symbol().call(w3) == "WETH"
    assert await weth.fns.name().call(w3) == "Wrapped Ether"


def address_to_bytes32(addr) -> HexBytes:
    return HexBytes(addr).rjust(32, b"\x00")


def assert_erc20_transfer_log(w3, receipt, erc20_address, sender, receiver, amt):
    "Single Transfer log in the receipt and block bloom; returns the log."
    assert len(receipt.logs) == 1
    expect_log = {
        "address": erc20_address,
        "topics": [
            ERC20.events.Transfer.topic,
            address_to_bytes32(sender),
            address_to_bytes32(receiver),
        ],
        "data": HexBytes(amt.to_bytes(32, "big")),
        "transactionIndex": 0,
        "logIndex": 0,
        "removed": False,
    }
    assert expect_log.items() <= receipt.logs[0].items()
    block = w3.eth.get_block(receipt.blockNumber)
    bloom = BloomFilter(big_endian_to_int(block.logsBloom))
    assert HexBytes(erc20_address) in bloom
    for topic in expect_log["topics"]:
        assert topic in bloom
    return expect_log


# verify Approval event with expected owner, spender, and allowance
def assert_approval_log(receipt, owner, spender, expected):
    approval_topic = HexBytes(ERC20.events.Approval.topic.hex())
    approval_logs = [
        log for log in receipt["logs"] if log["topics"][0] == approval_topic
    ]
    assert len(approval_logs) == 1, f"got {len(approval_logs)}"
    approval_log = approval_logs[0]
    assert approval_log["topics"][1] == address_to_bytes32(owner), "owner mismatch"
    assert approval_log["topics"][2] == address_to_bytes32(spender), "spender mismatch"
    actual = int.from_bytes(approval_log["data"], "big")
    assert (
        actual == expected
    ), f"Approval allowance mismatch: expected {expected}, got {actual}"


async def assert_tf_flow(w3, receiver, signer1, signer2, tf_erc20_addr):
    # signer1 transfer 5tf_erc20 to receiver
    transfer_amt = 5
    signer1_balance_bf = await ERC20.fns.balanceOf(signer1).call(w3, to=tf_erc20_addr)
    signer2_balance_bf = await ERC20.fns.balanceOf(signer2).call(w3, to=tf_erc20_addr)
    receiver_balance_bf = await ERC20.fns.balanceOf(receiver).call(w3, to=tf_erc20_addr)
    assert signer1_balance_bf >= transfer_amt

    await retry_on_nonce_mismatch(
        ERC20.fns.transfer(receiver, transfer_amt).transact,
        w3,
        signer1,
        to=tf_erc20_addr,
        gasPrice=(await w3.eth.gas_price),
    )
    signer1_balance = await ERC20.fns.balanceOf(signer1).call(w3, to=tf_erc20_addr)
    assert signer1_balance == signer1_balance_bf - transfer_amt
    signer1_balance_bf = signer1_balance

    receiver_balance = await ERC20.fns.balanceOf(receiver).call(w3, to=tf_erc20_addr)
    assert receiver_balance == receiver_balance_bf + transfer_amt
    receiver_balance_bf = receiver_balance

    # signer1 approve 2tf_erc20 to signer2
    approve_amt = 2
    assert signer1_balance_bf >= approve_amt

    res = await retry_on_nonce_mismatch(
        ERC20.fns.approve(signer2, approve_amt).transact,
        w3,
        signer1,
        to=tf_erc20_addr,
        gasPrice=await w3.eth.gas_price,
    )
    assert_approval_log(res, signer1, signer2, approve_amt)
    await asyncio.sleep(0.5)

    allowance = await ERC20.fns.allowance(signer1, signer2).call(w3, to=tf_erc20_addr)
    assert allowance == approve_amt

    approve_amt1 = 1
    res = await retry_on_nonce_mismatch(
        ERC20.fns.transferFrom(signer1, receiver, approve_amt1).transact,
        w3,
        signer2,
        to=tf_erc20_addr,
        gasPrice=await w3.eth.gas_price,
    )
    transfer_logs = [
        log
        for log in res["logs"]
        if log["topics"][0] == HexBytes(ERC20.events.Transfer.topic.hex())
    ]
    assert len(transfer_logs) == 1
    assert_approval_log(res, signer1, signer2, approve_amt - approve_amt1)

    signer1_balance = await ERC20.fns.balanceOf(signer1).call(w3, to=tf_erc20_addr)
    assert signer1_balance == signer1_balance_bf - approve_amt1
    signer1_balance_bf = signer1_balance

    signer2_balance = await ERC20.fns.balanceOf(signer2).call(w3, to=tf_erc20_addr)
    assert signer2_balance == signer2_balance_bf
    receiver_balance = await ERC20.fns.balanceOf(receiver).call(w3, to=tf_erc20_addr)
    assert receiver_balance == receiver_balance_bf + approve_amt1
    receiver_balance_bf = receiver_balance


# the rates create_validator defaults to when the flags are left off
DEFAULT_COMMISSION_RATES = {
    "rate": "0.100000000000000000",
    "max_rate": "0.200000000000000000",
    "max_change_rate": "0.010000000000000000",
}


def assert_validator_bonded(cli, val_addr, staked, moniker):
    "A just-created validator is bonded, unjailed and on the default commission."
    val = cli.validator(val_addr)
    assert not val.get("jailed")
    assert val["status"] == BondStatus.BONDED.value
    assert val["tokens"] == str(staked)
    assert val["description"]["moniker"] == moniker
    assert val["commission"]["commission_rates"] == DEFAULT_COMMISSION_RATES
    return val


def api_url(chain, path):
    "The REST API url of path on chain's node0."
    return f"http://127.0.0.1:{ports.api_port(chain.base_port(0))}{path}"


def edit_app_cfg(cli, i):
    "Prepare a node added to a running cluster: own json-rpc ports, app mempool."
    cluster.edit_app_cfg(
        cli.home(i) / "config/app.toml",
        cli.base_port(i),
        {
            "json-rpc": {
                "enable": True,
                "address": "127.0.0.1:{EVMRPC_PORT}",
                "ws-address": "127.0.0.1:{EVMRPC_PORT_WS}",
            },
        },
    )
    ensure_comet_mempool_app(cli.data_root)


def assert_fee_burned(cli, receipt):
    "x/tax burns an eth tx's fee in its own block, so virtual fees must land first."
    height = receipt["blockNumber"]
    rsp = requests.get(f"{cli.node_rpc_http}/block_results?height={height}").json()
    events = rsp["result"]["finalize_block_events"]
    burned = find_log_event_attrs(events, "burn_fees", lambda a: "amount" in a)
    fee = receipt["gasUsed"] * receipt["effectiveGasPrice"] // WEI_PER_DENOM
    assert int(burned["amount"].removesuffix(DEFAULT_DENOM)) >= fee, burned
    assert cli.balance(module_address("fee_collector"), height=height) == 0


def account_meta(cli, addr):
    "(account_number, sequence), whether or not the account JSON is amino-wrapped."
    val = cli.account(addr)["account"]
    val = val.get("value", val)
    val = val.get("base_account", val)
    return int(val["account_number"]), int(val.get("sequence", 0))


def ensure_comet_mempool_app(base_dir):
    "Hand every node's comet mempool under base_dir to the app (evm v0.7)."
    for path in Path(base_dir).rglob("node*/config/config.toml"):
        cfg = tomlkit.parse(path.read_text())
        cfg["mempool"]["type"] = "app"
        path.write_text(tomlkit.dumps(cfg))


def duration(duration_str):
    mult = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    parts = re.findall(r"(\d+)([smhd])", duration_str.lower())
    return sum(int(value) * mult[unit] for value, unit in parts)


def wait_for_balance_change(cli, addr, denom, init_balance):
    def check_balance():
        current_balance = cli.balance(addr, denom)
        return current_balance if current_balance != init_balance else None

    return wait_for_fn("balance change", check_balance)


async def deploy_by_create2(w3: AsyncWeb3, account: BaseAccount, name, salt) -> str:
    "Address of contract `name` at CREATE2 `salt`, deployed first if missing."
    await ensure_create2_deployed(w3, account)
    initcode = get_initcode(build_contract(name))
    return await ensure_deployed_by_create2(w3, account, initcode, salt=salt)


async def w3_wait_for_new_blocks_async(w3: AsyncWeb3, n: int, sleep=0.1):
    begin_height = await w3.eth.block_number
    target = begin_height + n

    while True:
        cur_height = await w3.eth.block_number
        if cur_height >= target:
            break
        await asyncio.sleep(sleep)


async def wait_for_eth_tx_result(cli, w3, tx_hash, from_height, timeout=30):
    """Find an eth tx's cosmos result by scanning blocks from from_height.
    A commit-failed tx has no eth receipt, but its hash is still in the block.
    """
    target = eth_utils.to_hex(tx_hash)

    def result_in_block(height):
        rsp = requests.get(f"{cli.node_rpc_http}/block_results?height={height}").json()
        for res in rsp["result"].get("txs_results") or []:
            for ev in res.get("events") or []:
                if ev["type"] == "ethereum_tx" and any(
                    a["key"] == "ethereumTxHash" and a["value"] == target
                    for a in ev.get("attributes") or []
                ):
                    return res
        return None

    deadline = time.time() + timeout
    while time.time() < deadline:
        for height in range(from_height, cli.block_height() + 1):
            res = result_in_block(height)
            if res:
                return res
        await w3_wait_for_new_blocks_async(w3, 1)
    raise TimeoutError(f"no result for {target} since {from_height}")


def update_node_cmd(path, cmd, i, **kwargs):
    "Run node `i` as `cmd start` plus a `--flag` per kwarg, with autorestart off."
    flags = "".join(f" --{k.replace('_', '-')}" for k in kwargs)
    ini_path = path / cluster.SUPERVISOR_CONFIG_FILE
    ini = configparser.RawConfigParser()
    ini.read(ini_path)
    ini[f"program:{CHAIN_ID}-node{i}"].update(
        {
            "command": f"{cmd} start --home %(here)s/node{i}{flags}",
            "autorestart": "false",
        }
    )
    with ini_path.open("w") as fp:
        ini.write(fp)


def grpc_eth_call(
    port: int,
    args: dict,
    expect_cb,
    chain_id=None,
    proposer_address=None,
):
    params = {"args": base64.b64encode(json.dumps(args).encode()).decode()}
    if chain_id is not None:
        params["chain_id"] = str(chain_id)
    if proposer_address is not None:
        params["proposer_address"] = str(proposer_address)
    for _ in range(3):
        rsp = requests.get(
            f"http://localhost:{port}/cosmos/evm/vm/v1/eth_call", params
        ).json()
        if expect_cb(rsp):
            return
        time.sleep(1)
    raise AssertionError(str(rsp))


def verify_tax_distribution(cli, height):
    "The block's mint is split between the mca address and distribution by mca_tax."
    tax_params = cli.get_params("tax")
    mca_tax = float(tax_params.get("mca_tax", "0")) / 1e18
    if mca_tax == 0:
        return

    addrs = {
        "distribution": module_address("distribution"),
        "fee_collector": module_address("fee_collector"),
        "mca": tax_params["mca_address"],
    }
    # v8 removed precisebank; keep checking it on chains that still have it
    try:
        fee_frac = cli.query_precisebank_fraction(
            addrs["fee_collector"], height=height - 1
        )
        addrs["precisebank"] = module_address("precisebank")
    except Exception:
        fee_frac = None
    balances_bf = {k: cli.balance(a, height=height - 1) for k, a in addrs.items()}
    balances_af = {k: cli.balance(a, height=height) for k, a in addrs.items()}
    assert balances_af["fee_collector"] == balances_bf["fee_collector"] == 0
    assert balances_af.get("precisebank", 0) == 0

    rsp = requests.get(f"{cli.node_rpc_http}/block_results?height={height}").json()
    block_mint = int(
        find_log_event_attrs(
            rsp["result"]["finalize_block_events"], "mint", lambda a: "amount" in a
        )["amount"]
    )
    print(f"block_mint: {block_mint}, tax: {mca_tax}, fee_frac: {fee_frac} in {height}")

    # mca takes the tax rate, distribution takes the rest
    precision = 10**18
    tax_rate = int(mca_tax * precision)
    for mod, rate in (("mca", tax_rate), ("distribution", precision - tax_rate)):
        expected = block_mint * rate // precision
        inc = balances_af[mod] - balances_bf[mod]
        assert abs(inc - expected) <= 1, f"{mod}: exp={expected}, got={inc}"
        print(f"module {mod}: {inc} (exp={expected})")


def assert_withdraw_rewards(mantra, cb, **kwargs):
    "Withdrawn rewards match the exported distribution state; node0 restarts after."
    cli = mantra.cosmos_cli()
    val = cli.address("validator", "val")
    validator = cli.address("validator")
    signer1 = cli.address("signer1")
    signer2 = cli.address("signer2")
    amt = 20_000_000
    coin = f"{amt}{DEFAULT_DENOM}"

    rsp = cli.set_withdraw_addr(signer2, from_=signer1, **kwargs)
    assert rsp["code"] == 0, rsp["raw_log"]
    rsp = cli.delegate_amount(val, coin, _from=signer1, **kwargs)
    assert rsp["code"] == 0, rsp["raw_log"]
    rsp = cli.delegate_amount(val, coin, _from=validator, **kwargs)
    assert rsp["code"] == 0, rsp["raw_log"]

    cli, target_height = cb(cli)
    rewards = [
        cli.distribution_rewards(signer1, height=target_height - 1),
        cli.distribution_rewards(signer1, height=target_height),
    ]
    diff = rewards[1] / rewards[0]
    assert diff > 0.99 and diff < 2, "rewards should increase"

    height_bf = cli.block_height()
    rsp = cli.withdraw_rewards(val, from_=signer1)
    assert rsp["code"] == 0, rsp["raw_log"]
    height_af = int(rsp["height"])
    balances = [
        cli.balance(signer2, height=height_af - 1),
        cli.balance(signer2, height=height_af),
    ]

    def get_reward_ratio(height):
        dis = cli.export(
            modules_to_export="distribution",
            height=height,
        )[
            "app_state"
        ]["distribution"]
        data = dis["delegator_starting_infos"]
        info = [
            r
            for r in data
            if r["validator_address"] == val and r["delegator_address"] == signer1
        ][0]["starting_info"]
        period = info["previous_period"]
        stake = float(info["stake"])
        data = dis["validator_historical_rewards"]
        rewards = [
            r for r in data if r["validator_address"] == val and r["period"] == period
        ]
        assert len(rewards) == 1, rewards
        return stake, float(
            rewards[0]["rewards"]["cumulative_reward_ratio"][0]["amount"]
        )

    # export needs node0's db, so stop it, and bring it back even on failure
    mantra.supervisorctl("stop", f"{CHAIN_ID}-node0")
    try:
        time.sleep(1)  # wait for database lock to be released
        _, start = get_reward_ratio(height_bf)
        stake, end = get_reward_ratio(height_af)
        assert int(stake * (end - start)) == balances[1] - balances[0]
    finally:
        mantra.supervisorctl("start", f"{CHAIN_ID}-node0")
        wait_for_new_blocks(mantra.cosmos_cli(), 1)
    return target_height


DUMMY_HASH = "2D5C2110941DA54BE07CBB9FACD7E4A2E3253E79BE7BE3E5A1A7BDA518BAA4BE"
CONSUMER_METADATA = {
    "name": "name",
    "description": "description",
    "metadata": "metadata",
}


def consumer_init_params():
    spawn_time = datetime.datetime.now(datetime.UTC)
    return {
        "initial_height": {"revision_number": 1, "revision_height": 1},
        "genesis_hash": DUMMY_HASH,
        "binary_hash": DUMMY_HASH,
        "spawn_time": spawn_time.isoformat().replace("+00:00", "Z"),
        "ccv_timeout_period": 2419200000000000,
        "unbonding_period": 80000000000,
        "transfer_timeout_period": 60000000000,
        "consumer_redistribution_fraction": "0.75",
        "blocks_per_distribution_transmission": 10,
        "historical_entries": 1000,
        "distribution_transmission_channel": "",
    }


def create_consumer_chain(cli, chain_id, **kwargs):
    consumer_msg = {
        "chain_id": chain_id,
        "metadata": CONSUMER_METADATA,
        "initialization_parameters": consumer_init_params(),
        "power_shaping_parameters": {"top_N": 0},
    }

    with tempfile.NamedTemporaryFile(mode="w", suffix=".json") as f:
        json.dump(consumer_msg, f)
        f.flush()
        rsp = cli.provider_create_consumer(f.name, **kwargs)
    assert rsp["code"] == 0, rsp["raw_log"]
    data = find_log_event_attrs(
        rsp["events"], "create_consumer", lambda attrs: "consumer_id" in attrs
    )
    consumer_id = data["consumer_id"]
    assert consumer_id is not None
    return consumer_id


def update_consumer_chain(
    cli,
    consumer_id,
    path,
    owner_address,
    new_owner_address,
    allowlisted_reward_denoms=None,
    **kwargs,
):
    update_msg = {
        "consumer_id": consumer_id,
        "owner_address": owner_address,
        "new_owner_address": new_owner_address,
        "metadata": CONSUMER_METADATA,
        "initialization_parameters": consumer_init_params(),
        "power_shaping_parameters": {
            "top_N": 0,
            "validators_power_cap": 0,
            "validator_set_cap": 50,
            "allowlist": [],
            "denylist": [],
            "min_stake": 1000,
            "allow_inactive_vals": True,
            "prioritylist": [],
        },
    }

    if allowlisted_reward_denoms is not None:
        update_msg["allowlisted_reward_denoms"] = allowlisted_reward_denoms

    msg_path = path / "update_consumer_msg.json"
    msg_path.write_text(json.dumps(update_msg))
    rsp = cli.provider_update_consumer(msg_path, **kwargs)
    assert rsp["code"] == 0, f"Failed to update consumer: {rsp.get('raw_log', '')}"
    return rsp


# overrides on an address nothing reads, so they must not move a precompile's answer
DEAD_ADDRESS = "0x000000000000000000000000000000000000dEaD"
UNRELATED_OVERRIDES = (
    {DEAD_ADDRESS: {}},
    {DEAD_ADDRESS: {"stateDiff": {"0x" + "0" * 64: "0x" + "01".zfill(64)}}},
)


async def eth_call_ignoring_overrides(w3, tx):
    "eth_call `tx` at latest, asserting unrelated state overrides don't change it."
    base = await w3.eth.call(tx, "latest")
    for override in UNRELATED_OVERRIDES:
        assert await w3.eth.call(tx, "latest", override) == base, override
    return base


async def assert_gas_estimate_within_floor(
    w3,
    tx: dict,
    *,
    tolerance: float = 1.10,
) -> int:
    """Run eth_estimateGas on ``tx``, binary-search the eth_call floor at the
    same block, and assert ``estimated * tolerance >= eth_call_floor``.
    Returns the estimate.

    MUST be called BEFORE broadcasting any state-changing tx, since both
    eth_estimateGas and eth_call are pinned to the current block — a
    subsequent broadcast can invalidate the simulation (e.g. by writing the
    record the call would create).
    """
    block_number = await w3.eth.block_number
    estimated = int(await w3.eth.estimate_gas(tx, block_identifier=block_number))

    async def call_ok(gas_limit: int) -> bool:
        try:
            await w3.eth.call(
                {**tx, "gas": gas_limit},
                block_identifier=block_number,
            )
            return True
        except Exception:
            return False

    if await call_ok(estimated):
        eth_call_floor = estimated
    else:
        upper = estimated * 3
        if not await call_ok(upper):
            raise AssertionError(f"eth_call OOM up to 3x estimate={estimated}")
        lo, hi = estimated + 1, upper
        while lo < hi:
            mid = (lo + hi) // 2
            if await call_ok(mid):
                hi = mid
            else:
                lo = mid + 1
        eth_call_floor = lo

    assert estimated * tolerance >= eth_call_floor, (
        f"under-estimate vs eth_call floor: estimate={estimated}, "
        f"eth_call_floor={eth_call_floor}, "
        f"required x{eth_call_floor / estimated:.2f}"
    )
    return estimated


def assert_estimate_covers_receipt(
    estimated: int,
    receipt_gas_used: int,
    *,
    tolerance: float = 0.95,
) -> None:
    """Assert eth_estimateGas reported a safe gas limit (``>= receipt.gasUsed``).

    Catches the cosmos-evm KV under-count regression where the simulator's
    estimate is below what the real broadcast actually consumes. Over-estimate
    is allowed: precompile-only txs commonly reserve more gas than they
    consume because of the precompile's pre-charge at
    https://github.com/MANTRA-Chain/evm/blob/v0.6.0-v8-mantra-1/precompiles/common/precompile.go#L96
    """
    assert estimated >= receipt_gas_used * tolerance, (
        f"under-estimate: estimate={estimated} below receipt={receipt_gas_used} "
        f"by {(receipt_gas_used / estimated - 1) * 100:.1f}%"
    )


# --- raw wasm ContractInfo ---

# ContractInfo field numbers since wasmd v0.61.5. The retracted v0.61.0-v0.61.4
# swapped them (CosmWasm/wasmd#2390); decoded as an Any, a port string left at
# field 7 fails with `illegal wireType 7`.
FIELD_EXTENSION = 7
FIELD_IBC2_PORT_ID = 8
IBC2_PORT_PREFIX = b"wasm2"  # wasmkeeper.PortIDPrefixV2
CONTRACT_KEY_PREFIX = b"\x02"  # wasmtypes.ContractKeyPrefix


def abci_query(cli, path, data=b""):
    "Raw CometBFT abci_query response."
    return requests.get(
        f"{cli.node_rpc_http}/abci_query",
        params={"path": f'"{path}"', "data": "0x" + data.hex()},
    ).json()["result"]["response"]


def store_query(cli, path, data):
    "Raw ABCI store query; a missing key reads as b''."
    rsp = abci_query(cli, path, data)
    assert not rsp.get("code"), rsp.get("log")
    return base64.b64decode(rsp.get("value") or "")


def raw_contract_info(cli, addr):
    "ContractInfo bytes as stored, before any proto decoding."
    key = CONTRACT_KEY_PREFIX + decode_bech32(addr)
    bz = store_query(cli, "/store/wasm/key", key)
    assert bz, f"no ContractInfo stored for {addr}"
    return bz


def all_contract_infos(cli):
    "Every stored ContractInfo, as {address: raw bytes}."
    buf = store_query(cli, "/store/wasm/subspace", CONTRACT_KEY_PREFIX)
    infos = {}
    for _, pair in proto_iter(buf):
        kv = dict(proto_iter(pair))  # Pair{bytes key = 1; bytes value = 2}
        infos[eth_to_bech32(kv[1][len(CONTRACT_KEY_PREFIX) :])] = kv[2]
    return infos


def ibc2_port_field(bz):
    "The ContractInfo field holding the ibc2 port, or None if it has none."
    fields = dict(proto_iter(bz))
    for num in (FIELD_EXTENSION, FIELD_IBC2_PORT_ID):
        if fields.get(num, b"").startswith(IBC2_PORT_PREFIX):
            return num
    return None


def verify_contract_info(cli, addr, field=FIELD_IBC2_PORT_ID):
    "ContractInfo decodes, and its ibc2 port is stored at `field`."
    bz = raw_contract_info(cli, addr)
    found = ibc2_port_field(bz)
    assert found == field, f"{addr}: ibc2 port stored at field {found}, not {field}"
    info = cli._query("wasm", "contract", addr)["contract_info"]
    assert dict(proto_iter(bz))[field].decode() == info["ibc2_port_id"]


WASM_CONTRACT = Path(__file__).parent / "contracts/contracts/contract_1.wasm"
WASM_GAS = 2500000


def wasm_store_gas(cli, path=WASM_CONTRACT):
    "WASM_GAS plus the chain's txSize charge for `path`, which the CLI gzips."
    params = cli._query("auth", "params")["params"]
    size = len(gzip.compress(path.read_bytes(), compresslevel=6))
    return WASM_GAS + int(params["tx_size_cost_per_byte"]) * size


def instantiate_contract_pair(cli, name="signer1"):
    "Store the test contract as `name` and instantiate a (caller, callee) pair."
    wallet = cli.address(name)
    gas = wasm_store_gas(cli)
    res = cli.wasm_store(str(WASM_CONTRACT), wallet, _from=name, gas=gas)
    assert res["code"] == 0, res["raw_log"]
    code_id = find_log_event_attrs(res["events"], "store_code").get("code_id")
    addrs = []
    for label in ("caller", "callee"):
        res = cli.wasm_instantiate(
            code_id, wallet, label=label, _from=name, gas=WASM_GAS
        )
        assert res["code"] == 0, res["raw_log"]
        attrs = find_log_event_attrs(res["events"], "instantiate")
        addrs.append(attrs.get("_contract_address"))
    return code_id, addrs


def _proto_varint(buf, i):
    val = shift = 0
    while True:
        b = buf[i]
        i += 1
        val |= (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            return val, i


def proto_iter(buf):
    "Yield (field number, raw value) for each field of a protobuf message."
    i = 0
    while i < len(buf):
        tag, i = _proto_varint(buf, i)
        num, wire = tag >> 3, tag & 7
        if wire == 0:
            val, i = _proto_varint(buf, i)
        elif wire == 2:
            ln, i = _proto_varint(buf, i)
            val, i = buf[i : i + ln], i + ln
        else:
            raise AssertionError(f"field {num}: unsupported wire type {wire}")
        yield num, val


def _proto_varint_bytes(val):
    out = bytearray()
    while val > 0x7F:
        out.append(val & 0x7F | 0x80)
        val >>= 7
    out.append(val)
    return bytes(out)


def broadcast_tx_sync(cli, tx_bytes):
    "CheckTx result of raw tx bytes, sent straight to CometBFT."
    params = {"tx": base64.b64encode(tx_bytes).decode()}
    req = {"jsonrpc": "2.0", "id": 1, "method": "broadcast_tx_sync", "params": params}
    return requests.post(cli.node_rpc_http, json=req).json()["result"]


def proto_field(num, payload):
    "Encode a length-delimited protobuf field."
    return (
        _proto_varint_bytes(num << 3 | 2) + _proto_varint_bytes(len(payload)) + payload
    )
