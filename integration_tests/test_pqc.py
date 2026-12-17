import base64
import json
import time

import pytest
import requests
import tomlkit
from dateutil.parser import isoparse
from pystarport import cluster, ports
from pystarport.utils import (
    wait_for_block,
    wait_for_block_time,
    wait_for_fn,
    wait_for_new_blocks,
    wait_for_port,
)

from .ibc_utils import assert_hermes_transfer, hermes_cmd, prepare_network
from .network import setup_mantra
from .slashing_utils import (
    JAILED_NODE_INDEX,
    JAILED_NODE_NAME,
    jail_target_and_assert_slashed,
)
from .test_sanction import GOV, full_sanctioner, propose
from .utils import (
    ADDRS,
    CHAIN_ID,
    CMD,
    DEFAULT_DENOM,
    DEFAULT_GAS_PRICE,
    bech32_to_eth,
    edit_app_cfg,
    eth_to_bech32,
    multisig_sign_and_broadcast,
    sign_transaction,
    update_consensus_params,
)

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
# with adjustment 1, --gas auto falls about 900 gas short for any key
AUTO_GAS = {"gas": "auto", "gas_adjustment": 1.1}
COMMUNITY = eth_to_bech32(ADDRS["community"])


@pytest.fixture(scope="module")
def custom_mantra(request, tmp_path_factory):
    yield from setup_mantra(request, tmp_path_factory, "pqc", 27800)


# the chains one class uses stop before the next class starts its own


@pytest.fixture(scope="class")
def slashing_mantra(request, tmp_path_factory):
    yield from setup_mantra(request, tmp_path_factory, "slashing", 28100)


@pytest.fixture(scope="class")
def rotation_mantra(request, tmp_path_factory):
    yield from setup_mantra(request, tmp_path_factory, "rotation", 28200)


@pytest.fixture(scope="class")
def ibc(request, tmp_path_factory):
    chain = request.config.getoption("chain_config")
    yield from prepare_network(tmp_path_factory.mktemp("ibc"), "ibc", chain)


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
    # it takes node0's peers, none on a single-validator chain, so add node0
    path = clustercli.home(i) / "config/config.toml"
    cfg = tomlkit.parse(path.read_text())
    node0 = f"{clustercli.node_id(0)}@127.0.0.1:{ports.p2p_port(chain.base_port(0))}"
    peers = [str(cfg["p2p"]["persistent_peers"]), node0]
    cfg["p2p"]["persistent_peers"] = ",".join(filter(None, peers))
    path.write_text(tomlkit.dumps(cfg))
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


class TestIBC:
    # async to run in the asyncio CI group, which is shorter than the slow one
    async def test_relay(self, ibc, tmp_path):
        """
        IBC relays both ways while one chain's validators, then both chains', move
        to ML-DSA-65 consensus keys, and over a channel opened between them after.
        """
        cli1, cli2 = ibc.ibc1.cosmos_cli(), ibc.ibc2.cosmos_cli()

        def relay_both_ways(channel="channel-0"):
            denom, _ = assert_hermes_transfer(
                ibc.hermes,
                cli1,
                "signer1",
                1000,
                cli2,
                cli2.address("signer2"),
                channel=channel,
            )
            assert_hermes_transfer(
                ibc.hermes,
                cli2,
                "signer2",
                1000,
                cli1,
                cli1.address("signer1"),
                denom=denom,
                channel=channel,
            )

        allow_ml_dsa(ibc.ibc1, tmp_path)
        rotate_to_ml_dsa(ibc.ibc1, 0, tmp_path / "a0")
        relay_both_ways()  # one validator of three on ML-DSA-65
        for i in (1, 2):
            rotate_to_ml_dsa(ibc.ibc1, i, tmp_path / f"a{i}")
        relay_both_ways()

        allow_ml_dsa(ibc.ibc2, tmp_path)
        for i in range(len(ibc.ibc2.config["validators"])):
            rotate_to_ml_dsa(ibc.ibc2, i, tmp_path / f"b{i}")
        for cli in (cli1, cli2):
            validators = comet_get(cli, "validators")["validators"]
            assert all(
                "MlDsa65" in v["pub_key"]["type"] for v in validators
            ), validators
        relay_both_ways()

        # a new client, connection and channel, made from ML-DSA-65 headers, with
        # the relayer stopped: it signs with the same keys, so its last txs must
        # commit first, or hermes reuses their sequence
        ibc.ibc1.supervisorctl("stop", "relayer-demo")
        for cli in (cli1, cli2):
            wait_for_new_blocks(cli, 2)
        hermes_cmd(
            ibc.hermes,
            "create",
            "channel",
            "--a-chain",
            cli1.chain_id,
            "--b-chain",
            cli2.chain_id,
            "--a-port",
            "transfer",
            "--b-port",
            "transfer",
            "--new-client-connection",
            "--yes",
        )
        ibc.ibc1.supervisorctl("start", "relayer-demo")
        wait_for_port(ibc.hermes.port)
        relay_both_ways("channel-1")


@pytest.mark.slow
class TestAccountKey:
    "An ML-DSA-65 account, derived with PQHD, as pq in node0's keyring."

    @pytest.fixture(scope="class")
    def pq(self, custom_mantra):
        "Its address, once funded."
        cli = custom_mantra.cosmos_cli()
        key = cli.create_account(
            "pq", mnemonic=PQHD_MNEMONIC, key_type="ml_dsa_65", account=1, index=7
        )
        rsp = cli.transfer("community", key["address"], f"{10**18}{DEFAULT_DENOM}")
        assert rsp["code"] == 0, rsp["raw_log"]
        return key["address"]

    def test_keys_add(self, custom_mantra, pq):
        "PQHD derives the vector's key; --dry-run stores none."
        # its address is the first 20 bytes of its pubkey's sha256
        assert pq == eth_to_bech32("0x" + PQHD_PUBKEY_SHA256[:40])
        cli = custom_mantra.cosmos_cli()
        cli.create_account("preview", key_type="ml_dsa_65", dry_run=True)
        assert "preview" not in [k["name"] for k in cli.list_accounts()]

    def test_failed_overwrite(self, custom_mantra):
        "An overwrite that fails, here PQHD on 12 words, keeps the existing key."
        cli = custom_mantra.cosmos_cli()
        address = cli.create_account("kept")["address"]
        mnemonic = " ".join(["abandon"] * 11 + ["about"])
        with pytest.raises(AssertionError, match="requires a 24-word mnemonic"):
            cli.raw(
                "keys",
                "add",
                "kept",
                "--recover",
                stdin=f"y\n{mnemonic}\n".encode(),  # confirms the overwrite
                key_type="ml_dsa_65",
                home=cli.data_dir,
                keyring_backend="test",
            )
        keys = {k["name"]: k["address"] for k in cli.list_accounts()}
        assert keys.get("kept") == address, keys

    def test_no_ethereum_signature(self, custom_mantra, pq):
        "JSON-RPC serves it as an Ethereum account, but signs nothing with it."
        w3, addr = custom_mantra.w3, bech32_to_eth(pq)
        assert addr in w3.eth.accounts
        tx = {"from": addr, "to": ADDRS["community"], "value": "0x1"}
        for method, params, error in (
            ("eth_sign", [addr, "0x00"], "makes no Ethereum signature"),
            ("eth_signTypedData", [addr, TYPED_DATA], "makes no Ethereum signature"),
            ("eth_sendTransaction", [tx], "wrong size for signature"),
        ):
            rsp = w3.provider.make_request(method, params)
            assert error in rsp["error"]["message"], rsp

    def test_gas_auto(self, custom_mantra, pq):
        "Its first txs, in both sign modes: before and after its pubkey is stored."
        cli = custom_mantra.cosmos_cli()
        for mode in ("direct", "amino-json"):
            rsp = cli.transfer(
                "pq", COMMUNITY, f"1{DEFAULT_DENOM}", sign_mode=mode, **AUTO_GAS
            )
            assert rsp["code"] == 0, rsp["raw_log"]
        assert "mldsa65" in json.dumps(cli.account(pq))  # its stored pubkey
        # --dry-run reads no keyring, so only a stored pubkey sizes its estimate
        args = ("tx", "bank", "send", pq, COMMUNITY, f"1{DEFAULT_DENOM}", "--dry-run")
        estimate = int(cli.raw(*args, **cli.get_kwargs_with_gas()).split()[-1])
        assert estimate >= int(rsp["gas_used"]), (estimate, rsp["gas_used"])

    @pytest.mark.usefixtures("pq")
    def test_offline_sign(self, custom_mantra):
        cli = custom_mantra.cosmos_cli()
        unsigned = cli.transfer(
            "pq", COMMUNITY, f"1{DEFAULT_DENOM}", generate_only=True, **AUTO_GAS
        )
        rsp = cli.broadcast_tx_json(cli.sign_tx_json(unsigned, "pq"))
        assert rsp["code"] == 0, rsp["raw_log"]

    def test_export_import(self, custom_mantra, pq, tmp_path):
        cli = custom_mantra.cosmos_cli()
        passphrase = b"12345678\n"
        out = cli.raw("keys", "export", "pq", stdin=passphrase, **cli.get_kwargs())
        armor = tmp_path / "pq.armor"
        armor.write_bytes(out[out.index(b"-----BEGIN") :])
        home = {"home": tmp_path / "imported", "keyring_backend": "test"}
        cli.raw("keys", "import", "pq", armor, stdin=passphrase, **home)
        assert cli.raw("keys", "show", "pq", "-a", **home).strip().decode() == pq

    @pytest.mark.usefixtures("pq")
    @pytest.mark.parametrize("key_type", ["eth_secp256k1", "ml_dsa_65"])
    def test_multisig(self, custom_mantra, tmp_path, key_type):
        "A 2-of-2 multisig of pq and a key of key_type sends with --gas auto."
        cli = custom_mantra.cosmos_cli()
        other, name = f"{key_type}-member", f"pq-{key_type}"
        cli.create_account(other, key_type=key_type)
        cli.make_multisig(name, "pq", other)
        multi = cli.address(name)
        rsp = cli.transfer("community", multi, f"{10**18}{DEFAULT_DENOM}")
        assert rsp["code"] == 0, rsp["raw_log"]
        unsigned = cli.transfer(
            name, COMMUNITY, f"1{DEFAULT_DENOM}", generate_only=True, **AUTO_GAS
        )
        rsp = multisig_sign_and_broadcast(
            cli, tmp_path, unsigned, name, multi, "pq", other
        )
        rsp = cli.event_query_tx_for(rsp["txhash"])
        assert rsp["code"] == 0, rsp["raw_log"]

    def test_sanction(self, custom_mantra, pq, tmp_path):
        "As a sanctioner, pq blocks another ML-DSA-65 account; key type plays no part."
        cli = custom_mantra.cosmos_cli()
        sanctioners = [full_sanctioner(pq)]
        propose(
            custom_mantra,
            tmp_path,
            "UpdateSanctioners",
            authority=GOV,
            sanctioners=sanctioners,
        )
        target = cli.create_account("sanctioned", key_type="ml_dsa_65")["address"]
        rsp = cli.transfer("community", target, f"{10**18}{DEFAULT_DENOM}")
        assert rsp["code"] == 0, rsp["raw_log"]

        rsp = cli.sanction_addresses([target], "e2e", from_="pq", gas=400_000)
        assert rsp["code"] == 0, rsp["raw_log"]
        rsp = cli.transfer("sanctioned", COMMUNITY, f"1{DEFAULT_DENOM}")
        assert "is blacklisted" in rsp["raw_log"], rsp


@pytest.mark.slow
class TestConsensusKey:
    "Validators on ML-DSA-65 consensus keys."

    def test_rotate(self, custom_mantra, tmp_path):
        "A validator moves from ed25519 to ML-DSA-65 and keeps signing."
        c = custom_mantra
        cli = c.cosmos_cli(ROTATED)
        val = cli.address("validator", bech="val")
        pubkey = new_ml_dsa_key(cli, tmp_path / "pq")
        assert pubkey["@type"] == "/cosmos.crypto.mldsa65.PubKey", pubkey

        # governance allows ML-DSA-65, as on a live chain
        rsp = rotate(cli, pubkey)
        assert "validator pubkey type is not supported" in rsp["raw_log"], rsp
        allow_ml_dsa(c, tmp_path)
        params = cli.get_params("consensus")
        assert "ml_dsa_65" in params["validator"]["pub_key_types"]

        rsp = rotate(cli, pubkey)
        assert rsp["code"] == 0, rsp["raw_log"]
        rotation = event_attrs(rsp, "rotate_cons_pubkey")
        assert rotation["fee_burned"] == f"1000000{DEFAULT_DENOM}", rotation

        # one rotation per validator per unbonding period
        rsp = rotate(cli, new_ml_dsa_key(cli, tmp_path / "pq2"))
        assert "max consensus pubkey rotations" in rsp["raw_log"], rsp

        # staking and cometbft switch to the new key two blocks after the rotation
        wait_for_block(cli, int(rotation["apply_height"]))
        assert cli.validator(val)["consensus_pubkey"]["value"] == pubkey["key"]
        comet = comet_validator(cli, pubkey)
        assert "MlDsa65" in comet["pub_key"]["type"], comet

        # the node signs with the new key once it restarts with it
        use_consensus_key(c, ROTATED, tmp_path / "pq")
        assert_signs_with_ml_dsa(c.cosmos_cli(0), comet["address"])

    def test_join(self, custom_mantra, tmp_path):
        "A validator joins with ML-DSA-65 consensus and operator keys."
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
        options = {"moniker": "ml-dsa", "pubkey": pubkey}
        rsp = cli.create_validator(f"{staked}{DEFAULT_DENOM}", options, **gas)
        assert rsp["code"] == 0, rsp["raw_log"]
        rsp = cli.edit_validator(new_moniker="ml-dsa operator", **gas)
        assert rsp["code"] == 0, rsp["raw_log"]
        val = cli.address("validator", bech="val")
        rsp = cli.withdraw_rewards(val, from_="validator", **gas)
        assert rsp["code"] == 0, rsp["raw_log"]
        assert cli0.validator(val)["description"]["moniker"] == "ml-dsa operator"
        assert_signs_with_ml_dsa(cli0, comet_validator(cli0, pubkey)["address"])

    def test_slash(self, slashing_mantra, tmp_path):
        "An ML-DSA-65 validator is slashed for downtime, unjails, then double-signs."
        c, cli0 = slashing_mantra, slashing_mantra.cosmos_cli()
        allow_ml_dsa(c, tmp_path)
        pubkey = rotate_to_ml_dsa(c, JAILED_NODE_INDEX, tmp_path / "pq")
        cli = c.cosmos_cli(JAILED_NODE_INDEX)

        def signing_info():
            args = ("q", "slashing", "signing-info", json.dumps(pubkey))
            out = cli0.raw(*args, **cli0.get_base_kwargs())
            return json.loads(out)["val_signing_info"]

        jail_target_and_assert_slashed(c, cli0, cli.address("validator", bech="val"))
        c.supervisorctl("start", JAILED_NODE_NAME)
        wait_for_port(ports.rpc_port(c.base_port(JAILED_NODE_INDEX)))
        wait_for_block_time(cli0, isoparse(signing_info()["jailed_until"]))
        rsp = cli.unjail("validator", gas_prices=DEFAULT_GAS_PRICE)
        assert rsp["code"] == 0, rsp["raw_log"]
        assert_signs_with_ml_dsa(cli0, comet_validator(cli0, pubkey)["address"])

        # a second node with the same key
        add_node(c, tmp_path / "pq", "double")
        wait_for_fn(
            "tombstoning", lambda: signing_info().get("tombstoned"), timeout=120
        )

    def test_evm_tx_while_rotating(self, rotation_mantra, tmp_path):
        """
        The only validator rotates to a key on another node, which then proposes
        the block the rotation applies in; EVM txs there execute (cosmos/evm#1417).
        """
        c, cli = rotation_mantra, rotation_mantra.cosmos_cli()
        allow_ml_dsa(c, tmp_path)
        pubkey = new_ml_dsa_key(cli, tmp_path / "pq")
        wait_for_block(add_node(c, tmp_path / "pq", "rotated"), cli.block_height())
        rsp = rotate(cli, pubkey)
        assert rsp["code"] == 0, rsp["raw_log"]
        apply = int(event_attrs(rsp, "rotate_cons_pubkey")["apply_height"])

        w3, txs = c.w3, []
        nonce = w3.eth.get_transaction_count(ADDRS["community"])
        # fees set upfront: filling them reads the latest block, which JSON-RPC
        # fails to serve until the tx indexer catches up with it
        fees = {"gas": 21000, "gasPrice": 2 * w3.eth.gas_price}
        while w3.eth.block_number < apply:
            tx = {"to": ADDRS["signer1"], "value": 1, "nonce": nonce + len(txs)}
            raw = sign_transaction(w3, tx | fees).raw_transaction
            txs.append(w3.eth.send_raw_transaction(raw))
            time.sleep(0.2)
        receipts = [w3.eth.wait_for_transaction_receipt(tx, timeout=30) for tx in txs]
        assert all(r.status == 1 for r in receipts)
        assert apply in {r.blockNumber for r in receipts}
