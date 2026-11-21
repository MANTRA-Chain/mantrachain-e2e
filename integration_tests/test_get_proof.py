from .utils import ADDRS, wait_for_new_blocks

# cosmos/evm caps the storage keys of one eth_getProof call (GHSA-wprr-wxv3-pj87).
MAX_GET_PROOF_KEYS = 1024


def _storage_keys(n):
    return ["0x" + f"{i:064x}" for i in range(n)]


def test_get_proof_storage_key_cap(mantra):
    """eth_getProof must reject more than 1024 storage keys (GHSA-wprr-wxv3-pj87).

    An unpatched node builds a proof for every requested key, so one
    unauthenticated request could exhaust its memory; the fix caps the count.
    """
    w3 = mantra.w3
    addr = ADDRS["validator"]
    # proofs are unavailable at height <= 2, so wait past it before querying
    wait_for_new_blocks(mantra.cosmos_cli(), 3)
    # GetProof takes "latest" (-2) as the height itself, so name a block
    block = hex(w3.eth.block_number)

    # at the cap the request is served
    rsp = w3.provider.make_request(
        "eth_getProof", [addr, _storage_keys(MAX_GET_PROOF_KEYS), block]
    )
    assert "result" in rsp, rsp
    assert len(rsp["result"]["storageProof"]) == MAX_GET_PROOF_KEYS

    # one key over the cap is rejected before any proof is built
    rsp = w3.provider.make_request(
        "eth_getProof", [addr, _storage_keys(MAX_GET_PROOF_KEYS + 1), block]
    )
    assert "error" in rsp, rsp
    assert "storage keys" in rsp["error"]["message"], rsp["error"]
