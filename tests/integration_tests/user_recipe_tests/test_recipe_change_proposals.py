"""Change proposals for locked (protected) recipes.

Covers:
- two members of one group submitting proposals for the same locked recipe
- an admin editing the recipe directly first, which bumps the version and stale-expires
  pending proposals so an expired proposal can never overwrite the later edit
- admin accept/reject, member withdrawal, and the diff view
- group isolation: a user in another group can't see proposals or the group's data
- unlocked recipes keep the original direct-edit flow
"""

from fastapi.testclient import TestClient
from pytest import fixture
from sqlalchemy.orm import Session

from mealie.repos.all_repositories import get_repositories
from mealie.schema.recipe.recipe_change_proposal import ChangeProposalStatus
from tests.fixtures.fixture_users import build_unique_user
from tests.utils import api_routes
from tests.utils.factories import random_string
from tests.utils.fixture_schemas import TestUser


@fixture(scope="module")
def group_admin(session: Session, api_client: TestClient, user_tuple: list[TestUser]) -> TestUser:
    """An admin in the same group as `user_tuple`, so review routes resolve within the group."""
    admin = build_unique_user(session, random_string(12), api_client)
    unscoped = get_repositories(session, group_id=None, household_id=None)
    unscoped.users.patch(
        admin.user_id,
        {"admin": True, "group_id": user_tuple[0]._group_id, "household_id": user_tuple[0]._household_id},
    )
    return admin


def _create_locked_recipe(api_client: TestClient, owner: TestUser) -> dict:
    name = random_string()
    response = api_client.post(api_routes.recipes, json={"name": name}, headers=owner.token)
    assert response.status_code == 201
    recipe = api_client.get(f"{api_routes.recipes}/{name}", headers=owner.token).json()
    recipe["settings"]["locked"] = True
    response = api_client.put(f"{api_routes.recipes}/{name}", json=recipe, headers=owner.token)
    assert response.status_code == 200
    return response.json()


def _proposal_payload(recipe: dict, *, description: str) -> dict:
    # A proposal carries a full recipe draft based on the current official recipe.
    draft = {k: v for k, v in recipe.items() if k not in ("version", "comments")}
    draft["description"] = description
    return {"recipeId": str(recipe["id"]), "proposedRecipe": draft}


def test_unlocked_recipe_keeps_direct_edit_flow(api_client: TestClient, user_tuple: list[TestUser]):
    usr_1, usr_2 = user_tuple
    name = random_string()
    api_client.post(api_routes.recipes, json={"name": name}, headers=usr_1.token)
    recipe = api_client.get(f"{api_routes.recipes}/{name}", headers=usr_1.token).json()
    assert recipe["settings"]["locked"] is False

    # Non-owner members still edit unlocked recipes directly, without a proposal.
    recipe["description"] = "direct edit"
    response = api_client.put(f"{api_routes.recipes}/{name}", json=recipe, headers=usr_2.token)
    assert response.status_code == 200

    # And proposing against an unlocked recipe is refused.
    payload = _proposal_payload(recipe, description="nope")
    response = api_client.post(api_routes.recipes_change_proposals, json=payload, headers=usr_2.token)
    assert response.status_code == 403


def test_two_members_can_propose_and_owner_cannot(
    api_client: TestClient, user_tuple: list[TestUser], group_admin: TestUser
):
    usr_1, usr_2 = user_tuple
    # The recipe is owned by the group admin, so both test users are ordinary members.
    recipe = _create_locked_recipe(api_client, group_admin)

    # The owner cannot propose; admins can edit locked recipes directly.
    response = api_client.post(
        api_routes.recipes_change_proposals,
        json=_proposal_payload(recipe, description="owner attempt"),
        headers=group_admin.token,
    )
    assert response.status_code == 403

    # Two distinct members each submit a proposal based on the same current version.
    p1 = api_client.post(
        api_routes.recipes_change_proposals,
        json=_proposal_payload(recipe, description="member one edit"),
        headers=usr_1.token,
    )
    assert p1.status_code == 201
    p1_data = p1.json()
    assert p1_data["status"] == ChangeProposalStatus.pending
    assert p1_data["recipeVersion"] == recipe["version"]
    assert p1_data["user"]["id"] == str(usr_1.user_id)

    p2 = api_client.post(
        api_routes.recipes_change_proposals,
        json=_proposal_payload(recipe, description="member two edit"),
        headers=usr_2.token,
    )
    assert p2.status_code == 201
    assert p2.json()["user"]["id"] == str(usr_2.user_id)

    # Both proposals are listed within the group, scoped to the recipe.
    listing = api_client.get(
        api_routes.recipes_change_proposals,
        params={"recipe_id": str(recipe["id"])},
        headers=usr_1.token,
    )
    assert listing.status_code == 200
    items = listing.json()
    assert len(items) == 2
    assert {item["user"]["id"] for item in items} == {str(usr_1.user_id), str(usr_2.user_id)}
    for item in items:
        assert item["recipeId"] == str(recipe["id"])


def test_non_admin_cannot_review(api_client: TestClient, user_tuple: list[TestUser]):
    usr_1, usr_2 = user_tuple
    recipe = _create_locked_recipe(api_client, usr_1)
    proposal = api_client.post(
        api_routes.recipes_change_proposals,
        json=_proposal_payload(recipe, description="x"),
        headers=usr_2.token,
    ).json()

    response = api_client.post(
        api_routes.recipes_change_proposals_proposal_id_accept(proposal["id"]),
        json={},
        headers=usr_2.token,
    )
    assert response.status_code == 403

    response = api_client.post(
        api_routes.recipes_change_proposals_proposal_id_reject(proposal["id"]),
        json={},
        headers=usr_1.token,
    )
    assert response.status_code == 403


def test_admin_accept_applies_and_bumps_version(
    api_client: TestClient, user_tuple: list[TestUser], group_admin: TestUser
):
    usr_1, usr_2 = user_tuple
    recipe = _create_locked_recipe(api_client, usr_1)
    start_version = recipe["version"]

    proposal = api_client.post(
        api_routes.recipes_change_proposals,
        json=_proposal_payload(recipe, description="accepted change"),
        headers=usr_2.token,
    ).json()

    # The diff endpoint shows the differing field.
    diff = api_client.get(
        api_routes.recipes_change_proposals_proposal_id_diff(proposal["id"]),
        headers=group_admin.token,
    )
    assert diff.status_code == 200
    diff_data = diff.json()
    assert diff_data["isStale"] is False
    assert any(d["field"] == "description" for d in diff_data["diffs"])

    # The site-wide admin can review (admins see every group).
    response = api_client.post(
        api_routes.recipes_change_proposals_proposal_id_accept(proposal["id"]),
        json={"note": "looks good"},
        headers=group_admin.token,
    )
    assert response.status_code == 200
    updated = response.json()
    assert updated["description"] == "accepted change"
    assert updated["version"] == start_version + 1

    # The proposal is now accepted, and the official recipe reflects the change.
    official = api_client.get(f"{api_routes.recipes}/{recipe['slug']}", headers=usr_1.token).json()
    assert official["description"] == "accepted change"
    assert official["version"] == start_version + 1

    review = api_client.get(
        api_routes.recipes_change_proposals_proposal_id(proposal["id"]),
        headers=usr_2.token,
    ).json()
    assert review["status"] == ChangeProposalStatus.accepted
    assert review["reviewNote"] == "looks good"


def test_accepting_one_proposal_stales_the_other(
    api_client: TestClient, user_tuple: list[TestUser], group_admin: TestUser
):
    usr_1, usr_2 = user_tuple
    recipe = _create_locked_recipe(api_client, group_admin)

    first = api_client.post(
        api_routes.recipes_change_proposals,
        json=_proposal_payload(recipe, description="first proposal"),
        headers=usr_1.token,
    ).json()
    second = api_client.post(
        api_routes.recipes_change_proposals,
        json=_proposal_payload(recipe, description="second proposal"),
        headers=usr_2.token,
    ).json()

    response = api_client.post(
        api_routes.recipes_change_proposals_proposal_id_accept(first["id"]),
        json={},
        headers=group_admin.token,
    )
    assert response.status_code == 200
    assert response.json()["description"] == "first proposal"

    # The reviewed proposal is accepted (not swept to stale); the competing one is stale.
    first_view = api_client.get(
        api_routes.recipes_change_proposals_proposal_id(first["id"]), headers=usr_1.token
    ).json()
    second_view = api_client.get(
        api_routes.recipes_change_proposals_proposal_id(second["id"]), headers=usr_2.token
    ).json()
    assert first_view["status"] == ChangeProposalStatus.accepted
    assert second_view["status"] == ChangeProposalStatus.stale

    # The stale proposal cannot be accepted afterwards.
    response = api_client.post(
        api_routes.recipes_change_proposals_proposal_id_accept(second["id"]),
        json={},
        headers=group_admin.token,
    )
    assert response.status_code == 403


def test_admin_direct_edit_stales_pending_proposals(
    api_client: TestClient, user_tuple: list[TestUser], group_admin: TestUser
):
    usr_1, usr_2 = user_tuple
    recipe = _create_locked_recipe(api_client, usr_1)
    start_version = recipe["version"]

    proposal = api_client.post(
        api_routes.recipes_change_proposals,
        json=_proposal_payload(recipe, description="member change"),
        headers=usr_2.token,
    ).json()

    # The admin edits the official recipe directly before reviewing.
    recipe["description"] = "admin got there first"
    response = api_client.put(f"{api_routes.recipes}/{recipe['slug']}", json=recipe, headers=group_admin.token)
    assert response.status_code == 200
    assert response.json()["version"] == start_version + 1

    # The pending proposal has been moved to stale and can no longer be accepted.
    review = api_client.get(
        api_routes.recipes_change_proposals_proposal_id(proposal["id"]),
        headers=usr_2.token,
    ).json()
    assert review["status"] == ChangeProposalStatus.stale

    diff = api_client.get(
        api_routes.recipes_change_proposals_proposal_id_diff(proposal["id"]),
        headers=group_admin.token,
    ).json()
    assert diff["isStale"] is True

    response = api_client.post(
        api_routes.recipes_change_proposals_proposal_id_accept(proposal["id"]),
        json={},
        headers=group_admin.token,
    )
    assert response.status_code == 403

    # The official recipe keeps the admin's edit; the expired proposal never overwrote it.
    official = api_client.get(f"{api_routes.recipes}/{recipe['slug']}", headers=usr_1.token).json()
    assert official["description"] == "admin got there first"

    # The member can base a fresh proposal on the new official version, and that one is accept-able.
    refreshed = api_client.get(f"{api_routes.recipes}/{recipe['slug']}", headers=usr_2.token).json()
    new_proposal = api_client.post(
        api_routes.recipes_change_proposals,
        json=_proposal_payload(refreshed, description="re-based change"),
        headers=usr_2.token,
    )
    assert new_proposal.status_code == 201
    assert new_proposal.json()["recipeVersion"] == start_version + 1

    response = api_client.post(
        api_routes.recipes_change_proposals_proposal_id_accept(new_proposal.json()["id"]),
        json={},
        headers=group_admin.token,
    )
    assert response.status_code == 200
    assert response.json()["description"] == "re-based change"
    assert response.json()["version"] == start_version + 2


def test_reject_and_withdraw_leave_recipe_unchanged(
    api_client: TestClient, user_tuple: list[TestUser], group_admin: TestUser
):
    usr_1, usr_2 = user_tuple
    recipe = _create_locked_recipe(api_client, usr_1)
    original_description = recipe["description"]

    # Rejection path
    to_reject = api_client.post(
        api_routes.recipes_change_proposals,
        json=_proposal_payload(recipe, description="rejected change"),
        headers=usr_2.token,
    ).json()
    response = api_client.post(
        api_routes.recipes_change_proposals_proposal_id_reject(to_reject["id"]),
        json={"note": "no thanks"},
        headers=group_admin.token,
    )
    assert response.status_code == 200
    assert response.json()["status"] == ChangeProposalStatus.rejected

    # Withdrawal path
    to_withdraw = api_client.post(
        api_routes.recipes_change_proposals,
        json=_proposal_payload(recipe, description="withdrawn change"),
        headers=usr_2.token,
    ).json()
    response = api_client.post(
        api_routes.recipes_change_proposals_proposal_id_withdraw(to_withdraw["id"]),
        headers=usr_2.token,
    )
    assert response.status_code == 200
    assert response.json()["status"] == ChangeProposalStatus.withdrawn

    # Another member can't withdraw someone else's proposal.
    other = api_client.post(
        api_routes.recipes_change_proposals,
        json=_proposal_payload(recipe, description="third change"),
        headers=usr_2.token,
    ).json()
    response = api_client.post(
        api_routes.recipes_change_proposals_proposal_id_withdraw(other["id"]),
        headers=usr_1.token,
    )
    assert response.status_code == 403

    # The official recipe is untouched by both rejection and withdrawal.
    official = api_client.get(f"{api_routes.recipes}/{recipe['slug']}", headers=usr_1.token).json()
    assert official["description"] == original_description
    assert official["version"] == recipe["version"]


def test_proposals_are_invisible_to_other_groups(api_client: TestClient, user_tuple: list[TestUser], g2_user: TestUser):
    usr_1, usr_2 = user_tuple
    recipe = _create_locked_recipe(api_client, usr_1)
    proposal = api_client.post(
        api_routes.recipes_change_proposals,
        json=_proposal_payload(recipe, description="secret"),
        headers=usr_2.token,
    ).json()

    # A user from another group can't read the proposal directly.
    response = api_client.get(
        api_routes.recipes_change_proposals_proposal_id(proposal["id"]),
        headers=g2_user.token,
    )
    assert response.status_code == 404

    # And it doesn't appear in their group's listing.
    response = api_client.get(api_routes.recipes_change_proposals, headers=g2_user.token)
    assert response.status_code == 200
    assert response.json() == []

    # They also can't review it.
    response = api_client.post(
        api_routes.recipes_change_proposals_proposal_id_reject(proposal["id"]),
        json={},
        headers=g2_user.token,
    )
    assert response.status_code in (403, 404)


def test_proposal_cannot_target_another_groups_recipe(
    api_client: TestClient, user_tuple: list[TestUser], g2_user: TestUser
):
    usr_1, _ = user_tuple
    recipe = _create_locked_recipe(api_client, usr_1)

    payload = _proposal_payload(recipe, description="cross group attack")
    response = api_client.post(api_routes.recipes_change_proposals, json=payload, headers=g2_user.token)
    # The foreign recipe id isn't visible through the group-scoped recipes repo.
    assert response.status_code == 404
