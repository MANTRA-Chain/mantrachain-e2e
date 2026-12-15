import pytest
import requests
from pystarport import ports

from .cosmoscli import CosmosCLI

# mainnet block 3103119 (Connect oracle era): 1st tx is the injected vote
# extensions, indexed with a parse error, 2nd is a regular bank send.
ARCHIVE_RPC = "https://rpc.archive.mantrachain.io"
EVENTS = "tx.height=3103119"
MEMO = "connect oracle vote extensions (injected by proposer, not a user tx)"


def test_vote_extension_txs(request, mantra, tmp_path):
    "tx queries return the pseudo-tx of an oracle-era block as a placeholder tx"
    if request.config.getoption("chain_config") != "mantrachaind":
        pytest.skip("only mantrachaind decodes the pseudo-tx as a placeholder")
    archive = CosmosCLI(tmp_path, ARCHIVE_RPC, "mantrachaind", "mantra-1")

    # the cli neither leaves the pseudo-tx out nor fails on it
    rsp = archive.tx_search(EVENTS)
    pseudo, bank = rsp["txs"]
    assert (pseudo["code"], pseudo["raw_log"]) == (2, "tx parse error")
    body = pseudo["tx"]["body"]
    assert (body["memo"], body["messages"]) == (MEMO, [])
    assert pseudo["tx"]["signatures"] == []
    assert bank["tx"]["body"]["messages"][0]["@type"] == "/cosmos.bank.v1beta1.MsgSend"
    assert archive._query("tx", pseudo["txhash"]) == pseudo

    # a node's tx service decodes it the same way
    tx_bytes = archive.tx_search_rpc(EVENTS)[0]["tx"]
    api = f"http://127.0.0.1:{ports.api_port(mantra.base_port(0))}"
    rsp = requests.post(f"{api}/cosmos/tx/v1beta1/decode", json={"tx_bytes": tx_bytes})
    assert rsp.json()["tx"]["body"] == body
