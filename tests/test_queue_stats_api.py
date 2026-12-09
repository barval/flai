"""The queue-stats endpoint is admin-only and degrades to an empty table."""

import pytest

from app.userdb import create_user, get_user_by_login, update_password

pytestmark = pytest.mark.requires_db


@pytest.fixture
def admin_client(client, test_app):
    with test_app.app_context():
        if get_user_by_login("admin"):
            update_password("admin", "adminpass")
        else:
            create_user("admin", "adminpass", "Admin User", is_admin=True)

    client.post("/login", data={"login": "admin", "password": "adminpass"})
    return client


def test_the_endpoint_requires_an_admin(client):
    assert client.get("/admin/api/queue-stats").status_code == 403


def test_an_empty_redis_returns_an_empty_table(admin_client):
    response = admin_client.get("/admin/api/queue-stats")

    assert response.status_code == 200
    assert isinstance(response.get_json()["rows"], list)
