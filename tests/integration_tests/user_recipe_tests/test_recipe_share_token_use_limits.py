"""Verification tests for optional access-count limits on recipe share tokens.

The product requirement: a family can share a private recipe through a link that
may be opened at most N times. The counter is decremented atomically once per
complete recipe read (the ``/api/recipes/shared/{token}`` JSON read); image and
other media requests are separate endpoints and never count. Concurrent visitors
cannot overshoot the limit; expiry and creator revocation take effect at once;
the creator sees the remaining count; anonymous visitors receive either the
recipe or one identical opaque 404 for every failure; tokens without a limit
keep the historical unlimited behavior.
"""

import threading
import time
from collections.abc import Generator
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from mealie.db.db_setup import SessionLocal
from mealie.db.models.recipe.shared import RecipeShareTokenModel
from mealie.repos.all_repositories import get_repositories
from mealie.schema.recipe.recipe_share_token import RecipeShareTokenSave
from tests.utils import api_routes
from tests.utils.factories import random_string
from tests.utils.fixture_schemas import TestUser


@pytest.fixture(scope="function")
def shared_recipe(api_client: TestClient, unique_user: TestUser) -> Generator[dict]:
    # POST /api/recipes returns the new recipe's slug as a JSON string.
    create_response = api_client.post(
        api_routes.recipes, json={"name": random_string(length=20)}, headers=unique_user.token
    )
    assert create_response.status_code == 201, create_response.text
    slug = create_response.json()

    response = api_client.get(api_routes.recipes_slug(slug), headers=unique_user.token)
    assert response.status_code == 200, response.text
    recipe = response.json()
    assert recipe["slug"] == slug

    yield recipe

    session = SessionLocal()
    try:
        repo = get_repositories(session, group_id=None, household_id=None).recipes
        with suppress(Exception):
            repo.delete(recipe["id"])
    finally:
        session.close()


def create_share_token(
    api_client: TestClient,
    unique_user: TestUser,
    recipe_id: str,
    *,
    max_uses: int | None = None,
    expires_at: datetime | None = None,
) -> dict:
    payload: dict = {"recipeId": recipe_id}
    if max_uses is not None:
        payload["maxUses"] = max_uses
    if expires_at is not None:
        payload["expiresAt"] = expires_at.isoformat()

    response = api_client.post(api_routes.shared_recipes, json=payload, headers=unique_user.token)
    assert response.status_code == 201, response.text
    return response.json()


def get_token_counts(token_id: str | UUID) -> tuple[int | None, int]:
    """Read (max_uses, use_count) straight from the database on a fresh session."""
    session = SessionLocal()
    try:
        row = session.get(RecipeShareTokenModel, UUID(str(token_id)))
        if row is None:
            return None, -1
        return row.max_uses, row.use_count
    finally:
        session.close()


def anonymous_get_recipe(api_client: TestClient, token_id: str | UUID) -> Response:
    return api_client.get(api_routes.recipes_shared_token_id(str(token_id)))


def test_creator_can_create_capped_token_and_see_remaining_uses(
    api_client: TestClient, unique_user: TestUser, shared_recipe: dict
):
    token = create_share_token(api_client, unique_user, shared_recipe["id"], max_uses=3)

    assert token["maxUses"] == 3
    assert token["useCount"] == 0
    # The API exposes the derived remaining count directly.
    assert token["remainingUses"] == 3
    # The create response carries the full recipe as before.
    assert token["recipe"]["id"] == shared_recipe["id"]

    # The creator's token list (the share dialog) exposes the same counters.
    response = api_client.get(
        api_routes.shared_recipes, params={"recipe_id": shared_recipe["id"]}, headers=unique_user.token
    )
    assert response.status_code == 200
    listed = next(item for item in response.json() if item["id"] == token["id"])
    assert listed["maxUses"] == 3
    assert listed["useCount"] == 0
    assert listed["remainingUses"] == 3
    assert listed["maxUses"] - listed["useCount"] == 3

    # After one anonymous read the creator sees the decremented count.
    assert anonymous_get_recipe(api_client, token["id"]).status_code == 200
    response = api_client.get(api_routes.shared_recipes_item_id(token["id"]), headers=unique_user.token)
    assert response.status_code == 200
    creator_view = response.json()
    assert creator_view["maxUses"] == 3
    assert creator_view["useCount"] == 1
    assert creator_view["remainingUses"] == 2
    assert creator_view["maxUses"] - creator_view["useCount"] == 2


def test_capped_token_serves_exactly_max_uses_complete_reads(
    api_client: TestClient, unique_user: TestUser, shared_recipe: dict
):
    token = create_share_token(api_client, unique_user, shared_recipe["id"], max_uses=3)

    for expected_success in range(3):
        response = anonymous_get_recipe(api_client, token["id"])
        assert response.status_code == 200, f"read {expected_success + 1} should succeed"
        assert response.json()["id"] == shared_recipe["id"]

    # The fourth complete recipe read is refused.
    response = anonymous_get_recipe(api_client, token["id"])
    assert response.status_code == 404

    assert get_token_counts(token["id"]) == (3, 3)

    # Further attempts never increment the counter past the cap.
    for _ in range(3):
        assert anonymous_get_recipe(api_client, token["id"]).status_code == 404
    assert get_token_counts(token["id"]) == (3, 3)


def test_two_visitors_simultaneously_open_the_last_quota_only_one_wins(
    api_client: TestClient, unique_user: TestUser, shared_recipe: dict
):
    # One remaining use (max_uses=1, use_count=0): the "last quota" scenario.
    token = create_share_token(api_client, unique_user, shared_recipe["id"], max_uses=1)

    barrier = threading.Barrier(2)
    statuses: list[int] = []
    errors: list[BaseException] = []
    status_lock = threading.Lock()

    def visitor() -> None:
        try:
            barrier.wait(timeout=15)
            response = anonymous_get_recipe(api_client, token["id"])
            with status_lock:
                statuses.append(response.status_code)
        except BaseException as exc:  # noqa: BLE001 - record every worker failure for the assertion
            errors.append(exc)

    threads = [threading.Thread(target=visitor, name=f"share-visitor-{index}") for index in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert not errors, errors
    assert sorted(statuses) == [200, 404], statuses
    # Exactly one atomic consumption happened.
    assert get_token_counts(token["id"]) == (1, 1)

    # The quota is now spent: a later visitor gets the uniform failure.
    assert anonymous_get_recipe(api_client, token["id"]).status_code == 404
    assert get_token_counts(token["id"]) == (1, 1)


def test_many_concurrent_visitors_cannot_exceed_the_limit(
    api_client: TestClient, unique_user: TestUser, shared_recipe: dict
):
    max_uses = 3
    visitor_count = 8
    token = create_share_token(api_client, unique_user, shared_recipe["id"], max_uses=max_uses)

    barrier = threading.Barrier(visitor_count)
    statuses: list[int] = []
    errors: list[BaseException] = []
    status_lock = threading.Lock()

    def visitor() -> None:
        try:
            barrier.wait(timeout=15)
            response = anonymous_get_recipe(api_client, token["id"])
            with status_lock:
                statuses.append(response.status_code)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=visitor) for _ in range(visitor_count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert not errors, errors
    assert len(statuses) == visitor_count
    assert statuses.count(200) == max_uses, statuses
    assert statuses.count(404) == visitor_count - max_uses, statuses
    assert get_token_counts(token["id"]) == (max_uses, max_uses)


def test_repeated_image_and_resource_requests_do_not_count(
    api_client: TestClient, unique_user: TestUser, shared_recipe: dict, test_image_jpg
):
    # Give the recipe a real image so the auxiliary media requests return 200.
    upload = api_client.put(
        api_routes.recipes_slug_image(shared_recipe["slug"]),
        data={"extension": "jpg"},
        files={"image": test_image_jpg.read_bytes()},
        headers=unique_user.token,
    )
    assert upload.status_code == 200, upload.text

    token = create_share_token(api_client, unique_user, shared_recipe["id"], max_uses=1)

    # One complete recipe read consumes the single allowed use.
    response = anonymous_get_recipe(api_client, token["id"])
    assert response.status_code == 200
    assert get_token_counts(token["id"])[1] == 1

    # A browser loads the image and its thumbnails, and may re-request them
    # (cache busting / retries). None of those token-scoped... they are not
    # token-scoped at all and must not move the counter.
    image_routes = [
        api_routes.media_recipes_recipe_id_images_file_name(shared_recipe["id"], "original.webp"),
        api_routes.media_recipes_recipe_id_images_file_name(shared_recipe["id"], "min-original.webp"),
        api_routes.media_recipes_recipe_id_images_file_name(shared_recipe["id"], "tiny-original.webp"),
    ]
    for _ in range(5):
        for image_route in image_routes:
            image_response = api_client.get(image_route)
            assert image_response.status_code == 200, image_route

    # An asset request (also a static/auxiliary endpoint) is equally free.
    asset_response = api_client.get(f"/api/media/recipes/{shared_recipe['id']}/assets/missing.bin")
    assert asset_response.status_code == 404

    assert get_token_counts(token["id"]) == (1, 1)

    # The next complete recipe read is refused because the one real read spent it.
    assert anonymous_get_recipe(api_client, token["id"]).status_code == 404
    assert get_token_counts(token["id"]) == (1, 1)


def test_expiry_boundary_stops_access_and_keeps_count_honest(
    api_client: TestClient, unique_user: TestUser, shared_recipe: dict
):
    expires_at = datetime.now(UTC) + timedelta(seconds=3)
    token = create_share_token(api_client, unique_user, shared_recipe["id"], max_uses=3, expires_at=expires_at)

    assert anonymous_get_recipe(api_client, token["id"]).status_code == 200
    assert anonymous_get_recipe(api_client, token["id"]).status_code == 200
    assert get_token_counts(token["id"]) == (3, 2)

    # Wait until the expiry boundary is actually crossed.
    deadline = time.monotonic() + 10
    while datetime.now(UTC) < expires_at and time.monotonic() < deadline:
        time.sleep(0.05)
    assert datetime.now(UTC) >= expires_at

    response = anonymous_get_recipe(api_client, token["id"])
    assert response.status_code == 404

    # Expired tokens are lazily deleted by the public read path, so the row and
    # its counter are gone; the two successful reads were the only consumptions.
    assert get_token_counts(token["id"]) == (None, -1)


def test_atomic_claim_rejects_a_token_that_crossed_expiry(unique_user: TestUser, shared_recipe: dict):
    """Deterministic boundary check at the atomic UPDATE layer (no wall-clock sleep)."""
    session = SessionLocal()
    try:
        token = get_repositories(session, group_id=None, household_id=None).recipe_share_tokens.create(
            RecipeShareTokenSave(
                recipe_id=UUID(str(shared_recipe["id"])),
                group_id=UUID(unique_user.group_id),
                max_uses=5,
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
        )
        token_id = token.id
    finally:
        session.close()

    # Simulate the expiry boundary crossing in a separate session.
    boundary_session = SessionLocal()
    try:
        row = boundary_session.get(RecipeShareTokenModel, token_id)
        assert row is not None
        row.expires_at = (datetime.now(UTC) - timedelta(seconds=1)).replace(tzinfo=None)
        boundary_session.commit()
    finally:
        boundary_session.close()

    claim_session = SessionLocal()
    try:
        repo = get_repositories(claim_session, group_id=None, household_id=None).recipe_share_tokens
        assert repo.claim_access(token_id) is False
        claim_session.expire_all()
        row = claim_session.get(RecipeShareTokenModel, token_id)
        assert row is not None
        assert row.use_count == 0
    finally:
        claim_session.close()


def test_creator_revocation_takes_effect_immediately(
    api_client: TestClient, unique_user: TestUser, shared_recipe: dict
):
    token = create_share_token(api_client, unique_user, shared_recipe["id"], max_uses=5)

    assert anonymous_get_recipe(api_client, token["id"]).status_code == 200
    assert get_token_counts(token["id"])[1] == 1

    # The creator actively revokes the link.
    delete_response = api_client.delete(api_routes.shared_recipes_item_id(token["id"]), headers=unique_user.token)
    assert delete_response.status_code == 200

    # The very next anonymous request is denied and the row is gone.
    assert anonymous_get_recipe(api_client, token["id"]).status_code == 404
    assert get_token_counts(token["id"]) == (None, -1)


def test_all_denial_modes_return_the_same_opaque_404(
    api_client: TestClient, unique_user: TestUser, shared_recipe: dict
):
    recipe_name = shared_recipe["name"]
    group_id = unique_user.group_id

    exhausted = create_share_token(api_client, unique_user, shared_recipe["id"], max_uses=1)
    assert anonymous_get_recipe(api_client, exhausted["id"]).status_code == 200

    expired = create_share_token(
        api_client, unique_user, shared_recipe["id"], expires_at=datetime.now(UTC) - timedelta(minutes=1)
    )

    revoked = create_share_token(api_client, unique_user, shared_recipe["id"], max_uses=5)
    assert (
        api_client.delete(api_routes.shared_recipes_item_id(revoked["id"]), headers=unique_user.token).status_code
        == 200
    )

    missing_id = uuid4()

    denial_responses = {
        "exhausted": anonymous_get_recipe(api_client, exhausted["id"]),
        "expired": anonymous_get_recipe(api_client, expired["id"]),
        "revoked": anonymous_get_recipe(api_client, revoked["id"]),
        "missing": anonymous_get_recipe(api_client, missing_id),
    }

    for label, response in denial_responses.items():
        assert response.status_code == 404, label
        # Uniform error body: no distinction between the failure reasons.
        assert response.json() == denial_responses["missing"].json(), label
        body_text = response.text
        assert "Token Not Found" in body_text
        # No family/household or recipe identifying information leaks.
        assert recipe_name not in body_text
        assert group_id not in body_text

    # A valid token still returns the intended recipe content.
    valid = create_share_token(api_client, unique_user, shared_recipe["id"], max_uses=2)
    success = anonymous_get_recipe(api_client, valid["id"])
    assert success.status_code == 200
    assert success.json()["name"] == recipe_name


def test_unlimited_token_keeps_legacy_behavior(api_client: TestClient, unique_user: TestUser, shared_recipe: dict):
    token = create_share_token(api_client, unique_user, shared_recipe["id"])
    assert token["maxUses"] is None
    assert token["useCount"] == 0

    # The historical token had no access cap; any number of reads succeeds.
    for _ in range(10):
        response = anonymous_get_recipe(api_client, token["id"])
        assert response.status_code == 200
        assert response.json()["id"] == shared_recipe["id"]

    assert get_token_counts(token["id"]) == (None, 10)


def test_claim_access_is_atomic_under_repository_thread_contention(unique_user: TestUser, shared_recipe: dict):
    max_uses = 2
    visitor_count = 6

    session = SessionLocal()
    try:
        token = get_repositories(session, group_id=None, household_id=None).recipe_share_tokens.create(
            RecipeShareTokenSave(
                recipe_id=UUID(str(shared_recipe["id"])),
                group_id=UUID(unique_user.group_id),
                max_uses=max_uses,
            )
        )
        token_id = token.id
    finally:
        session.close()

    barrier = threading.Barrier(visitor_count)
    wins: list[bool] = []
    errors: list[BaseException] = []
    wins_lock = threading.Lock()

    def worker() -> None:
        barrier.wait(timeout=15)
        worker_session = SessionLocal()
        try:
            repo = get_repositories(worker_session, group_id=None, household_id=None).recipe_share_tokens
            granted = repo.claim_access(token_id)
            with wins_lock:
                wins.append(granted)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            worker_session.close()

    threads = [threading.Thread(target=worker) for _ in range(visitor_count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert not errors, errors
    assert len(wins) == visitor_count
    assert sum(1 for granted in wins if granted) == max_uses
    assert get_token_counts(token_id) == (max_uses, max_uses)


def test_shared_zip_download_consumes_one_use(api_client: TestClient, unique_user: TestUser, shared_recipe: dict):
    token = create_share_token(api_client, unique_user, shared_recipe["id"], max_uses=1)

    response = api_client.get(api_routes.recipes_shared_token_id_zip(token["id"]))
    assert response.status_code == 200, response.text
    # Zip files start with the PK local-file header.
    assert response.content[:2] == b"PK"
    assert get_token_counts(token["id"]) == (1, 1)

    # The quota is spent; another complete export/read is refused.
    second = api_client.get(api_routes.recipes_shared_token_id_zip(token["id"]))
    assert second.status_code == 404
    assert get_token_counts(token["id"]) == (1, 1)
