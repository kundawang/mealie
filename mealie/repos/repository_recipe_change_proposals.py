from datetime import UTC, datetime
from uuid import UUID

from mealie.core import exceptions
from mealie.db.models.recipe.change_proposal import RecipeChangeProposalModel
from mealie.repos.repository_generic import GroupRepositoryGeneric
from mealie.schema.recipe.recipe_change_proposal import (
    TERMINAL_STATUSES,
    ChangeProposalStatus,
    RecipeChangeProposalOut,
)


class RepositoryRecipeChangeProposals(GroupRepositoryGeneric[RecipeChangeProposalOut, RecipeChangeProposalModel]):
    def _get_pending(self, proposal_id: UUID) -> RecipeChangeProposalModel:
        proposal = self._query_one(match_value=proposal_id)
        if ChangeProposalStatus(proposal.status) in TERMINAL_STATUSES:
            raise exceptions.PermissionDenied("This proposal has already been resolved.")
        return proposal

    def set_resolved(
        self,
        proposal_id: UUID,
        *,
        status: ChangeProposalStatus,
        reviewer_id: UUID,
        review_note: str | None,
    ) -> RecipeChangeProposalOut:
        """Write a terminal status without the pending check.

        Used when recording `accepted` after an accept flow, and when force-marking a
        version-mismatched proposal `stale`.
        """
        proposal = self._query_one(match_value=proposal_id)
        proposal.status = status.value
        proposal.review_note = review_note
        proposal.reviewed_by_id = reviewer_id
        proposal.reviewed_at = datetime.now(UTC)
        self.session.commit()
        return self.schema.model_validate(proposal)

    def review(
        self,
        proposal_id: UUID,
        *,
        status: ChangeProposalStatus,
        reviewer_id: UUID,
        review_note: str | None,
    ) -> RecipeChangeProposalOut:
        proposal = self._get_pending(proposal_id)
        proposal.status = status.value
        proposal.review_note = review_note
        proposal.reviewed_by_id = reviewer_id
        proposal.reviewed_at = datetime.now(UTC)
        self.session.commit()
        return self.schema.model_validate(proposal)

    def withdraw(self, proposal_id: UUID, user_id: UUID) -> RecipeChangeProposalOut:
        proposal = self._get_pending(proposal_id)
        if str(proposal.user_id) != str(user_id):
            raise exceptions.PermissionDenied("Only the member who submitted a proposal can withdraw it.")
        proposal.status = ChangeProposalStatus.withdrawn.value
        self.session.commit()
        return self.schema.model_validate(proposal)
