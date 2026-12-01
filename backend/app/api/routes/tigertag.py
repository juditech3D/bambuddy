"""Tiger Studio (TigerTag) integration routes.

Sign in to the user's TigerTag account and import the Bambu Lab printers it
already knows (IP, serial number, LAN access code), so they don't have to be
typed in twice. The access codes never leave the server: the list shows only
whether one is stored, and the import reads them again from Tiger Studio.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes.printers import create_printer
from backend.app.api.routes.settings import get_setting, set_setting
from backend.app.core.auth import RequirePermissionIfAuthEnabled
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.models.printer import Printer
from backend.app.models.settings import Settings
from backend.app.models.user import User
from backend.app.schemas.printer import PrinterCreate
from backend.app.services import tigertag
from backend.app.services.tigertag import TigerSession, TigerTagAuthError, TigerTagError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/tigertag", tags=["tigertag"])


class TigerStatus(BaseModel):
    connected: bool
    email: str | None = None


class TigerLoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=320)
    password: str = Field(..., min_length=1, max_length=4096)


class TigerPrinterItem(BaseModel):
    device_id: str
    name: str
    serial_number: str | None
    ip_address: str | None
    model: str | None
    has_access_code: bool
    already_added: bool
    importable: bool


class TigerImportRequest(BaseModel):
    device_ids: list[str] = Field(..., min_length=1, max_length=50)


class TigerImportResult(BaseModel):
    device_id: str
    name: str
    status: str  # "added" | "exists" | "failed" | "not_found"
    printer_id: int | None = None
    error: str | None = None


async def _status(db: AsyncSession) -> TigerStatus:
    token = await get_setting(db, tigertag.SETTING_REFRESH_TOKEN)
    return TigerStatus(connected=bool(token), email=await get_setting(db, tigertag.SETTING_EMAIL) if token else None)


async def _store_session(db: AsyncSession, session: TigerSession, email: str | None = None) -> None:
    await set_setting(db, tigertag.SETTING_REFRESH_TOKEN, session.refresh_token)
    await set_setting(db, tigertag.SETTING_UID, session.uid)
    await set_setting(db, tigertag.SETTING_API_KEY, session.api_key)
    await set_setting(db, tigertag.SETTING_PROJECT_ID, session.project_id)
    if email is not None:
        await set_setting(db, tigertag.SETTING_EMAIL, email)
    await db.commit()


async def _clear_session(db: AsyncSession) -> None:
    await db.execute(delete(Settings).where(Settings.key.in_(tigertag.ALL_SETTINGS)))
    await db.commit()


async def _session(db: AsyncSession) -> TigerSession:
    """A live session from the stored refresh token, or 401."""
    refresh_token = await get_setting(db, tigertag.SETTING_REFRESH_TOKEN)
    api_key = await get_setting(db, tigertag.SETTING_API_KEY)
    project_id = await get_setting(db, tigertag.SETTING_PROJECT_ID)
    if not (refresh_token and api_key and project_id):
        raise HTTPException(status_code=401, detail="Not connected to Tiger Studio")
    try:
        session = await tigertag.refresh(api_key, project_id, refresh_token)
    except TigerTagAuthError:
        await _clear_session(db)
        raise HTTPException(status_code=401, detail="The Tiger Studio sign-in has expired, sign in again")
    except TigerTagError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    if session.refresh_token != refresh_token:
        await _store_session(db, session)
    return session


async def _tiger_printers(db: AsyncSession) -> list[tigertag.TigerPrinter]:
    session = await _session(db)
    try:
        return await tigertag.list_bambu_printers(session)
    except TigerTagAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    except TigerTagError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


def _importable(p: tigertag.TigerPrinter) -> bool:
    return bool(p.serial_number and p.ip_address and p.access_code)


@router.get("/status", response_model=TigerStatus)
async def get_status(
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User | None = RequirePermissionIfAuthEnabled(Permission.SETTINGS_READ),
):
    """Whether a Tiger Studio account is connected, and which one."""
    return await _status(db)


@router.post("/login", response_model=TigerStatus)
async def login(
    body: TigerLoginRequest,
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User | None = RequirePermissionIfAuthEnabled(Permission.SETTINGS_UPDATE),
):
    """Sign in with the TigerTag account. Only the refresh token is kept."""
    email = body.email.strip()
    try:
        session = await tigertag.sign_in(email, body.password)
    except TigerTagAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    except TigerTagError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    await _store_session(db, session, email=email)
    logger.info("Connected to Tiger Studio")
    return await _status(db)


@router.post("/logout", response_model=TigerStatus)
async def logout(
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User | None = RequirePermissionIfAuthEnabled(Permission.SETTINGS_UPDATE),
):
    """Forget the Tiger Studio account. Imported printers are kept."""
    await _clear_session(db)
    return await _status(db)


@router.get("/printers", response_model=list[TigerPrinterItem])
async def list_printers(
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User | None = RequirePermissionIfAuthEnabled(Permission.PRINTERS_CREATE),
):
    """The Bambu Lab printers in the Tiger Studio account, without their access codes."""
    printers = await _tiger_printers(db)
    known = set((await db.execute(select(Printer.serial_number))).scalars().all())
    return [
        TigerPrinterItem(
            device_id=p.device_id,
            name=p.name,
            serial_number=p.serial_number,
            ip_address=p.ip_address,
            model=p.model,
            has_access_code=bool(p.access_code),
            already_added=p.serial_number in known,
            importable=_importable(p) and p.serial_number not in known,
        )
        for p in printers
    ]


@router.post("/printers/import", response_model=list[TigerImportResult])
async def import_printers(
    body: TigerImportRequest,
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User | None = RequirePermissionIfAuthEnabled(Permission.PRINTERS_CREATE),
):
    """Add the chosen Tiger Studio printers to Bambuddy.

    Each one goes through the same path as a printer added by hand, so the
    connection is tested before it is saved, and one failure doesn't stop
    the others.
    """
    by_id = {p.device_id: p for p in await _tiger_printers(db)}
    results: list[TigerImportResult] = []
    for device_id in dict.fromkeys(body.device_ids):
        printer = by_id.get(device_id)
        if printer is None:
            results.append(TigerImportResult(device_id=device_id, name=device_id, status="not_found"))
            continue
        if not _importable(printer):
            results.append(
                TigerImportResult(
                    device_id=device_id,
                    name=printer.name,
                    status="failed",
                    error="Tiger Studio has no IP address, serial number or access code for this printer",
                )
            )
            continue
        existing = (
            await db.execute(select(Printer.id).where(Printer.serial_number == printer.serial_number))
        ).scalar_one_or_none()
        if existing is not None:
            results.append(
                TigerImportResult(device_id=device_id, name=printer.name, status="exists", printer_id=existing)
            )
            continue
        try:
            data = PrinterCreate(
                name=printer.name[:100],
                serial_number=printer.serial_number,
                ip_address=printer.ip_address,
                access_code=printer.access_code,
                model=printer.model,
            )
            created = await create_printer(data, None, db)
        except ValidationError as exc:
            results.append(
                TigerImportResult(
                    device_id=device_id, name=printer.name, status="failed", error=str(exc.errors()[0]["msg"])
                )
            )
            continue
        except HTTPException as exc:
            detail = exc.detail
            message = detail.get("message") if isinstance(detail, dict) else str(detail)
            results.append(TigerImportResult(device_id=device_id, name=printer.name, status="failed", error=message))
            continue
        results.append(TigerImportResult(device_id=device_id, name=printer.name, status="added", printer_id=created.id))
    return results
