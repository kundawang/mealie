"""Connection-lifecycle regression tests for request-scoped routes.

The benchmark (``artifacts/bench``) measures pool behaviour against PostgreSQL;
these tests lock the core contract in the normal SQLite test suite: a route
that performs no database work must not check out a pool connection (and must
not open a transaction), while a DB-backed route does.
"""

from sqlalchemy import event


def test_no_database_route_checks_out_no_connection(api_client):
    from mealie.db.db_setup import engine

    checkouts = {"count": 0}

    def _on_checkout(*_args: object) -> None:
        checkouts["count"] += 1

    event.listen(engine.pool, "checkout", _on_checkout)
    try:
        # /api/app/about/theme has no Session dependency and only renders
        # static theme settings.
        theme_response = api_client.get("/api/app/about/theme")
        assert theme_response.status_code == 200
        assert checkouts["count"] == 0

        # Control: /api/app/about reads groups/households and must check out.
        about_response = api_client.get("/api/app/about")
        assert about_response.status_code == 200
        assert checkouts["count"] >= 1
    finally:
        event.remove(engine.pool, "checkout", _on_checkout)
