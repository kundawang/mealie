"""Scoped long-lived API tokens.

Covers the acceptance matrix for limited-permission tokens:

* a same-user read-only token vs a recipe-write token vs a shopping-list-write token;
* every request is authorized from the token's stored scopes AND the owning user's
  own permissions (an admin-owned scoped token is still blocked from admin routes);
* cross-group recipe isolation still applies to scoped tokens;
* revoking a token takes effect immediately (401), without affecting other tokens;
* token lists and creation responses never expose other tokens' plaintext;
* legacy tokens created without scopes keep full access.
"""

import json
from uuid import uuid4

from fastapi.testclient import TestClient

from mealie.lang.providers import get_locale_provider
from tests.utils import api_routes
from tests.utils.factories import random_string
from tests.utils.fixture_schemas import TestUser

RECIPES_READ = "recipes:read"
RECIPES_WRITE = "recipes:write"
SHOPPING_WRITE = "shopping-lists:write"
SHOPPING_READ = "shopping-lists:read"


def _create_token(
    api_client: TestClient,
    owner_headers: dict[str, str],
    name: str,
    scopes: list[str] | None = None,
    *,
    field: str = "scopes",
) -> tuple[dict, dict[str, str]]:
    payload: dict = {"name": name}
    if scopes is not None:
        payload[field] = scopes

    response = api_client.post(api_routes.users_api_tokens, json=payload, headers=owner_headers)
    assert response.status_code == 201, response.text
    token_data = response.json()
    assert token_data["token"]
    return token_data, {"Authorization": f"Bearer {token_data['token']}"}


def _create_recipe(api_client: TestClient, headers: dict[str, str], name: str) -> str:
    response = api_client.post(api_routes.recipes, json={"name": name}, headers=headers)
    assert response.status_code == 201, response.text
    slug = response.json()
    assert isinstance(slug, str) and slug
    return slug


def _recipe_names(api_client: TestClient, headers: dict[str, str]) -> set[str]:
    response = api_client.get(api_routes.recipes, params={"perPage": -1}, headers=headers)
    assert response.status_code == 200, response.text
    return {item["name"] for item in response.json()["items"]}


def _create_shopping_list(api_client: TestClient, headers: dict[str, str], name: str) -> dict:
    response = api_client.post(api_routes.households_shopping_lists, json={"name": name}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def test_scope_catalog_exposes_headline_scopes(api_client: TestClient, admin_token: dict[str, str]):
    response = api_client.get(api_routes.users_api_tokens_scopes, headers=admin_token)
    assert response.status_code == 200, response.text
    catalog = response.json()
    keys = {scope["key"]: scope for scope in catalog}

    for expected in (RECIPES_READ, RECIPES_WRITE, SHOPPING_READ, SHOPPING_WRITE, "meal-plans:write"):
        assert expected in keys
        assert keys[expected]["group"]
        assert keys[expected]["label"]
        assert keys[expected]["description"]

    assert keys[RECIPES_WRITE]["implies"] == [RECIPES_READ]
    assert keys[SHOPPING_WRITE]["implies"] == [SHOPPING_READ]

    # The catalog carries scope metadata only, never token rows or secrets.
    assert all("token" not in scope for scope in catalog)


def test_scoped_tokens_list_with_scopes_but_never_plaintext(api_client: TestClient, admin_token: dict[str, str]):
    read_data, read_headers = _create_token(api_client, admin_token, f"priv-read-{random_string()}", [RECIPES_READ])
    write_data, write_headers = _create_token(
        api_client, admin_token, f"priv-write-{random_string()}", [SHOPPING_WRITE]
    )

    assert read_data["scopes"] == [RECIPES_READ]
    assert write_data["scopes"] == [SHOPPING_WRITE]
    read_plaintext = read_data["token"]
    write_plaintext = write_data["token"]
    assert read_plaintext != write_plaintext

    # Creation responses only carry the newly created token.
    assert read_plaintext not in json.dumps(write_data)
    assert write_plaintext not in json.dumps(read_data)

    # The owner's profile/token list exposes scopes and ids but no token plaintext.
    response = api_client.get(api_routes.users_self, headers=admin_token)
    assert response.status_code == 200, response.text
    body = response.text
    assert read_plaintext not in body
    assert write_plaintext not in body

    tokens_by_id = {token["id"]: token for token in response.json()["tokens"]}
    for token_id, expected_scopes in ((read_data["id"], [RECIPES_READ]), (write_data["id"], [SHOPPING_WRITE])):
        listed = tokens_by_id[token_id]
        assert listed["scopes"] == expected_scopes
        assert "token" not in listed

    # Admin user listing has the same privacy guarantee.
    response = api_client.get(api_routes.admin_users, params={"perPage": -1}, headers=admin_token)
    assert response.status_code == 200
    admin_body = response.text
    assert read_plaintext not in admin_body and write_plaintext not in admin_body
    for user in response.json()["items"]:
        for token in user.get("tokens") or []:
            assert "token" not in token


def test_read_only_recipe_token_can_read_but_not_mutate_or_admin(
    api_client: TestClient, admin_token: dict[str, str], g2_user: TestUser
):
    _, read_headers = _create_token(api_client, admin_token, f"ro-recipe-{random_string()}", [RECIPES_READ])

    # Read access works for the recipe collection and a specific recipe.
    assert api_client.get(api_routes.recipes, headers=read_headers).status_code == 200
    assert api_client.get(api_routes.recipes, params={"perPage": -1}, headers=read_headers).status_code == 200

    recipe_name = f"ro-target-{random_string()}"
    slug = _create_recipe(api_client, admin_token, recipe_name)
    response = api_client.get(api_routes.recipes_slug(slug), headers=read_headers)
    assert response.status_code == 200, response.text
    assert response.json()["name"] == recipe_name

    # Writes are denied by the token scope even though the owner is an admin.
    denied_name = f"ro-denied-{random_string()}"
    response = api_client.post(api_routes.recipes, json={"name": denied_name}, headers=read_headers)
    assert response.status_code == 403, response.text
    assert denied_name not in _recipe_names(api_client, admin_token)

    new_name = f"ro-renamed-{random_string()}"
    assert (
        api_client.patch(api_routes.recipes_slug(slug), json={"name": new_name}, headers=read_headers).status_code
        == 403
    )
    assert (
        api_client.put(api_routes.recipes_slug(slug), json={"name": new_name}, headers=read_headers).status_code == 403
    )
    assert api_client.delete(api_routes.recipes_slug(slug), headers=read_headers).status_code == 403

    # The denied mutations left the data untouched.
    response = api_client.get(api_routes.recipes_slug(slug), headers=admin_token)
    assert response.status_code == 200
    assert response.json()["name"] == recipe_name

    # Other domains are out of scope.
    assert (
        api_client.post(
            api_routes.households_shopping_lists, json={"name": f"ro-shop-{random_string()}"}, headers=read_headers
        ).status_code
        == 403
    )
    assert (
        api_client.post(
            api_routes.households_shopping_items,
            json={"shoppingListId": str(uuid4()), "note": "x"},
            headers=read_headers,
        ).status_code
        == 403
    )

    # Account/member administration is denied for a recipe-read token owned by an admin.
    assert api_client.get(api_routes.admin_users, headers=read_headers).status_code == 403
    assert (
        api_client.post(api_routes.admin_users, json={"name": "should-not-create"}, headers=read_headers).status_code
        == 403
    )
    assert (
        api_client.put(api_routes.admin_users_item_id(g2_user.user_id), json={}, headers=read_headers).status_code
        == 403
    )
    assert api_client.delete(api_routes.admin_users_item_id(g2_user.user_id), headers=read_headers).status_code == 403
    # The target member still exists and is untouched.
    assert api_client.get(api_routes.admin_users_item_id(g2_user.user_id), headers=admin_token).status_code == 200

    # A scoped token cannot manage tokens or read the owner profile through the user API.
    assert (
        api_client.post(api_routes.users_api_tokens, json={"name": "ro-mint"}, headers=read_headers).status_code == 403
    )
    assert api_client.get(api_routes.users_self, headers=read_headers).status_code == 403

    # The scope catalog itself is readable by any valid token.
    assert api_client.get(api_routes.users_api_tokens_scopes, headers=read_headers).status_code == 200


def test_recipe_write_token_can_full_crud_but_not_other_domains(
    api_client: TestClient, admin_token: dict[str, str], g2_user: TestUser
):
    _, write_headers = _create_token(api_client, admin_token, f"rw-recipe-{random_string()}", [RECIPES_WRITE])

    # Write scope implies read.
    assert api_client.get(api_routes.recipes, headers=write_headers).status_code == 200

    name = f"rw-recipe-{random_string()}"
    slug = _create_recipe(api_client, write_headers, name)

    response = api_client.get(api_routes.recipes_slug(slug), headers=write_headers)
    assert response.status_code == 200
    assert response.json()["name"] == name

    renamed = f"rw-recipe-renamed-{random_string()}"
    response = api_client.patch(api_routes.recipes_slug(slug), json={"name": renamed}, headers=write_headers)
    assert response.status_code == 200, response.text
    updated_recipe = response.json()
    assert updated_recipe["name"] == renamed
    new_slug = updated_recipe["slug"]

    # Recipe write does not grant shopping list or administration access.
    assert (
        api_client.post(
            api_routes.households_shopping_lists, json={"name": f"rw-shop-{random_string()}"}, headers=write_headers
        ).status_code
        == 403
    )
    assert api_client.get(api_routes.households_shopping_lists, headers=write_headers).status_code == 403
    assert api_client.get(api_routes.admin_users, headers=write_headers).status_code == 403
    assert api_client.delete(api_routes.admin_users_item_id(g2_user.user_id), headers=write_headers).status_code == 403

    # The writable token can delete the (renamed, re-slugged) recipe it created; the data is gone.
    assert api_client.delete(api_routes.recipes_slug(new_slug), headers=write_headers).status_code == 200
    assert api_client.get(api_routes.recipes_slug(new_slug), headers=admin_token).status_code == 404


def test_shopping_list_write_token_writes_shopping_only(
    api_client: TestClient, admin_token: dict[str, str], g2_user: TestUser
):
    _, shop_headers = _create_token(api_client, admin_token, f"rw-shop-{random_string()}", [SHOPPING_WRITE])

    list_name = f"shop-sync-{random_string()}"
    shopping_list = _create_shopping_list(api_client, shop_headers, list_name)
    list_id = shopping_list["id"]

    # Adding an item succeeds with the shopping-list write scope.
    response = api_client.post(
        api_routes.households_shopping_items,
        json={"shoppingListId": list_id, "note": f"sync-item-{random_string()}"},
        headers=shop_headers,
    )
    assert response.status_code == 201, response.text

    # Write implies read: the list and its item are visible through the token.
    response = api_client.get(api_routes.households_shopping_lists, headers=shop_headers)
    assert response.status_code == 200
    assert any(item["name"] == list_name for item in response.json()["items"])

    response = api_client.get(api_routes.households_shopping_lists_item_id(list_id), headers=shop_headers)
    assert response.status_code == 200
    assert response.json()["name"] == list_name

    response = api_client.get(api_routes.households_shopping_items, params={"perPage": -1}, headers=shop_headers)
    assert response.status_code == 200
    assert any(
        item.get("note") and item["note"].startswith("sync-item-")
        for item in response.json()["items"]
        if str(item.get("shoppingListId")) == str(list_id)
    )

    # Recipe and administration surfaces stay closed.
    assert (
        api_client.post(
            api_routes.recipes, json={"name": f"shop-denied-{random_string()}"}, headers=shop_headers
        ).status_code
        == 403
    )
    assert api_client.get(api_routes.recipes, headers=shop_headers).status_code == 403
    assert api_client.get(api_routes.admin_users, headers=shop_headers).status_code == 403
    assert api_client.delete(api_routes.admin_users_item_id(g2_user.user_id), headers=shop_headers).status_code == 403

    # The token can revoke its own shopping list data.
    assert (
        api_client.delete(api_routes.households_shopping_lists_item_id(list_id), headers=shop_headers).status_code
        == 200
    )


def test_legacy_token_without_scopes_keeps_full_access(api_client: TestClient, admin_token: dict[str, str]):
    # The exact payload every existing client uses: name only.
    legacy_data, legacy_headers = _create_token(api_client, admin_token, f"legacy-{random_string()}")
    assert legacy_data["scopes"] == []

    # Legacy long tokens retain the owner's original (admin) permissions.
    response = api_client.get(api_routes.admin_users, headers=legacy_headers)
    assert response.status_code == 200, response.text

    name = f"legacy-recipe-{random_string()}"
    slug = _create_recipe(api_client, legacy_headers, name)
    assert api_client.get(api_routes.recipes_slug(slug), headers=legacy_headers).status_code == 200
    assert api_client.delete(api_routes.recipes_slug(slug), headers=legacy_headers).status_code == 200

    # An explicit empty scope list behaves exactly like the legacy unscoped token.
    empty_data, empty_headers = _create_token(api_client, admin_token, f"empty-scopes-{random_string()}", scopes=[])
    assert empty_data["scopes"] == []
    assert api_client.get(api_routes.admin_users, headers=empty_headers).status_code == 200


def test_scope_naming_aliases_and_permissions_field_are_accepted(api_client: TestClient, admin_token: dict[str, str]):
    # The ``permissions`` request field and singular/underscore naming variants
    # normalize to the canonical scope and still enforce server-side.
    alias_data, alias_headers = _create_token(
        api_client, admin_token, f"alias-read-{random_string()}", ["recipe:read"], field="permissions"
    )
    assert alias_data["scopes"] == [RECIPES_READ]
    assert api_client.get(api_routes.recipes, headers=alias_headers).status_code == 200
    assert (
        api_client.post(
            api_routes.recipes, json={"name": f"alias-denied-{random_string()}"}, headers=alias_headers
        ).status_code
        == 403
    )

    singular_data, singular_headers = _create_token(
        api_client, admin_token, f"alias-shop-{random_string()}", ["shopping-list:write"]
    )
    assert singular_data["scopes"] == [SHOPPING_WRITE]
    shopping_list = _create_shopping_list(api_client, singular_headers, f"alias-shop-{random_string()}")
    assert (
        api_client.delete(
            api_routes.households_shopping_lists_item_id(shopping_list["id"]), headers=singular_headers
        ).status_code
        == 200
    )


def test_unknown_scope_is_rejected(api_client: TestClient, admin_token: dict[str, str]):
    response = api_client.post(
        api_routes.users_api_tokens,
        json={"name": f"bad-scope-{random_string()}", "scopes": ["totally-not-a-scope"]},
        headers=admin_token,
    )
    assert response.status_code == 422, response.text


def test_scoped_token_respects_cross_group_isolation(
    api_client: TestClient, admin_token: dict[str, str], g2_user: TestUser
):
    _, read_headers = _create_token(api_client, admin_token, f"crossgroup-{random_string()}", [RECIPES_READ])

    g2_name = f"g2-recipe-{random_string()}"
    g2_slug = _create_recipe(api_client, g2_user.token, g2_name)

    # The recipe really exists in the second group and is visible to its owner.
    response = api_client.get(api_routes.recipes_slug(g2_slug), headers=g2_user.token)
    assert response.status_code == 200, response.text
    g2_recipe_id = response.json()["id"]

    # The admin-owned read token belongs to the default group: the cross-group
    # recipe is invisible (404, not 403) even though the scope allows reads.
    response = api_client.get(api_routes.recipes_slug(g2_slug), headers=read_headers)
    assert response.status_code == 404, response.text

    response = api_client.get(api_routes.recipes, params={"perPage": -1}, headers=read_headers)
    assert response.status_code == 200
    assert g2_recipe_id not in {item["id"] for item in response.json()["items"]}
    assert g2_name not in {item["name"] for item in response.json()["items"]}


def test_revoking_token_is_immediate_and_does_not_affect_others(api_client: TestClient, admin_token: dict[str, str]):
    read_data, read_headers = _create_token(api_client, admin_token, f"revoke-read-{random_string()}", [RECIPES_READ])
    write_data, write_headers = _create_token(
        api_client, admin_token, f"revoke-write-{random_string()}", [RECIPES_WRITE]
    )

    assert api_client.get(api_routes.recipes, headers=read_headers).status_code == 200
    assert api_client.get(api_routes.recipes, headers=write_headers).status_code == 200

    # Revocation deletes the token row; validation is a per-request DB lookup.
    response = api_client.delete(api_routes.users_api_tokens_token_id(read_data["id"]), headers=admin_token)
    assert response.status_code == 200, response.text

    response = api_client.get(api_routes.recipes, headers=read_headers)
    assert response.status_code == 401, response.text

    # The revoked token can no longer reach authenticated metadata either.
    assert api_client.get(api_routes.users_api_tokens_scopes, headers=read_headers).status_code == 401

    # The independent writable token keeps working.
    assert api_client.get(api_routes.recipes, headers=write_headers).status_code == 200
    slug = _create_recipe(api_client, write_headers, f"revoke-survivor-{random_string()}")
    assert api_client.delete(api_routes.recipes_slug(slug), headers=write_headers).status_code == 200

    # Revoking the second token likewise takes effect immediately.
    assert (
        api_client.delete(api_routes.users_api_tokens_token_id(write_data["id"]), headers=admin_token).status_code
        == 200
    )
    assert api_client.get(api_routes.recipes, headers=write_headers).status_code == 401


def test_scoped_token_cannot_revoke_other_tokens(api_client: TestClient, admin_token: dict[str, str]):
    target_data, _ = _create_token(api_client, admin_token, f"revoke-target-{random_string()}", [RECIPES_READ])
    _, attacker_headers = _create_token(api_client, admin_token, f"revoke-attacker-{random_string()}", [RECIPES_READ])

    response = api_client.delete(api_routes.users_api_tokens_token_id(target_data["id"]), headers=attacker_headers)
    assert response.status_code == 403

    # The target token is still usable by its owner's session-independent token.
    target_headers = {"Authorization": f"Bearer {target_data['token']}"}
    assert api_client.get(api_routes.recipes, headers=target_headers).status_code == 200

    # The owner can still clean up.
    assert (
        api_client.delete(api_routes.users_api_tokens_token_id(target_data["id"]), headers=admin_token).status_code
        == 200
    )


def test_token_scopes_are_intersected_with_owning_user_permissions(api_client: TestClient, unprivileged_user: TestUser):
    """A token scope never exceeds the owning user's own permission flags."""
    _, scoped_headers = _create_token(
        api_client, unprivileged_user.token, f"unpriv-rw-{random_string()}", [RECIPES_WRITE]
    )

    # Recipe CRUD is available to every household member, so the write scope works.
    name = f"unpriv-recipe-{random_string()}"
    slug = _create_recipe(api_client, scoped_headers, name)
    assert api_client.delete(api_routes.recipes_slug(slug), headers=scoped_headers).status_code == 200

    # Tag management requires the user's `can_organize` flag. The token scope alone
    # must not bypass that user-level permission; the denial is the route's own
    # permission check with its localized message.
    expected_message = get_locale_provider().t("exceptions.permission-denied")
    response = api_client.post(api_routes.organizers_tags, json={"name": random_string()}, headers=scoped_headers)
    assert response.status_code == 403, response.text
    assert response.json()["detail"]["message"] == expected_message

    # The same user's session token is denied too, confirming the user flag is the gate.
    response = api_client.post(
        api_routes.organizers_tags, json={"name": random_string()}, headers=unprivileged_user.token
    )
    assert response.status_code == 403
