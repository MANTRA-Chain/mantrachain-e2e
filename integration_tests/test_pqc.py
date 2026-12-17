import base64
import json

import pytest
import requests
from pystarport import ports
from pystarport.utils import wait_for_block, wait_for_new_blocks, wait_for_port

from .network import setup_mantra
from .utils import (
    CHAIN_ID,
    DEFAULT_DENOM,
    bech32_to_eth,
    eth_to_bech32,
    multisig_sign_and_broadcast,
    update_consensus_params,
)

pytestmark = pytest.mark.slow

ROTATED = 3  # the other three validators keep 3/4 of the power
ML_DSA_65_SIG_SIZE = 3309
# PQHD's ML-DSA-65 vector for coin type 60, account 1, index 7:
# https://github.com/pqdh/pqhd/blob/befdce14cecbb5d485d3239982bfa5b207cdb922/test-vectors/201.json
PQHD_MNEMONIC = " ".join(["abandon"] * 23 + ["art"])
PQHD_PUBKEY_SHA256 = "e18897fc498f18b9ceb794f2a7a3b973a15c11875cb1f302defc8ad21b1fe2ca"
TYPED_DATA = {
    "types": {
        "EIP712Domain": [{"name": "name", "type": "string"}],
        "Msg": [{"name": "text", "type": "string"}],
    },
    "primaryType": "Msg",
    "domain": {"name": "test"},
    "message": {"text": "hello"},
}


@pytest.fixture(scope="module")
def custom_mantra(request, tmp_path_factory):
    yield from setup_mantra(request, tmp_path_factory, "pqc", 27800)


def new_ml_dsa_key(cli, home):
    "Generate an ML-DSA-65 consensus key under home, and return its pubkey."
    cli.raw("init", "pq", consensus_key_algo="ml_dsa_65", chain_id=CHAIN_ID, home=home)
    return json.loads(cli.raw("comet", "show-validator", home=home))


def rotate(cli, pubkey):
    return cli.rotate_cons_pubkey(pubkey, from_="validator", gas=400_000)


def comet_get(cli, path, **params):
    return requests.get(f"{cli.node_rpc_http}/{path}", params=params).json()["result"]


def event_attrs(rsp, typ):
    event = next(e for e in rsp["events"] if e["type"] == typ)
    return {a["key"]: a["value"] for a in event["attributes"]}


def test_rotate_to_ml_dsa(custom_mantra, tmp_path):
    "A validator moves its consensus key from ed25519 to ML-DSA-65 and keeps signing."
    c = custom_mantra
    cli = c.cosmos_cli(ROTATED)
    val = cli.address("validator", bech="val")
    pubkey = new_ml_dsa_key(cli, tmp_path / "pq")
    assert pubkey["@type"] == "/cosmos.crypto.mldsa65.PubKey", pubkey

    # governance allows ML-DSA-65, as on a live chain
    rsp = rotate(cli, pubkey)
    assert "validator pubkey type is not supported" in rsp["raw_log"], rsp
    p = cli.get_params("consensus")
    p["validator"]["pub_key_types"].append("ml_dsa_65")
    update_consensus_params(c, tmp_path, p)
    assert cli.get_params("consensus")["validator"] == p["validator"]

    rsp = rotate(cli, pubkey)
    assert rsp["code"] == 0, rsp["raw_log"]
    rotation = event_attrs(rsp, "rotate_cons_pubkey")
    assert rotation["fee_burned"] == f"1000000{DEFAULT_DENOM}", rotation

    # one rotation per validator per unbonding period
    rsp = rotate(cli, new_ml_dsa_key(cli, tmp_path / "pq2"))
    assert rsp["code"] != 0 and "max consensus pubkey rotations" in rsp["raw_log"], rsp

    # staking and cometbft switch to the new key two blocks after the rotation
    wait_for_block(cli, int(rotation["apply_height"]))
    assert cli.validator(val)["consensus_pubkey"]["value"] == pubkey["key"]
    validators = comet_get(cli, "validators")["validators"]
    comet = next(v for v in validators if v["pub_key"]["value"] == pubkey["key"])
    assert "MlDsa65" in comet["pub_key"]["type"], comet

    # the node signs with the new key once it restarts with it
    node = f"{CHAIN_ID}-node{ROTATED}"
    c.supervisorctl("stop", node)
    key = "config/priv_validator_key.json"
    (c.node_home(ROTATED) / key).write_text((tmp_path / "pq" / key).read_text())
    c.supervisorctl("start", node)
    wait_for_port(ports.rpc_port(c.base_port(ROTATED)))

    # the restarted node catches up, then its precommits count again; until
    # then a commit lists it as absent, without its address
    cli0 = c.cosmos_cli(0)
    for _ in range(20):
        height = wait_for_new_blocks(cli0, 1)
        commit = comet_get(cli0, "commit", height=height)["signed_header"]["commit"]
        sigs = {s["validator_address"]: s for s in commit["signatures"]}
        sig = sigs.get(comet["address"])
        if sig and sig["block_id_flag"] == 2:  # committed
            break
    else:
        raise AssertionError(f"{comet['address']} signed no commit with ML-DSA-65")
    assert len(base64.b64decode(sig["signature"])) == ML_DSA_65_SIG_SIZE


def test_ml_dsa_account(custom_mantra, tmp_path):
    "An ML-DSA-65 account, derived with PQHD, signs cosmos txs but no Ethereum message."
    cli = custom_mantra.cosmos_cli(0)
    community = cli.address("community")

    def send(sender, *flags, **kwargs):
        "a bank send to community; returns the line printed after any gas estimate"
        out = cli.raw(
            "tx",
            "bank",
            "send",
            sender,
            community,
            f"1{DEFAULT_DENOM}",
            *flags,
            **(cli.get_kwargs_with_gas() | kwargs),
        )
        return out.splitlines()[-1]

    key = cli.create_account(
        "pq", mnemonic=PQHD_MNEMONIC, key_type="ml_dsa_65", account=1, index=7
    )
    # its address is the first 20 bytes of its pubkey's sha256
    assert key["address"] == eth_to_bech32("0x" + PQHD_PUBKEY_SHA256[:40]), key
    cli.create_account("preview", key_type="ml_dsa_65", dry_run=True)
    assert "preview" not in [k["name"] for k in cli.list_accounts()]
    # JSON-RPC serves the node's keyring as Ethereum accounts
    addr = bech32_to_eth(key["address"])
    for method, params in (
        ("eth_sign", [addr, "0x00"]),
        ("eth_signTypedData", [addr, TYPED_DATA]),
    ):
        rsp = custom_mantra.w3.provider.make_request(method, params)
        assert "makes no Ethereum signature" in rsp["error"]["message"], rsp

    rsp = cli.transfer("community", key["address"], f"{10**18}{DEFAULT_DENOM}")
    assert rsp["code"] == 0, rsp["raw_log"]
    # --gas auto covers the ML-DSA-65 signature, before and after the
    # account's pubkey is stored; with adjustment 1 any key's tx falls about
    # 900 gas short
    auto = {"gas": "auto", "gas_adjustment": 1.1}
    for mode in ("direct", "amino-json"):
        rsp = json.loads(send("pq", "-y", sign_mode=mode, **auto))
        assert rsp["code"] == 0, rsp["raw_log"]
        rsp = cli.event_query_tx_for(rsp["txhash"])
        assert rsp["code"] == 0, rsp["raw_log"]
    acc = cli.account(key["address"])
    assert "mldsa65" in json.dumps(acc), acc  # its stored pubkey
    # --dry-run reads no keyring, so only a stored pubkey sizes its estimate
    estimate = int(send(key["address"], "--dry-run").split()[-1])
    assert estimate >= int(rsp["gas_used"]), (estimate, rsp["gas_used"])

    cli.make_multisig("pqmulti", "pq", "signer2")
    multi = cli.address("pqmulti")
    rsp = cli.transfer("community", multi, f"{10**18}{DEFAULT_DENOM}")
    assert rsp["code"] == 0, rsp["raw_log"]
    unsigned = json.loads(send("pqmulti", "--generate-only", **auto))
    rsp = multisig_sign_and_broadcast(
        cli, tmp_path, unsigned, "pqmulti", multi, "pq", "signer2"
    )
    rsp = cli.event_query_tx_for(rsp["txhash"])
    assert rsp["code"] == 0, rsp["raw_log"]
