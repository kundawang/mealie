from uuid import UUID

from mealie.core import exceptions
from mealie.lang.providers import Translator
from mealie.repos.all_repositories import get_repositories
from mealie.repos.repository_factory import AllRepositories
from mealie.schema.household.household import HouseholdOut
from mealie.schema.recipe.recipe import RecipeDraft, RecipeOut
from mealie.schema.recipe.recipe_change_proposal import (
    TERMINAL_STATUSES,
    ChangeProposalStatus,
    RecipeChangeFieldDiff,
    RecipeChangeProposalCreate,
    RecipeChangeProposalDiff,
    RecipeChangeProposalOut,
    RecipeChangeProposalReview,
    RecipeChangeProposalSave,
)
from mealie.schema.user.user import PrivateUser
from mealie.services._base_service import BaseService
from mealie.services.recipe.recipe_service import RecipeService

# Top-level fields that describe the recipe content; read-only bookkeeping fields are
# excluded from review diffs because proposals never change them directly.
_DIFF_EXCLUDED_FIELDS = {
    "id",
    "slug",
    "user_id",
    "household_id",
    "group_id",
    "version",
    "rating",
    "image",
    "date_added",
    "date_updated",
    "created_at",
    "updated_at",
    "comments",
}


class RecipeChangeProposalService(BaseService):
    def __init__(
        self,
        repos: AllRepositories,
        user: PrivateUser,
        translator: Translator,
    ) -> None:
        self.repos = repos
        self.user = user
        self.translator = translator
        self.t = translator.t
        # group-scoped, household-agnostic: proposals follow the recipe across households
        self.group_recipes = get_repositories(repos.session, group_id=repos.group_id, household_id=None).recipes
        super().__init__()

    # ---------------------------------------------------------------- helpers

    def _get_recipe(self, recipe_id: UUID) -> RecipeOut:
        recipe = self.group_recipes.get_one(recipe_id, key="id")
        if recipe is None:
            raise exceptions.NoEntryFound("Recipe not found.")
        return recipe

    def _get_proposal(self, proposal_id: UUID) -> RecipeChangeProposalOut:
        proposal = self.repos.recipe_change_proposals.get_one(proposal_id)
        if proposal is None:
            raise exceptions.NoEntryFound("Change proposal not found.")
        return proposal

    @staticmethod
    def _is_locked(recipe: RecipeOut) -> bool:
        return bool(recipe.settings.locked)

    def _require_admin(self) -> None:
        if not self.user.admin:
            raise exceptions.PermissionDenied("Only an admin can review change proposals.")

    def _build_diffs(self, current: RecipeOut, proposal: RecipeChangeProposalOut) -> list[RecipeChangeFieldDiff]:
        current_data = current.model_dump(mode="json")
        proposed_data = proposal.proposed_recipe
        diffs: list[RecipeChangeFieldDiff] = []
        for field in sorted(set(current_data) | set(proposed_data)):
            if field in _DIFF_EXCLUDED_FIELDS:
                continue
            current_value = current_data.get(field)
            proposed_value = proposed_data.get(field)
            if current_value != proposed_value:
                diffs.append(RecipeChangeFieldDiff(field=field, current=current_value, proposed=proposed_value))
        return diffs

    # ---------------------------------------------------------------- actions

    def create_proposal(self, data: RecipeChangeProposalCreate) -> RecipeChangeProposalOut:
        recipe = self._get_recipe(data.recipe_id)

        if not self._is_locked(recipe):
            raise exceptions.PermissionDenied(
                "Change proposals are only available on locked recipes; edit this recipe directly."
            )

        if self.user.admin or recipe.user_id == self.user.id:
            raise exceptions.PermissionDenied(
                "Admins and recipe owners can edit locked recipes directly instead of proposing changes."
            )

        # A proposal is a full-recipe draft, like the PUT route. Bookkeeping fields are
        # pinned to the live recipe so an accepted proposal can't move ownership or the id.
        draft = data.proposed_recipe
        draft.id = recipe.id
        draft.user_id = recipe.user_id
        draft.household_id = recipe.household_id
        draft.group_id = recipe.group_id
        draft.slug = recipe.slug
        if draft.settings is not None:
            # Members cannot change the protected status through a proposal
            draft.settings.locked = True

        save_data = RecipeChangeProposalSave(
            recipe_id=recipe.id,
            recipe_version=recipe.version,
            proposed_recipe=draft.model_dump(mode="json"),
            note=data.note,
            user_id=self.user.id,
        )
        return self.repos.recipe_change_proposals.create(save_data)

    def get_proposal(self, proposal_id: UUID) -> RecipeChangeProposalOut:
        return self._get_proposal(proposal_id)

    def get_diff(self, proposal_id: UUID) -> RecipeChangeProposalDiff:
        proposal = self._get_proposal(proposal_id)
        current = self._get_recipe(proposal.recipe_id)
        is_stale = proposal.recipe_version != current.version or proposal.status == ChangeProposalStatus.stale
        return RecipeChangeProposalDiff(
            proposal=proposal,
            current_recipe=current,
            diffs=self._build_diffs(current, proposal),
            is_stale=is_stale,
        )

    def get_all(
        self, recipe_id: UUID | None = None, status: ChangeProposalStatus | None = None
    ) -> list[RecipeChangeProposalOut]:
        filters: dict[str, UUID | str] = {}
        if recipe_id is not None:
            filters["recipe_id"] = recipe_id
        if status is not None:
            filters["status"] = status.value
        return self.repos.recipe_change_proposals.multi_query(filters, order_by="created_at")

    def accept_proposal(self, proposal_id: UUID, review: RecipeChangeProposalReview) -> RecipeOut:
        self._require_admin()
        proposal = self._get_proposal(proposal_id)

        if proposal.status in TERMINAL_STATUSES:
            raise exceptions.PermissionDenied("This proposal has already been resolved.")

        recipe = self._get_recipe(proposal.recipe_id)

        # Re-validate at accept time: the member must still be in this group, and the
        # recipe must still be the version the proposal was based on.
        submitter = self.repos.users.get_one(proposal.user_id)
        if submitter is None or str(submitter.group_id) != str(recipe.group_id):
            raise exceptions.PermissionDenied("The proposal's author no longer has access to this group.")

        if proposal.recipe_version != recipe.version:
            self.repos.recipe_change_proposals.set_resolved(
                proposal_id,
                status=ChangeProposalStatus.stale,
                reviewer_id=self.user.id,
                review_note=review.note,
            )
            raise exceptions.PermissionDenied(
                "The recipe changed after this proposal was submitted, so the proposal is stale and was not applied."
            )

        if not self._is_locked(recipe):
            raise exceptions.PermissionDenied("The recipe is no longer locked, so this proposal cannot be applied.")

        draft = RecipeDraft.model_validate(proposal.proposed_recipe)
        # The admin's own update path applies every check (recursive links, assets, slug,
        # ownership) and bumps the version. This proposal stays `pending` through the update
        # (the repo excludes it from the staling sweep) and is marked `accepted` right after.
        household: HouseholdOut = self.repos.households.get_one(self.user.household_id)
        recipe_service = RecipeService(self.repos, self.user, household, translator=self.translator)
        updated = recipe_service.update_one(recipe.slug, draft, exclude_proposal_id=proposal_id)

        # Record the decision against the proposal the admin actually reviewed.
        self.repos.recipe_change_proposals.set_resolved(
            proposal_id,
            status=ChangeProposalStatus.accepted,
            reviewer_id=self.user.id,
            review_note=review.note,
        )
        return updated

    def reject_proposal(self, proposal_id: UUID, review: RecipeChangeProposalReview) -> RecipeChangeProposalOut:
        self._require_admin()
        # The official recipe is never touched by a rejection.
        return self.repos.recipe_change_proposals.review(
            proposal_id,
            status=ChangeProposalStatus.rejected,
            reviewer_id=self.user.id,
            review_note=review.note,
        )

    def withdraw_proposal(self, proposal_id: UUID) -> RecipeChangeProposalOut:
        proposal = self._get_proposal(proposal_id)
        if proposal.user_id != self.user.id:
            raise exceptions.PermissionDenied("Only the member who submitted a proposal can withdraw it.")
        # Withdrawal never changes the official recipe.
        return self.repos.recipe_change_proposals.withdraw(proposal_id, self.user.id)
