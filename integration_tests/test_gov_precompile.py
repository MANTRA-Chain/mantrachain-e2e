import json
from dataclasses import dataclass

import pytest
from eth_contract.contract import Contract

from .utils import (
    ACCOUNTS,
    DEFAULT_DENOM,
    WEI_PER_DENOM,
    build_contract,
    eth_to_bech32,
    module_address,
    send_transaction_async,
)


@dataclass
class ProposalData:
    id: int
    messages: tuple
    status: int
    finalTallyResult: tuple
    submitTime: int
    depositEndTime: int
    totalDeposit: tuple
    votingStartTime: int
    votingEndTime: int
    metadata: str
    title: str
    summary: str
    proposer: str

    @classmethod
    def from_tuple(cls, t):
        return cls(*t)


PRECOMPILE = Contract(build_contract("IGov")["abi"])
GET_DEPOSIT = PRECOMPILE.fns.getDeposit
GOV = "0x0000000000000000000000000000000000000805"
gas = 400_000


pytestmark = pytest.mark.asyncio


def proposal_blob(title, summary, *messages):
    """Encode a proposal for submitProposal.

    Since evm v0.6.6-rc12 each message must be the codec's own JSON for it:
    compact, with every field present and in proto declaration order.
    """
    proposal = {"title": title, "summary": summary, "messages": list(messages)}
    return json.dumps(proposal, separators=(",", ":")).encode()


SET_SEND_ENABLED = {
    "@type": "/cosmos.bank.v1beta1.MsgSetSendEnabled",
    "authority": module_address("gov"),
    "send_enabled": [{"denom": DEFAULT_DENOM, "enabled": True}],
    "use_default_for": [],
}


async def test_gov_proposal(mantra):
    w3 = mantra.async_w3
    acct = ACCOUNTS["community"]
    voter = ACCOUNTS["signer1"]
    deposit = [(DEFAULT_DENOM, WEI_PER_DENOM)]
    res = await PRECOMPILE.fns.submitProposal(
        acct.address, proposal_blob("test", "test", SET_SEND_ENABLED), deposit
    ).transact(w3, acct, to=GOV, gas=gas)
    assert res.status == 1
    pid = int.from_bytes(res.logs[0].data, "big")
    assert pid > 0

    await PRECOMPILE.fns.deposit(voter.address, pid, deposit).transact(
        w3, voter, to=GOV, gas=gas
    )
    weighted_options = [
        (1, "0.5"),  # yes
        (3, "0.3"),  # no
        (2, "0.2"),  # abstain
    ]
    await PRECOMPILE.fns.voteWeighted(
        voter.address, pid, weighted_options, ""
    ).transact(w3, voter, to=GOV, gas=gas)

    prop = ProposalData.from_tuple(
        await PRECOMPILE.fns.getProposal(pid).call(w3, to=GOV)
    )
    assert prop.id == pid and prop.title == "test"

    vote = await PRECOMPILE.fns.getVote(pid, voter.address).call(w3, to=GOV)
    assert vote[0] == pid and vote[1].lower() == voter.address.lower()

    proposer_deposit = await GET_DEPOSIT(pid, acct.address).call(w3, to=GOV)
    assert (
        proposer_deposit[0] == pid
        and proposer_deposit[1].lower() == acct.address.lower()
    )

    voter_deposit = await GET_DEPOSIT(pid, voter.address).call(w3, to=GOV)
    assert voter_deposit[0] == pid and voter_deposit[1].lower() == voter.address.lower()

    tally = await PRECOMPILE.fns.getTallyResult(pid).call(w3, to=GOV)
    assert len(tally) >= 4

    res = await PRECOMPILE.fns.cancelProposal(acct.address, pid).transact(
        w3, acct, to=GOV, gas=gas
    )
    assert res.status == 1
    assert res.logs[0].topics[0] == PRECOMPILE.events.CancelProposal.topic


async def test_gov_tally_tx_keeps_votes(mantra):
    """getTallyResult must not erase votes (GHSA-jm8v-28c7-5pf6, evm v0.6.6-rc11).

    The SDK gov keeper's Tally deletes a proposal's votes as it counts them.
    Unpatched, calling the gov precompile's getTallyResult from a state-committing
    EVM tx committed that deletion, so one tx could wipe the votes of a live
    proposal; the fix runs the tally against a snapshot that is reverted.
    """
    w3 = mantra.async_w3
    proposer = ACCOUNTS["community"]
    voter = ACCOUNTS["signer1"]
    attacker = ACCOUNTS["signer2"]
    deposit = [(DEFAULT_DENOM, WEI_PER_DENOM)]
    blob = proposal_blob("tally regression", "tally regression", SET_SEND_ENABLED)

    res = await PRECOMPILE.fns.submitProposal(proposer.address, blob, deposit).transact(
        w3, proposer, to=GOV, gas=gas
    )
    assert res.status == 1
    pid = int.from_bytes(res.logs[0].data, "big")

    # a second deposit reaches the min deposit and opens the voting period
    await PRECOMPILE.fns.deposit(voter.address, pid, deposit).transact(
        w3, voter, to=GOV, gas=gas
    )
    await PRECOMPILE.fns.voteWeighted(voter.address, pid, [(1, "1.0")], "").transact(
        w3, voter, to=GOV, gas=gas
    )
    prop = ProposalData.from_tuple(
        await PRECOMPILE.fns.getProposal(pid).call(w3, to=GOV)
    )
    # the tally only deletes votes while the proposal is open (2 = voting period)
    assert prop.status == 2, f"not in voting period: {prop.status}"

    # the exploit: run the read-only tally from a state-committing tx
    res = await PRECOMPILE.fns.getTallyResult(pid).transact(
        w3, attacker, to=GOV, gas=gas
    )
    assert res.status == 1

    try:
        vote = await PRECOMPILE.fns.getVote(pid, voter.address).call(w3, to=GOV)
    except Exception as e:  # unpatched: the vote is gone, so the query reverts
        raise AssertionError(f"getTallyResult tx erased the vote: {e}") from e
    assert (
        vote[0] == pid and vote[1].lower() == voter.address.lower()
    ), f"getTallyResult tx erased the vote: {vote}"

    await PRECOMPILE.fns.cancelProposal(proposer.address, pid).transact(
        w3, proposer, to=GOV, gas=gas
    )


async def test_gov_rejects_ambiguous_oneof(mantra):
    """A message setting two members of a oneof is refused (GHSA-r4w8-cwq3-38v3).

    jsonpb keeps one of them at random, so validators could decode the same
    proposal into different messages and fork. Fixed in evm v0.6.6-rc12.
    """
    w3 = mantra.async_w3
    acct = ACCOUNTS["community"]
    val = mantra.cosmos_cli().validators()[0]["operator_address"]
    deposit = [(DEFAULT_DENOM, WEI_PER_DENOM)]

    def stake_grant(*lists):
        "lists are members of the StakeAuthorization validators oneof"
        return {
            "@type": "/cosmos.authz.v1beta1.MsgGrant",
            "granter": module_address("gov"),
            "grantee": eth_to_bech32(acct.address),
            "grant": {
                "authorization": {
                    "@type": "/cosmos.staking.v1beta1.StakeAuthorization",
                    "max_tokens": None,
                    **{name: {"address": [val]} for name in lists},
                    "authorization_type": "AUTHORIZATION_TYPE_DELEGATE",
                },
                "expiration": "2030-01-01T00:00:00Z",
            },
        }

    async def submit(msg):
        blob = proposal_blob("grant", "grant", msg)
        fn = PRECOMPILE.fns.submitProposal(acct.address, blob, deposit)
        return await fn.call(w3, to=GOV, **{"from": acct.address})

    assert await submit(stake_grant("allow_list")) > 0
    with pytest.raises(Exception, match="invalid proposal message"):
        await submit(stake_grant("allow_list", "deny_list"))


async def test_gov_failed_submit_charges_gas(mantra):
    """A failed precompile call pays for its work (GHSA-qcm4-6mc8-8gwc).

    Unpatched, a stateful precompile refunded all the gas of a native action
    that failed, so the chain could be made to work for free. Here
    submitProposal stores a 9 KB proposal, then fails on a deposit the proposer
    cannot pay. Fixed in evm v0.6.6-rc13.
    """
    w3 = mantra.async_w3
    proposer = ACCOUNTS["signer2"]
    blob = proposal_blob("gas", "x" * 9000, SET_SEND_ENABLED)
    deposit = [(DEFAULT_DENOM, 10**30)]

    async def gas_used(claimed_proposer):
        fn = PRECOMPILE.fns.submitProposal(claimed_proposer, blob, deposit)
        res = await send_transaction_async(
            w3, proposer, check=False, to=GOV, data=fn.data, gas=3_000_000
        )
        assert res.status == 0, "submitProposal should fail"
        return res.gasUsed

    # claiming another proposer fails before anything is stored
    baseline = await gas_used(ACCOUNTS["signer1"].address)
    store_cost = await gas_used(proposer.address) - baseline
    assert store_cost > 500_000, f"storing the proposal cost {store_cost} gas"
