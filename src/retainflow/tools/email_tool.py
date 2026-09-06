"""Draft email and call-script content for retention advisors."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd


@dataclass(frozen=True)
class EmailDraft:
    """Human-reviewable message generated for a retention action."""

    subject: str
    body: str
    channel: str
    requires_human_approval: bool = True


class EmailDraftingTool:
    """Create retention drafts without sending anything automatically."""

    def draft_from_recommendation(self, recommendation: pd.Series) -> EmailDraft:
        """Build a concise advisor message from one recommendation row."""
        first_name = self._required(recommendation, "first_name")
        last_name = self._required(recommendation, "last_name")
        offer = self._required(recommendation, "recommended_offer")
        next_step = self._required(recommendation, "next_best_step")
        channel = self._required(recommendation, "recommended_channel")
        rationale = str(recommendation.get("decision_rationale") or recommendation.get("action_reason") or "")
        review_status = str(recommendation.get("human_review_status") or "PENDING_REVIEW")
        if review_status.upper() == "REJECTED":
            raise ValueError("Cannot draft an email from a rejected recommendation.")

        subject = "Let's review your policy"
        body = (
            f"Hello {first_name} {last_name},\n\n"
            "We would like to review your policy with you to make sure your coverage still "
            "matches your current needs.\n\n"
            f"Recommended offer: {offer}.\n"
            f"Advisor context: {rationale}\n"
            f"Next step: {next_step}\n\n"
            "This message is a draft and must be approved by an advisor before sending."
        )
        return EmailDraft(subject=subject, body=body, channel=str(channel))

    @staticmethod
    def _required(recommendation: pd.Series, field: str) -> str:
        value = recommendation.get(field)
        if value is None or pd.isna(value) or not str(value).strip():
            raise ValueError(f"Cannot draft email: missing required recommendation field '{field}'.")
        return str(value)
