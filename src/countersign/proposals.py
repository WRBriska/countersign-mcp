"""Proposals and approvals for M0.

Held in memory, so this works on exactly one instance and forgets everything on restart.
M3 replaces it with Postgres. The rules on who may approve are the part meant to last.
"""

import hashlib
import json
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

from countersign.identity import Caller

LIFETIME_SECONDS = 24 * 3600
MAX_PROPOSALS = 5_000
DEMO_ID = re.compile(r"prop_demo_[1-9]")


class Status(StrEnum):
    AWAITING = "awaiting_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"
    SUCCEEDED = "succeeded"


class NotAllowed(Exception):
    """The caller may not see or decide this proposal."""


class NotOpen(Exception):
    """The proposal can no longer be decided, or is not the one that was shown."""


@dataclass
class Proposal:
    proposal_id: str
    owner: Caller
    ref: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    payment_id: str = "pay_8841"
    order: str = "8841"
    amount_minor: int = 18_200
    currency: str = "USD"
    reason: str = "Damaged on arrival"
    clause: str = "Refund policy v3, section 4.2: damaged goods, 60 days from purchase"
    status: Status = Status.AWAITING
    expires_at: float = 0.0
    approved_by: str | None = None
    receipt: str | None = None

    @property
    def amount(self) -> str:
        return f"{self.amount_minor / 100:,.2f} {self.currency}"

    @property
    def digest(self) -> str:
        """Pins an approval to exactly what the approver was shown."""
        shown = [
            self.proposal_id,
            self.payment_id,
            self.amount_minor,
            self.currency,
            self.reason,
            self.clause,
        ]
        return hashlib.sha256(json.dumps(shown).encode()).hexdigest()


def same_person(a: Caller, b: Caller) -> bool:
    return (a.issuer, a.subject, a.tenant_id) == (b.issuer, b.subject, b.tenant_id)


class ProposalStore:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._by_ref: dict[str, Proposal] = {}
        self._by_owner: dict[tuple[str, str, str, str], str] = {}

    def _refresh(self, proposal: Proposal) -> Proposal:
        if (
            proposal.status in (Status.AWAITING, Status.APPROVED)
            and self._clock() >= proposal.expires_at
        ):
            proposal.status = Status.EXPIRED
        return proposal

    def for_caller(self, caller: Caller, proposal_id: str) -> Proposal | None:
        """Each caller gets their own copy of the demo proposals. Unknown IDs return None."""
        if not DEMO_ID.fullmatch(proposal_id):
            return None
        key = (caller.issuer, caller.tenant_id, caller.subject, proposal_id)
        if ref := self._by_owner.get(key):
            return self._refresh(self._by_ref[ref])
        if len(self._by_ref) >= MAX_PROPOSALS:
            oldest = next(iter(self._by_ref.values()))
            o = oldest.owner
            del self._by_ref[oldest.ref]
            del self._by_owner[(o.issuer, o.tenant_id, o.subject, oldest.proposal_id)]
        proposal = Proposal(proposal_id, caller, expires_at=self._clock() + LIFETIME_SECONDS)
        self._by_ref[proposal.ref] = proposal
        self._by_owner[key] = proposal.ref
        return proposal

    def for_review(self, caller: Caller, ref: str) -> Proposal:
        """Only the person who asked may open the link. A wrong link and a wrong person look alike.

        This is the phishing defence the MCP spec requires for approval links.
        """
        proposal = self._by_ref.get(ref)
        if proposal is None or not same_person(caller, proposal.owner):
            raise NotAllowed
        return self._refresh(proposal)

    def decide(self, caller: Caller, ref: str, digest: str, approve: bool) -> Proposal:
        proposal = self.for_review(caller, ref)
        if caller.role == "viewer":
            raise NotAllowed
        if proposal.status is not Status.AWAITING or not secrets.compare_digest(
            digest.encode(), proposal.digest.encode()
        ):
            raise NotOpen
        proposal.status = Status.APPROVED if approve else Status.REJECTED
        proposal.approved_by = caller.subject if approve else None
        return proposal

    def execute(self, proposal: Proposal) -> Proposal:
        """Run an approved proposal once. Repeat calls return the first receipt."""
        self._refresh(proposal)
        if proposal.status is Status.APPROVED:
            proposal.receipt = f"sim_re_{secrets.token_hex(8)}"
            proposal.status = Status.SUCCEEDED
        return proposal
