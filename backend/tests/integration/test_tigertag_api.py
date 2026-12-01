"""Tiger Studio integration: sign-in and printer import."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from backend.app.models.printer import Printer
from backend.app.models.settings import Settings
from backend.app.services import tigertag
from backend.app.services.tigertag import TigerPrinter, TigerSession, TigerTagAuthError

SESSION = TigerSession(uid="uid1", id_token="id", refresh_token="refresh-1", api_key="key", project_id="proj")

P1S = TigerPrinter(
    device_id="dev-p1s",
    name="P1S Tech",
    serial_number="01P09C480803399",
    ip_address="192.168.1.49",
    access_code="12345678",
    model="P1S",
)
A1M = TigerPrinter(
    device_id="cloud_0309DA4A0503102",
    name="A1 minitech",
    serial_number="0309DA4A0503102",
    ip_address="192.168.1.215",
    access_code="87654321",
    model="A1 Mini",
)
NO_CODE = TigerPrinter(
    device_id="dev-nocode",
    name="No code",
    serial_number="00M00A280104263",
    ip_address="192.168.1.74",
    access_code=None,
    model="X1C",
)


@pytest.fixture(autouse=True)
def _printer_probe_ok():
    with (
        patch(
            "backend.app.services.printer_manager.printer_manager.test_connection",
            new=AsyncMock(return_value={"success": True}),
        ) as probe,
        patch("backend.app.api.routes.printers.printer_manager.connect_printer", new=AsyncMock()),
    ):
        yield probe


async def _connect(db_session):
    for key, value in (
        (tigertag.SETTING_REFRESH_TOKEN, "refresh-1"),
        (tigertag.SETTING_UID, "uid1"),
        (tigertag.SETTING_API_KEY, "key"),
        (tigertag.SETTING_PROJECT_ID, "proj"),
        (tigertag.SETTING_EMAIL, "me@example.com"),
    ):
        db_session.add(Settings(key=key, value=value))
    await db_session.commit()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_status_when_not_connected(async_client: AsyncClient):
    response = await async_client.get("/api/v1/tigertag/status")
    assert response.status_code == 200
    assert response.json() == {"connected": False, "email": None}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_login_stores_the_refresh_token_not_the_password(async_client: AsyncClient, db_session):
    with patch("backend.app.services.tigertag.sign_in", new=AsyncMock(return_value=SESSION)) as sign_in:
        response = await async_client.post(
            "/api/v1/tigertag/login", json={"email": " me@example.com ", "password": "secret"}
        )

    assert response.status_code == 200, response.text
    assert response.json() == {"connected": True, "email": "me@example.com"}
    sign_in.assert_awaited_once_with("me@example.com", "secret")
    rows = {s.key: s.value for s in (await db_session.execute(select(Settings))).scalars()}
    assert rows[tigertag.SETTING_REFRESH_TOKEN] == "refresh-1"
    assert "secret" not in rows.values()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_wrong_password_is_401(async_client: AsyncClient):
    with patch(
        "backend.app.services.tigertag.sign_in", new=AsyncMock(side_effect=TigerTagAuthError("Wrong email or password"))
    ):
        response = await async_client.post("/api/v1/tigertag/login", json={"email": "me@example.com", "password": "x"})
    assert response.status_code == 401


@pytest.mark.asyncio
@pytest.mark.integration
async def test_logout_forgets_the_account(async_client: AsyncClient, db_session):
    await _connect(db_session)
    response = await async_client.post("/api/v1/tigertag/logout")
    assert response.json() == {"connected": False, "email": None}
    keys = {s.key for s in (await db_session.execute(select(Settings))).scalars()}
    assert not keys & set(tigertag.ALL_SETTINGS)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_list_printers_needs_a_connection(async_client: AsyncClient):
    response = await async_client.get("/api/v1/tigertag/printers")
    assert response.status_code == 401


@pytest.mark.asyncio
@pytest.mark.integration
async def test_list_printers_hides_access_codes_and_flags_known_ones(
    async_client: AsyncClient, db_session, printer_factory
):
    await _connect(db_session)
    await printer_factory(serial_number=A1M.serial_number)
    with (
        patch("backend.app.services.tigertag.refresh", new=AsyncMock(return_value=SESSION)),
        patch("backend.app.services.tigertag.list_bambu_printers", new=AsyncMock(return_value=[P1S, A1M, NO_CODE])),
    ):
        response = await async_client.get("/api/v1/tigertag/printers")

    assert response.status_code == 200, response.text
    assert "12345678" not in response.text and "87654321" not in response.text
    by_id = {p["device_id"]: p for p in response.json()}
    assert by_id["dev-p1s"]["importable"] is True
    assert by_id["cloud_0309DA4A0503102"]["already_added"] is True
    assert by_id["cloud_0309DA4A0503102"]["importable"] is False
    assert by_id["dev-nocode"]["has_access_code"] is False
    assert by_id["dev-nocode"]["importable"] is False


@pytest.mark.asyncio
@pytest.mark.integration
async def test_import_adds_printers_and_reports_each_one(async_client: AsyncClient, db_session, printer_factory):
    await _connect(db_session)
    await printer_factory(serial_number=A1M.serial_number)
    with (
        patch("backend.app.services.tigertag.refresh", new=AsyncMock(return_value=SESSION)),
        patch("backend.app.services.tigertag.list_bambu_printers", new=AsyncMock(return_value=[P1S, A1M, NO_CODE])),
    ):
        response = await async_client.post(
            "/api/v1/tigertag/printers/import",
            json={"device_ids": ["dev-p1s", "cloud_0309DA4A0503102", "dev-nocode", "gone"]},
        )

    assert response.status_code == 200, response.text
    status = {r["device_id"]: r["status"] for r in response.json()}
    assert status == {
        "dev-p1s": "added",
        "cloud_0309DA4A0503102": "exists",
        "dev-nocode": "failed",
        "gone": "not_found",
    }
    added = (await db_session.execute(select(Printer).where(Printer.serial_number == P1S.serial_number))).scalar_one()
    assert (added.name, added.ip_address, added.access_code, added.model) == (
        "P1S Tech",
        "192.168.1.49",
        "12345678",
        "P1S",
    )


@pytest.mark.asyncio
@pytest.mark.integration
async def test_import_reports_a_printer_that_cannot_be_reached(
    async_client: AsyncClient, db_session, _printer_probe_ok
):
    await _connect(db_session)
    _printer_probe_ok.return_value = {"success": False}
    with (
        patch("backend.app.services.tigertag.refresh", new=AsyncMock(return_value=SESSION)),
        patch("backend.app.services.tigertag.list_bambu_printers", new=AsyncMock(return_value=[P1S])),
    ):
        response = await async_client.post("/api/v1/tigertag/printers/import", json={"device_ids": ["dev-p1s"]})

    assert response.status_code == 200
    [result] = response.json()
    assert result["status"] == "failed"
    assert "Could not connect" in result["error"]
    assert (await db_session.execute(select(Printer))).first() is None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_an_expired_sign_in_is_forgotten(async_client: AsyncClient, db_session):
    await _connect(db_session)
    with patch("backend.app.services.tigertag.refresh", new=AsyncMock(side_effect=TigerTagAuthError("expired"))):
        response = await async_client.get("/api/v1/tigertag/printers")
    assert response.status_code == 401
    status = await async_client.get("/api/v1/tigertag/status")
    assert status.json()["connected"] is False


@pytest.mark.asyncio
@pytest.mark.integration
async def test_a_rotated_refresh_token_is_stored(async_client: AsyncClient, db_session):
    await _connect(db_session)
    rotated = TigerSession(uid="uid1", id_token="id", refresh_token="refresh-2", api_key="key", project_id="proj")
    with (
        patch("backend.app.services.tigertag.refresh", new=AsyncMock(return_value=rotated)),
        patch("backend.app.services.tigertag.list_bambu_printers", new=AsyncMock(return_value=[])),
    ):
        await async_client.get("/api/v1/tigertag/printers")
    row = (
        await db_session.execute(select(Settings).where(Settings.key == tigertag.SETTING_REFRESH_TOKEN))
    ).scalar_one()
    await db_session.refresh(row)
    assert row.value == "refresh-2"
