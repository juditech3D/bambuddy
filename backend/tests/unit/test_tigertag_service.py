"""Tiger Studio client: Firestore decoding and printer mapping."""

from __future__ import annotations

import httpx
import pytest

from backend.app.services import tigertag
from backend.app.services.tigertag import TigerSession, TigerTagAuthError

# Shaped like a real Tiger Studio ``printers/bambulab/devices`` document.
DOC = {
    "name": "projects/p/databases/(default)/documents/users/u/printers/bambulab/devices/Dn45mFR3X9bFyykt4gyb",
    "fields": {
        "printerName": {"stringValue": "P1S Tech"},
        "printerModelId": {"stringValue": "3"},
        "broker": {"stringValue": "192.168.1.49"},
        "serialNumber": {"stringValue": "01p09c480803399"},
        "accessCode": {"stringValue": "12345678"},
        "password": {"stringValue": "12345678"},
        "isActive": {"booleanValue": False},
        "sortIndex": {"integerValue": "1"},
        "discovery": {"mapValue": {"fields": {"ip": {"stringValue": "192.168.1.49"}}}},
        "units": {
            "mapValue": {
                "fields": {
                    "ext_0": {
                        "mapValue": {
                            "fields": {
                                "slots": {
                                    "arrayValue": {
                                        "values": [
                                            {
                                                "mapValue": {
                                                    "fields": {
                                                        "uids": {
                                                            "arrayValue": {"values": [{"stringValue": "TigerData_1"}]}
                                                        }
                                                    }
                                                }
                                            }
                                        ]
                                    }
                                }
                            }
                        }
                    }
                }
            }
        },
    },
}


def test_document_is_decoded():
    doc = tigertag.decode_document(DOC)
    assert doc["id"] == "Dn45mFR3X9bFyykt4gyb"
    assert doc["sortIndex"] == 1
    assert doc["isActive"] is False
    assert doc["units"]["ext_0"]["slots"][0]["uids"] == ["TigerData_1"]


def test_printer_is_mapped():
    printer = tigertag.printer_from_document(tigertag.decode_document(DOC))
    assert printer.device_id == "Dn45mFR3X9bFyykt4gyb"
    assert printer.name == "P1S Tech"
    assert printer.serial_number == "01P09C480803399"
    assert printer.ip_address == "192.168.1.49"
    assert printer.access_code == "12345678"
    assert printer.model == "P1S"


def test_documented_fields_are_enough():
    printer = tigertag.printer_from_document(
        {
            "id": "x",
            "printerName": "Atelier",
            "printerModelId": "x1-carbon",
            "broker": "10.0.0.2",
            "serialNumber": "S1",
            "password": "abc",
        }
    )
    assert (printer.ip_address, printer.access_code, printer.model) == ("10.0.0.2", "abc", None)


def _transport(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_sign_in_uses_the_public_config():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "tigertag-cdn.web.app":
            return httpx.Response(200, json={"apiKey": "K", "projectId": "P"})
        assert request.url.params["key"] == "K"
        return httpx.Response(200, json={"localId": "U", "idToken": "I", "refreshToken": "R"})

    async with _transport(handler) as client:
        session = await tigertag.sign_in("a@b.c", "pw", client)
    assert (session.uid, session.refresh_token, session.project_id) == ("U", "R", "P")


@pytest.mark.asyncio
async def test_wrong_password_is_an_auth_error():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "tigertag-cdn.web.app":
            return httpx.Response(200, json={"apiKey": "K", "projectId": "P"})
        return httpx.Response(400, json={"error": {"message": "INVALID_LOGIN_CREDENTIALS"}})

    async with _transport(handler) as client:
        with pytest.raises(TigerTagAuthError):
            await tigertag.sign_in("a@b.c", "pw", client)


@pytest.mark.asyncio
async def test_list_follows_pages():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.headers["Authorization"] == "Bearer I"
        assert request.url.path.endswith("/users/U/printers/bambulab/devices")
        if "pageToken" not in request.url.params:
            return httpx.Response(200, json={"documents": [DOC], "nextPageToken": "n"})
        return httpx.Response(200, json={"documents": [DOC]})

    session = TigerSession(uid="U", id_token="I", refresh_token="R", api_key="K", project_id="P")
    async with _transport(handler) as client:
        printers = await tigertag.list_bambu_printers(session, client)
    assert len(printers) == 2 and len(calls) == 2
