import base64
import json

import pytest
import requests
from dateutil.parser import isoparse
from pystarport import cluster, ports
from pystarport.utils import (
    wait_for_block,
    wait_for_block_time,
    wait_for_fn,
    wait_for_new_blocks,
    wait_for_port,
)

from .network import setup_mantra
from .slashing_utils import (
    JAILED_NODE_INDEX,
    JAILED_NODE_NAME,
    jail_target_and_assert_slashed,
)
from .utils import (
    CHAIN_ID,
    CMD,
    DEFAULT_DENOM,
    DEFAULT_GAS_PRICE,
    bech32_to_eth,
    edit_app_cfg,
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


@pytest.fixture(scope="module")
def slashing_mantra(request, tmp_path_factory):
    yield from setup_mantra(request, tmp_path_factory, "slashing", 28100)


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


def use_consensus_key(chain, i, home):
    "Restart validator i with the consensus key under home."
    node = f"{chain.config['chain_id']}-node{i}"
    chain.supervisorctl("stop", node)
    key = "config/priv_validator_key.json"
    (chain.node_home(i) / key).write_text((home / key).read_text())
    chain.supervisorctl("start", node)
    wait_for_port(ports.rpc_port(chain.base_port(i)))


def allow_ml_dsa(chain, tmp_path):
    "Pass a proposal adding ML-DSA-65 to the validator key types, if missing."
    p = chain.cosmos_cli().get_params("consensus")
    if "ml_dsa_65" not in p["validator"]["pub_key_types"]:
        p["validator"]["pub_key_types"].append("ml_dsa_65")
        update_consensus_params(chain, tmp_path, p)


def rotate_to_ml_dsa(chain, i, home):
    "Rotate validator i to a new ML-DSA-65 consensus key under home."
    cli, cli0 = chain.cosmos_cli(i), chain.cosmos_cli()
    pubkey = new_ml_dsa_key(cli, home)
    rsp = rotate(cli, pubkey)
    assert rsp["code"] == 0, rsp["raw_log"]
    # the new key signs from apply_height on, which the rest of three equal
    # validators can't reach alone
    apply = int(event_attrs(rsp, "rotate_cons_pubkey")["apply_height"])
    wait_for_block(cli0, apply - 1)
    use_consensus_key(chain, i, home)
    wait_for_new_blocks(cli0, 1)
    return pubkey


def comet_validator(cli, pubkey):
    "The CometBFT validator with pubkey, once in the set."

    def find():
        validators = comet_get(cli, "validators")["validators"]
        return next(
            (v for v in validators if v["pub_key"]["value"] == pubkey["key"]), None
        )

    return wait_for_fn("the validator in CometBFT's set", find)


def add_node(chain, home, moniker):
    "Start a new node signing with the consensus key under home."
    clustercli = cluster.ClusterCLI(chain.base_dir.parent, cmd=CMD, chain_id=CHAIN_ID)
    i = clustercli.create_node(moniker=moniker)
    key = "config/priv_validator_key.json"
    (clustercli.home(i) / key).write_text((home / key).read_text())
    edit_app_cfg(clustercli, i)
    clustercli.supervisor.startProcess(f"{CHAIN_ID}-node{i}")
    return clustercli.cosmos_cli(i)


def assert_signs_with_ml_dsa(cli, address):
    "Wait for a commit with the validator's precommit, an ML-DSA-65 signature."
    # a node that just (re)started catches up first; until its precommits count
    # again, a commit lists it as absent, without its address
    for _ in range(20):
        height = wait_for_new_blocks(cli, 1)
        commit = comet_get(cli, "commit", height=height)["signed_header"]["commit"]
        sig = {s["validator_address"]: s for s in commit["signatures"]}.get(address)
        if sig and sig["block_id_flag"] == 2:  # committed
            assert len(base64.b64decode(sig["signature"])) == ML_DSA_65_SIG_SIZE
            return
    raise AssertionError(f"{address} signed no commit with ML-DSA-65")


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
    allow_ml_dsa(c, tmp_path)
    assert "ml_dsa_65" in cli.get_params("consensus")["validator"]["pub_key_types"]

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
    comet = comet_validator(cli, pubkey)
    assert "MlDsa65" in comet["pub_key"]["type"], comet

    # the node signs with the new key once it restarts with it
    use_consensus_key(c, ROTATED, tmp_path / "pq")

    assert_signs_with_ml_dsa(c.cosmos_cli(0), comet["address"])


def test_join_ml_dsa_validator(custom_mantra, tmp_path):
    "A validator joins with ML-DSA-65 consensus and operator keys, and signs blocks."
    c, cli0 = custom_mantra, custom_mantra.cosmos_cli()
    allow_ml_dsa(c, tmp_path)
    pubkey = new_ml_dsa_key(cli0, tmp_path / "pq")
    cli = add_node(c, tmp_path / "pq", "ml-dsa")
    cli.delete_account("validator")
    operator = cli.create_account("validator", key_type="ml_dsa_65")["address"]
    staked = 10**19
    rsp = cli0.transfer("community", operator, f"{2 * staked}{DEFAULT_DENOM}")
    assert rsp["code"] == 0, rsp["raw_log"]
    wait_for_block(cli, cli0.block_height() + 1)

    gas = {"gas_prices": DEFAULT_GAS_PRICE, "gas": 800_000}
    amount = f"{staked}{DEFAULT_DENOM}"
    rsp = cli.create_validator(amount, {"moniker": "ml-dsa", "pubkey": pubkey}, **gas)
    assert rsp["code"] == 0, rsp["raw_log"]
    rsp = cli.edit_validator(new_moniker="ml-dsa operator", **gas)
    assert rsp["code"] == 0, rsp["raw_log"]
    val = cli.address("validator", bech="val")
    rsp = cli.withdraw_rewards(val, from_="validator", **gas)
    assert rsp["code"] == 0, rsp["raw_log"]
    assert cli0.validator(val)["description"]["moniker"] == "ml-dsa operator"
    assert_signs_with_ml_dsa(cli0, comet_validator(cli0, pubkey)["address"])


def test_slash_ml_dsa_validator(slashing_mantra, tmp_path):
    "An ML-DSA-65 validator is slashed for downtime, unjails, then double-signs."
    c, cli0 = slashing_mantra, slashing_mantra.cosmos_cli()
    allow_ml_dsa(c, tmp_path)
    pubkey = rotate_to_ml_dsa(c, JAILED_NODE_INDEX, tmp_path / "pq")
    cli = c.cosmos_cli(JAILED_NODE_INDEX)

    def signing_info():
        args = ("q", "slashing", "signing-info", json.dumps(pubkey))
        return json.loads(cli0.raw(*args, **cli0.get_base_kwargs()))["val_signing_info"]

    jail_target_and_assert_slashed(c, cli0, cli.address("validator", bech="val"))
    c.supervisorctl("start", JAILED_NODE_NAME)
    wait_for_port(ports.rpc_port(c.base_port(JAILED_NODE_INDEX)))
    wait_for_block_time(cli0, isoparse(signing_info()["jailed_until"]))
    rsp = cli.unjail("validator", gas_prices=DEFAULT_GAS_PRICE)
    assert rsp["code"] == 0, rsp["raw_log"]
    assert_signs_with_ml_dsa(cli0, comet_validator(cli0, pubkey)["address"])

    # a second node with the same key
    add_node(c, tmp_path / "pq", "double")
    wait_for_fn("tombstoning", lambda: signing_info().get("tombstoned"), timeout=120)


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
    w3, addr = custom_mantra.w3, bech32_to_eth(key["address"])
    assert addr in w3.eth.accounts
    for method, params in (
        ("eth_sign", [addr, "0x00"]),
        ("eth_signTypedData", [addr, TYPED_DATA]),
    ):
        rsp = w3.provider.make_request(method, params)
        assert "makes no Ethereum signature" in rsp["error"]["message"], rsp

    rsp = cli.transfer("community", key["address"], f"{10**18}{DEFAULT_DENOM}")
    assert rsp["code"] == 0, rsp["raw_log"]
    tx = {"from": addr, "to": bech32_to_eth(community), "value": "0x1"}
    rsp = w3.provider.make_request("eth_sendTransaction", [tx])
    assert "wrong size for signature" in rsp["error"]["message"], rsp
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

    # signed offline, then broadcast
    unsigned = json.loads(send("pq", "--generate-only", **auto))
    rsp = cli.broadcast_tx_json(cli.sign_tx_json(unsigned, "pq"))
    assert rsp["code"] == 0, rsp["raw_log"]

    # exported, then imported into another keyring
    passphrase = b"12345678\n"
    out = cli.raw("keys", "export", "pq", stdin=passphrase, **cli.get_kwargs())
    armor = tmp_path / "pq.armor"
    armor.write_bytes(out[out.index(b"-----BEGIN") :])
    home = {"home": tmp_path / "imported", "keyring_backend": "test"}
    cli.raw("keys", "import", "pq", armor, stdin=passphrase, **home)
    assert (
        cli.raw("keys", "show", "pq", "-a", **home).strip().decode() == key["address"]
    )

    # multisigs with an eth_secp256k1 member, and of ML-DSA-65 keys only
    cli.create_account("pq2", key_type="ml_dsa_65")
    for name, other in (("pqmix", "signer2"), ("pqonly", "pq2")):
        cli.make_multisig(name, "pq", other)
        multi = cli.address(name)
        rsp = cli.transfer("community", multi, f"{10**18}{DEFAULT_DENOM}")
        assert rsp["code"] == 0, rsp["raw_log"]
        unsigned = json.loads(send(name, "--generate-only", **auto))
        rsp = multisig_sign_and_broadcast(
            cli, tmp_path, unsigned, name, multi, "pq", other
        )
        rsp = cli.event_query_tx_for(rsp["txhash"])
        assert rsp["code"] == 0, rsp["raw_log"]
