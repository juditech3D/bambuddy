"""Tiger Studio (TigerTag) account client.

Tiger Studio keeps a user's printers and filament in a standard Firebase
project, documented for third-party integrations at
https://github.com/TigerTag-Project/TigerTag_Firebase_Integration. The user
signs in with their own TigerTag account (email + password); the security
rules only let them read and write their own ``users/{uid}/...`` documents.

Only the REST endpoints are used, so no Firebase SDK is needed:

* the public project config (``init.json``) gives the API key and project id,
* Identity Toolkit signs in and Secure Token refreshes the 1-hour id token,
* the Firestore REST API reads the documents.

The refresh token is the only long-lived credential, and it is kept
server-side like the other integration secrets.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import httpx

logger = logging.getLogger(__name__)

INIT_CONFIG_URL = "https://tigertag-cdn.web.app/__/firebase/init.json"
SIGN_IN_URL = "https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword"
REFRESH_URL = "https://securetoken.googleapis.com/v1/token"
FIRESTORE_URL = "https://firestore.googleapis.com/v1/projects/{project}/databases/(default)/documents"

TIMEOUT = 20.0

# Settings rows. The refresh token is the credential; the rest is bookkeeping.
SETTING_REFRESH_TOKEN = "tigertag_refresh_token"
SETTING_UID = "tigertag_uid"
SETTING_EMAIL = "tigertag_email"
SETTING_API_KEY = "tigertag_api_key"
SETTING_PROJECT_ID = "tigertag_project_id"
ALL_SETTINGS = (SETTING_REFRESH_TOKEN, SETTING_UID, SETTING_EMAIL, SETTING_API_KEY, SETTING_PROJECT_ID)

# Tiger Studio's ``printerModelId`` for Bambu Lab printers
# (data/printers/bbl_printer_models.json in TigerTag-Studio-Manager), mapped to
# the short model names Bambuddy stores. The names already match.
BAMBU_MODELS = {
    "1": "A1 Mini",
    "2": "A1",
    "3": "P1S",
    "4": "P1P",
    "5": "X1C",
    "6": "X1E",
    "7": "H2S",
    "8": "H2D",
    "9": "H2D Pro",
    "10": "P2S",
    "11": "H2C",
    "12": "X2D",
    "13": "A2L",
    "14": "H3C",
    "15": "P3C",
}

# Firebase auth errors that mean the stored credential is gone for good.
_DEAD_CREDENTIAL_ERRORS = ("TOKEN_EXPIRED", "USER_DISABLED", "USER_NOT_FOUND", "INVALID_REFRESH_TOKEN")
_BAD_LOGIN_ERRORS = ("INVALID_LOGIN_CREDENTIALS", "EMAIL_NOT_FOUND", "INVALID_PASSWORD", "INVALID_EMAIL")


class TigerTagError(Exception):
    """Tiger Studio could not be reached or answered with an error."""


class TigerTagAuthError(TigerTagError):
    """The credentials were refused: the user has to sign in again."""


@dataclass
class TigerSession:
    """What a successful sign-in or refresh leaves behind."""

    uid: str
    id_token: str
    refresh_token: str
    api_key: str
    project_id: str


@dataclass
class TigerPrinter:
    """A Bambu Lab printer as Tiger Studio stores it."""

    device_id: str
    name: str
    serial_number: str | None
    ip_address: str | None
    access_code: str | None
    model: str | None


def _firebase_error(response: httpx.Response) -> str:
    try:
        return str(response.json().get("error", {}).get("message", "")) or response.reason_phrase
    except ValueError:
        return response.reason_phrase


async def fetch_config(client: httpx.AsyncClient) -> tuple[str, str]:
    """The public Firebase API key and project id."""
    try:
        response = await client.get(INIT_CONFIG_URL)
        response.raise_for_status()
        config = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise TigerTagError(f"Could not load the Tiger Studio configuration: {exc}") from exc
    api_key, project_id = config.get("apiKey"), config.get("projectId")
    if not api_key or not project_id:
        raise TigerTagError("The Tiger Studio configuration is missing apiKey or projectId")
    return api_key, project_id


async def sign_in(email: str, password: str, client: httpx.AsyncClient | None = None) -> TigerSession:
    """Sign in with the TigerTag account's email and password."""
    async with _client(client) as http:
        api_key, project_id = await fetch_config(http)
        try:
            response = await http.post(
                SIGN_IN_URL,
                params={"key": api_key},
                json={"email": email, "password": password, "returnSecureToken": True},
            )
        except httpx.HTTPError as exc:
            raise TigerTagError(f"Could not reach Tiger Studio: {exc}") from exc
        if response.status_code != 200:
            error = _firebase_error(response)
            if any(code in error for code in _BAD_LOGIN_ERRORS):
                raise TigerTagAuthError("Wrong email or password")
            raise TigerTagError(f"Tiger Studio sign-in failed: {error}")
        data = response.json()
        return TigerSession(
            uid=data["localId"],
            id_token=data["idToken"],
            refresh_token=data["refreshToken"],
            api_key=api_key,
            project_id=project_id,
        )


async def refresh(
    api_key: str, project_id: str, refresh_token: str, client: httpx.AsyncClient | None = None
) -> TigerSession:
    """A fresh id token. The refresh token may rotate: always store the new one."""
    async with _client(client) as http:
        try:
            response = await http.post(
                REFRESH_URL,
                params={"key": api_key},
                json={"grant_type": "refresh_token", "refresh_token": refresh_token},
            )
        except httpx.HTTPError as exc:
            raise TigerTagError(f"Could not reach Tiger Studio: {exc}") from exc
        if response.status_code != 200:
            error = _firebase_error(response)
            if any(code in error for code in _DEAD_CREDENTIAL_ERRORS):
                raise TigerTagAuthError("The Tiger Studio sign-in has expired")
            raise TigerTagError(f"Tiger Studio token refresh failed: {error}")
        data = response.json()
        return TigerSession(
            uid=data["user_id"],
            id_token=data["id_token"],
            refresh_token=data["refresh_token"],
            api_key=api_key,
            project_id=project_id,
        )


def decode_value(value: dict[str, Any]) -> Any:
    """A Firestore REST typed value as plain Python."""
    if "stringValue" in value:
        return value["stringValue"]
    if "integerValue" in value:
        return int(value["integerValue"])
    if "doubleValue" in value:
        return float(value["doubleValue"])
    if "booleanValue" in value:
        return value["booleanValue"]
    if "timestampValue" in value:
        return value["timestampValue"]
    if "mapValue" in value:
        return {k: decode_value(v) for k, v in value["mapValue"].get("fields", {}).items()}
    if "arrayValue" in value:
        return [decode_value(v) for v in value["arrayValue"].get("values", [])]
    return None


def decode_document(document: dict[str, Any]) -> dict[str, Any]:
    fields = {k: decode_value(v) for k, v in document.get("fields", {}).items()}
    fields.setdefault("id", document.get("name", "").rsplit("/", 1)[-1])
    return fields


async def list_documents(session: TigerSession, path: str, client: httpx.AsyncClient | None = None) -> list[dict]:
    """Every document of a collection under the signed-in user's own tree."""
    url = f"{FIRESTORE_URL.format(project=session.project_id)}/users/{session.uid}/{path}"
    documents: list[dict] = []
    page_token: str | None = None
    async with _client(client) as http:
        while True:
            params: dict[str, Any] = {"pageSize": 200}
            if page_token:
                params["pageToken"] = page_token
            try:
                response = await http.get(url, params=params, headers={"Authorization": f"Bearer {session.id_token}"})
            except httpx.HTTPError as exc:
                raise TigerTagError(f"Could not reach Tiger Studio: {exc}") from exc
            if response.status_code in (401, 403):
                raise TigerTagAuthError("Tiger Studio refused access to the account data")
            if response.status_code != 200:
                raise TigerTagError(f"Tiger Studio answered {response.status_code} for {path}")
            body = response.json()
            documents.extend(decode_document(d) for d in body.get("documents", []))
            page_token = body.get("nextPageToken")
            if not page_token:
                return documents


def printer_from_document(doc: dict[str, Any]) -> TigerPrinter:
    """A Tiger Studio ``printers/bambulab/devices`` document as a printer."""
    serial = doc.get("serialNumber") or (doc.get("discovery") or {}).get("serial")
    ip = doc.get("broker") or (doc.get("discovery") or {}).get("ip")
    # Newer Tiger Studio versions write ``accessCode``; the documented field
    # is ``password``. Both hold the printer's LAN access code.
    access_code = doc.get("accessCode") or doc.get("password")
    model_id = doc.get("printerModelId")
    return TigerPrinter(
        device_id=str(doc.get("id", "")),
        name=(doc.get("printerName") or serial or "Bambu Lab printer").strip(),
        serial_number=str(serial).strip().upper() if serial else None,
        ip_address=str(ip).strip() if ip else None,
        access_code=str(access_code) if access_code else None,
        model=BAMBU_MODELS.get(str(model_id)) if model_id is not None else None,
    )


async def list_bambu_printers(session: TigerSession, client: httpx.AsyncClient | None = None) -> list[TigerPrinter]:
    docs = await list_documents(session, "printers/bambulab/devices", client)
    return [printer_from_document(d) for d in docs]


class _client:
    """Use the caller's client, or open (and close) a short-lived one."""

    def __init__(self, client: httpx.AsyncClient | None):
        self._given = client
        self._own: httpx.AsyncClient | None = None

    async def __aenter__(self) -> httpx.AsyncClient:
        if self._given is not None:
            return self._given
        self._own = httpx.AsyncClient(timeout=TIMEOUT)
        return self._own

    async def __aexit__(self, *exc: object) -> None:
        if self._own is not None:
            await self._own.aclose()
