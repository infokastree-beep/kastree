"""Recents endpoint — derived from the audit log, tenant- and user-isolated."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from app.db import AsyncSessionLocal, SyncSessionLocal, aset_rls_org_id, set_rls_org_id
from app.services.audit import append_audit_log
from app.services.org_provisioning import provision_first_signup
from tests.conftest import (
    _grant_append_only_delete,
    _revoke_append_only_delete,
    auth_headers,
    make_access_token,
    open_owner_session,
)


def _delete_other_practice(org_id: uuid.UUID) -> None:
    """Remove a practice created only for the isolation test."""
    with open_owner_session() as session:
        set_rls_org_id(session, org_id)
        granted = _grant_append_only_delete(session)
        session.execute(
            text(
                "ALTER TABLE audit_logs DISABLE TRIGGER findraft_audit_log_append_only"
            )
        )
        try:
            session.execute(
                text("DELETE FROM audit_logs WHERE org_id = :oid"),
                {"oid": str(org_id)},
            )
            session.execute(
                text("DELETE FROM users WHERE org_id = :oid"),
                {"oid": str(org_id)},
            )
            session.execute(
                text("DELETE FROM organisations WHERE id = :oid"),
                {"oid": str(org_id)},
            )
            session.commit()
        finally:
            session.execute(
                text(
                    "ALTER TABLE audit_logs ENABLE TRIGGER findraft_audit_log_append_only"
                )
            )
            _revoke_append_only_delete(session, granted)
            session.commit()


async def _record_change(
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    action: str,
    entity_type: str,
    entity_id: uuid.UUID,
) -> None:
    """Write one audit row the way every audited mutation does."""
    async with AsyncSessionLocal() as session:
        await aset_rls_org_id(session, org_id)
        await append_audit_log(
            session,
            org_id=org_id,
            user_id=user_id,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
        )
        await session.commit()


@pytest.mark.asyncio
async def test_recents_lists_items_the_user_changed_newest_first(
    api_client: AsyncClient, provisioned_org: dict
) -> None:
    headers = auth_headers(provisioned_org["token"])
    org_id = provisioned_org["org_id"]
    user_id = provisioned_org["user_id"]
    client_id = provisioned_org["client_id"]
    company_id = provisioned_org["company_id"]

    await _record_change(
        org_id, user_id, action="client_updated", entity_type="client",
        entity_id=client_id,
    )
    await _record_change(
        org_id, user_id, action="company_details_updated", entity_type="company",
        entity_id=company_id,
    )

    response = await api_client.get("/recents", headers=headers)
    assert response.status_code == 200, response.text
    assert (
        response.json()["note"]
        == "This list shows items you changed, not items you only opened."
    )
    items = response.json()["items"]
    assert [item["entity_type"] for item in items] == ["company", "client"]
    assert items[0]["entity_id"] == str(company_id)
    assert items[0]["client_id"] == str(client_id)
    assert "Limited" in items[0]["label"]
    assert items[1]["entity_id"] == str(client_id)

    # Changing the client again moves it to the top with a single entry.
    await _record_change(
        org_id, user_id, action="client_updated", entity_type="client",
        entity_id=client_id,
    )
    response = await api_client.get("/recents", headers=headers)
    items = response.json()["items"]
    assert [item["entity_type"] for item in items] == ["client", "company"]
    ids = [item["entity_id"] for item in items]
    assert ids.count(str(client_id)) == 1


@pytest.mark.asyncio
async def test_recents_only_shows_changes_not_opens(
    api_client: AsyncClient, provisioned_org: dict
) -> None:
    """Reads are not audited, so opening an item can never add it to recents."""
    headers = auth_headers(provisioned_org["token"])

    before = await api_client.get("/recents", headers=headers)
    assert before.status_code == 200
    assert before.json()["items"] == []

    opened = await api_client.get(
        f"/clients/{provisioned_org['client_id']}", headers=headers
    )
    assert opened.status_code == 200

    after = await api_client.get("/recents", headers=headers)
    assert after.json()["items"] == []


@pytest.mark.asyncio
async def test_recents_cannot_leak_another_org(
    api_client: AsyncClient, provisioned_org: dict
) -> None:
    """Org B sees nothing of org A: empty recents, and A's items 404 (not 403)."""
    org_id = provisioned_org["org_id"]
    client_a_id = provisioned_org["client_id"]
    await _record_change(
        org_id,
        provisioned_org["user_id"],
        action="client_updated",
        entity_type="client",
        entity_id=client_a_id,
    )

    suffix = uuid.uuid4().hex[:10]
    clerk_org_id = f"org_b_{suffix}"
    clerk_user_id = f"user_b_{suffix}"
    with SyncSessionLocal() as session:
        other = provision_first_signup(
            session,
            clerk_org_id=clerk_org_id,
            org_name="Other Org",
            clerk_user_id=clerk_user_id,
            email=f"other-{suffix}@example.com",
        )
        session.commit()
        other_org_id = other.organisation.id

    try:
        headers_b = auth_headers(
            make_access_token(
                clerk_user_id=clerk_user_id,
                clerk_org_id=clerk_org_id,
                org_uuid=other_org_id,
            )
        )

        recents_b = await api_client.get("/recents", headers=headers_b)
        assert recents_b.status_code == 200, recents_b.text
        assert recents_b.json()["items"] == []

        # Following a recents link into the other practice: 404, never 403.
        crossed = await api_client.get(f"/clients/{client_a_id}", headers=headers_b)
        assert crossed.status_code == 404
        assert crossed.status_code != 403
    finally:
        _delete_other_practice(other_org_id)


@pytest.mark.asyncio
async def test_recents_is_per_user_within_the_same_org(
    api_client: AsyncClient, provisioned_org: dict
) -> None:
    """A second member of the same practice has their own empty list."""
    org_id = provisioned_org["org_id"]
    await _record_change(
        org_id,
        provisioned_org["user_id"],
        action="client_updated",
        entity_type="client",
        entity_id=provisioned_org["client_id"],
    )

    suffix = uuid.uuid4().hex[:10]
    second_clerk_user = f"user_second_{suffix}"
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        session.execute(
            text(
                "INSERT INTO users (id, clerk_user_id, org_id, email, role) "
                "VALUES (:id, :cuid, :oid, :email, 'member')"
            ),
            {
                "id": str(uuid.uuid4()),
                "cuid": second_clerk_user,
                "oid": str(org_id),
                "email": f"second-{suffix}@example.com",
            },
        )
        session.commit()

    headers_second = auth_headers(
        make_access_token(
            clerk_user_id=second_clerk_user,
            clerk_org_id=provisioned_org["clerk_org_id"],
            role="member",
            org_uuid=org_id,
        )
    )
    response = await api_client.get("/recents", headers=headers_second)
    assert response.status_code == 200, response.text
    assert response.json()["items"] == []
    # The extra member is removed with the rest of provisioned_org.


@pytest.mark.asyncio
async def test_recents_drops_items_that_no_longer_resolve(
    api_client: AsyncClient, provisioned_org: dict
) -> None:
    """A deleted entity is dropped rather than shown as a dead link."""
    headers = auth_headers(provisioned_org["token"])
    org_id = provisioned_org["org_id"]
    client_id = provisioned_org["client_id"]
    await _record_change(
        org_id,
        provisioned_org["user_id"],
        action="client_updated",
        entity_type="client",
        entity_id=client_id,
    )

    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        session.execute(
            text(
                "UPDATE clients SET is_deleted = TRUE, deleted_at = NOW() "
                "WHERE id = :cid"
            ),
            {"cid": str(client_id)},
        )
        session.commit()

    response = await api_client.get("/recents", headers=headers)
    assert response.status_code == 200
    assert response.json()["items"] == []
