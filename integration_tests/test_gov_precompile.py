import json
from dataclasses import dataclass

import pytest
from eth_contract.contract import Contract

from .utils import (
    ACCOUNTS,
    DEFAULT_DENOM,
    WEI_PER_DENOM,
    build_contract,
    module_address,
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


async def test_gov_proposal(mantra):
    w3 = mantra.async_w3
    acct = ACCOUNTS["community"]
    voter = ACCOUNTS["signer1"]
    msg = {
        "@type": "/cosmos.bank.v1beta1.MsgSetSendEnabled",
        "authority": module_address("gov"),
        "send_enabled": [{"denom": DEFAULT_DENOM, "enabled": True}],
    }
    proposal = {
        "title": "test",
        "summary": "test",
        "deposit": f"1{DEFAULT_DENOM}",
        "messages": [msg],
    }
    deposit = [(DEFAULT_DENOM, WEI_PER_DENOM)]
    res = await PRECOMPILE.fns.submitProposal(
        acct.address, json.dumps(proposal).encode(), deposit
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
    assert prop.id == pid and prop.title == proposal["title"]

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
    proposal = {
        "title": "tally regression",
        "summary": "tally regression",
        "deposit": f"1{DEFAULT_DENOM}",
        "messages": [
            {
                "@type": "/cosmos.bank.v1beta1.MsgSetSendEnabled",
                "authority": module_address("gov"),
                "send_enabled": [{"denom": DEFAULT_DENOM, "enabled": True}],
            }
        ],
    }

    res = await PRECOMPILE.fns.submitProposal(
        proposer.address, json.dumps(proposal).encode(), deposit
    ).transact(w3, proposer, to=GOV, gas=gas)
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
