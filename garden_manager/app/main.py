"""Garden Manager: FastAPI application, REST API and background jobs."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from pathlib import Path
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from starlette.types import ASGIApp, Receive, Scope, Send

from . import ha_client
from .database import DEFAULT_ZONE, Conflict, Database, NotFound, format_dose, parse_utc, utc_iso
from .ha_client import UNAVAILABLE, HAClient, HAError, domain_of, friendly_name, is_on

VERSION = "1.0.0"
STATIC_DIR = Path(__file__).resolve().parent / "static"
INGRESS_PEERS = frozenset({"172.30.32.2", "127.0.0.1", "::1"})

TICK_SECONDS = 5
SYNC_SECONDS = 300
FIRST_SYNC = timedelta(days=7)
SYNC_OVERLAP = timedelta(days=1)
HARVEST_SOON_DAYS = 14
MAX_WATER_MINUTES = 180
DEFAULT_RAIN_MM = 5.0
DEFAULT_OPTIONS = {"climate_zone": DEFAULT_ZONE, "notification_service": "", "default_unit": "metric"}

log = logging.getLogger("garden_manager")


def load_options() -> dict[str, str]:
    """Read the options chosen in Home Assistant, falling back to the defaults."""
    path = Path(os.environ.get("GARDEN_OPTIONS_PATH", "/data/options.json"))
    options = dict(DEFAULT_OPTIONS)
    if path.is_file():
        try:
            stored = json.loads(path.read_text(encoding="utf-8"))
            options |= {k: str(stored[k]).strip() for k in options if stored.get(k)}
        except (OSError, ValueError, AttributeError) as err:
            log.error("Could not read %s, using default options: %s", path, err)
    elif not os.environ.get("SUPERVISOR_TOKEN"):
        options["notification_service"] = "notify.mobile_app_demo_phone"
    return options


# ---------------------------------------------------------------------- request models

Compass = Literal["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
Month = Annotated[int, Field(ge=1, le=12)]
WaterEntity = Annotated[str, Field(pattern=r"^(switch|valve|script)\.[a-z0-9_]+$", max_length=255)]
RainEntity = Annotated[str, Field(pattern=r"^(binary_sensor|sensor)\.[a-z0-9_]+$", max_length=255)]
Notes = Annotated[str, Field(max_length=2000)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class BedIn(Model):
    name: str = Field(min_length=1, max_length=60)
    width_cm: int = Field(ge=20, le=2000)
    length_cm: int = Field(ge=20, le=2000)
    orientation: Compass = "N"
    sun: Literal["Full Sun", "Part Shade", "Full Shade"] = "Full Sun"
    notes: Notes = ""
    water_entity: WaterEntity | None = None
    water_minutes: int = Field(default=10, ge=1, le=MAX_WATER_MINUTES)
    rain_entity: RainEntity | None = None
    rain_threshold: float | None = Field(default=None, gt=0, le=1000)


class CropIn(Model):
    name: str = Field(min_length=1, max_length=60)
    family: str = Field(min_length=1, max_length=60)
    spacing_cm: int = Field(ge=2, le=500)
    days_to_maturity: int = Field(ge=1, le=2000)
    seedling_days: int = Field(default=0, ge=0, le=365)
    harvest_days: int = Field(default=28, ge=1, le=365)
    sun: Literal["Full Sun", "Part Shade"]
    water_needs: Literal["Low", "Medium", "High"]
    sow_months: list[Month] = []
    transplant_months: list[Month] = []
    harvest_months: list[Month] = []
    companions: list[str] = []
    antagonists: list[str] = []
    notes: Notes = ""

    @field_validator("sow_months", "transplant_months", "harvest_months")
    @classmethod
    def _tidy_months(cls, months: list[int]) -> list[int]:
        return sorted(set(months))


class Spot(Model):
    x_cm: float = Field(ge=0)
    y_cm: float = Field(ge=0)


class PlantingIn(Model):
    bed_id: int
    crop_id: str
    method: Literal["seed", "seedling"] = "seedling"
    planted_on: date | None = None
    variety: str = Field(default="", max_length=80)
    notes: Notes = ""
    positions: list[Spot] = Field(min_length=1, max_length=200)


class PlantEdit(Model):
    x_cm: float = Field(ge=0)
    y_cm: float = Field(ge=0)
    method: Literal["seed", "seedling"]
    planted_on: date
    variety: str = Field(max_length=80)
    notes: Notes


class HarvestIn(Model):
    weight_g: float | None = Field(default=None, gt=0, le=1_000_000)
    quantity: int | None = Field(default=None, ge=1, le=100_000)
    notes: Notes = ""
    remove: bool = False
    group: bool = False


class RemoveIn(Model):
    reason: str = Field(default="", max_length=200)
    group: bool = False


class FeedIn(Model):
    product: str = Field(min_length=1, max_length=80)
    feed_type: Literal["liquid", "granular", "foliar"]
    dose_amount: float | None = Field(default=None, gt=0, le=100_000)
    dose_unit: Literal["mL", "g"] = "mL"
    dose_per: float | None = Field(default=None, gt=0, le=100_000)
    dose_per_unit: Literal["L", "m2", "plant"] = "L"
    interval_days: int = Field(ge=1, le=730)
    next_due: date
    bed_id: int | None = None
    crop_id: str | None = None
    notes: Notes = ""


class ActivityIn(Model):
    type: Literal["watering", "feeding", "note"]
    bed_id: int | None = None
    occurred_at: datetime | None = None
    title: str = Field(default="", max_length=120)
    duration_min: float | None = Field(default=None, gt=0, le=1440)
    litres: float | None = Field(default=None, gt=0, le=100_000)
    notes: Notes = ""

    @model_validator(mode="after")
    def _has_content(self) -> ActivityIn:
        if self.type == "watering" and self.bed_id is None:
            raise ValueError("Choose the bed you watered.")
        if self.type != "watering" and not (self.title or self.notes):
            raise ValueError("Write something to log.")
        return self


class WaterStart(Model):
    minutes: int | None = Field(default=None, ge=1, le=MAX_WATER_MINUTES)


class RainSettings(Model):
    rain_entity: RainEntity | None = None
    rain_threshold: float = Field(default=DEFAULT_RAIN_MM, gt=0, le=1000)


def apply_changes(model: type[Model], current: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    """Validate a partial update as if the whole record had been sent."""
    try:
        merged = model.model_validate({k: current[k] for k in model.model_fields} | changes)
    except ValidationError as err:
        raise RequestValidationError(err.errors()) from err
    return merged.model_dump(mode="json")


# ---------------------------------------------------------------------- watering


class Garden:
    """Shared state plus everything that involves both the database and Home Assistant."""

    def __init__(self, db: Database, ha: HAClient, options: dict[str, str]) -> None:
        self.db, self.ha, self.options = db, ha, options
        self.meta: dict[str, Any] = {}
        self.timezone: tzinfo | None = None  # None means the system time zone
        self.location = ""
        self._water_lock = asyncio.Lock()
        self._sync_lock = asyncio.Lock()

    def now(self) -> datetime:
        return datetime.now(UTC).astimezone(self.timezone)

    def today(self) -> date:
        return self.now().date()

    def to_utc(self, moment: datetime | None) -> str:
        """Read a time without an offset as local garden time."""
        if moment is None:
            return utc_iso()
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=self.timezone) if self.timezone else moment.astimezone()
        if moment > datetime.now(UTC) + timedelta(minutes=5):
            raise Conflict("That time is in the future.")
        return utc_iso(moment)

    async def refresh_config(self) -> None:
        config = await self.ha.get_config()
        self.location = config.get("location_name") or ""
        if name := config.get("time_zone"):
            try:
                self.timezone = ZoneInfo(name)
            except (OSError, ValueError, LookupError):
                log.warning("Unknown time zone %r, using the system time zone", name)

    # A run is stored before anything is switched on, and its end time lives in the database,
    # so a crash or restart in the middle can never leave a valve open for good.

    async def start_water(self, bed: dict[str, Any], minutes: int) -> None:
        entity_id = bed["water_entity"]
        if not entity_id:
            raise Conflict("Link this bed to a switch, valve or script first.")
        async with self._water_lock:
            state = (await self.ha.get_state(entity_id))["state"]
            if state == "unavailable":
                raise HAError("Home Assistant says that entity is unavailable, so watering wasn't started.", 409)
            if is_on(state):
                raise Conflict("That zone is already on.")
            run = await run_in_threadpool(self.db.start_run, entity_id, datetime.now(UTC), minutes)
            try:
                await ha_client.set_water(self.ha, entity_id, True)
            except HAError as err:
                # The request may have arrived even though the reply did not, so switch off again.
                with suppress(HAError):
                    await ha_client.set_water(self.ha, entity_id, False)
                await run_in_threadpool(self.db.update_run, run["id"], status="failed",
                                        ended_at=utc_iso(), last_error=str(err))
                raise
            if domain_of(entity_id) == "script":
                # A script decides for itself how long it runs, so there is nothing to time.
                await self._finish_run(run, "started", timed=False)

    async def stop_water(self, bed: dict[str, Any]) -> None:
        entity_id = bed["water_entity"]
        if not entity_id:
            raise Conflict("This bed isn't linked to a watering entity.")
        async with self._water_lock:
            run = next((r for r in await run_in_threadpool(self.db.active_runs)
                        if r["entity_id"] == entity_id), None)
            try:
                await ha_client.set_water(self.ha, entity_id, False)
            except HAError as err:
                if run:  # keep trying in the background
                    await run_in_threadpool(self.db.update_run, run["id"], ends_at=utc_iso(), last_error=str(err))
                raise
            if run:
                await self._finish_run(run, "stopped")

    async def _finish_run(self, run: dict[str, Any], status: str, timed: bool = True) -> None:
        now = datetime.now(UTC)
        elapsed = (now - parse_utc(run["started_at"])).total_seconds() / 60
        await run_in_threadpool(self.db.update_run, run["id"], status=status, ended_at=utc_iso(now), last_error=None)
        for bed in await run_in_threadpool(self.db.beds_using, run["entity_id"]):
            await run_in_threadpool(self.db.add_activity, {
                "type": "watering", "source": "app", "title": "Watered",
                "occurred_at": run["started_at"], "bed_id": bed["id"],
                "entity_id": run["entity_id"], "duration_min": round(elapsed, 1) if timed else None,
            })

    async def check_runs(self) -> None:
        """Switch off runs whose time is up. Failures are retried on the next check."""
        async with self._water_lock:
            for run in await run_in_threadpool(self.db.active_runs):
                time_is_up = datetime.now(UTC) >= parse_utc(run["ends_at"])
                if not time_is_up and not await self._closed_elsewhere(run):
                    continue
                try:
                    # Sent even when it looks closed already, in case that state is stale.
                    await ha_client.set_water(self.ha, run["entity_id"], False)
                    await self._finish_run(run, "completed" if time_is_up else "stopped")
                except HAError as err:
                    if run["last_error"] != str(err):
                        log.error("Could not switch off %s, retrying: %s", run["entity_id"], err)
                        await run_in_threadpool(self.db.update_run, run["id"], last_error=str(err))

    async def _closed_elsewhere(self, run: dict[str, Any]) -> bool:
        """Whether someone switched a running zone off from outside Garden Manager."""
        if datetime.now(UTC) - parse_utc(run["started_at"]) < timedelta(minutes=1):
            return False  # give a slow valve time to report that it opened
        try:
            state = (await self.ha.get_states()).get(run["entity_id"])
        except HAError:
            return False
        return state is not None and state["state"].lower() in {"off", "closed"}

    async def stop_all(self) -> None:
        """Close everything Garden Manager opened before it shuts down."""

        async def stop(run: dict[str, Any]) -> None:
            try:
                async with asyncio.timeout(10):
                    await ha_client.set_water(self.ha, run["entity_id"], False)
                await self._finish_run(run, "stopped")
            except (HAError, TimeoutError) as err:
                log.error("Could not switch off %s while stopping, will retry on start: %s", run["entity_id"], err)

        async with self._water_lock:
            await asyncio.gather(*map(stop, await run_in_threadpool(self.db.active_runs)))

    async def sync_history(self) -> int:
        """Copy irrigation that Home Assistant ran by itself into the activity log."""
        added = 0
        async with self._sync_lock:
            beds = await run_in_threadpool(self.db.list_beds)
            for entity_id in sorted({b["water_entity"] for b in beds if b["water_entity"]}):
                now, key = datetime.now(UTC), _sync_key(entity_id)
                last = await run_in_threadpool(self.db.get_setting, key)
                start = max(now - FIRST_SYNC, parse_utc(last) - SYNC_OVERLAP) if last else now - FIRST_SYNC
                try:
                    history = await self.ha.get_history(entity_id, start, now)
                    name = friendly_name((await self.ha.get_states()).get(entity_id) or {"entity_id": entity_id})
                except HAError as err:
                    if err.status == 404:
                        log.warning("Home Assistant has no history for %s", entity_id)
                        continue
                    raise
                for begun, ended in ha_client.on_periods(history, start):
                    if await run_in_threadpool(self.db.run_near, entity_id, begun, timedelta(minutes=2)):
                        continue  # already logged by finish_run
                    for bed in (b for b in beds if b["water_entity"] == entity_id):
                        added += await run_in_threadpool(self.db.add_synced_activity, {
                            "type": "watering", "title": f"{name} ran", "occurred_at": utc_iso(begun),
                            "bed_id": bed["id"], "bed_name": bed["name"], "entity_id": entity_id,
                            "duration_min": round((ended - begun).total_seconds() / 60, 1),
                            "external_key": f"ha:{entity_id}:{bed['id']}:{int(begun.timestamp())}",
                        })
                await run_in_threadpool(self.db.set_setting, key, utc_iso(now))
        return added

    def _rain_status(self, bed: dict[str, Any], default: dict[str, Any],
                     states: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
        entity_id = bed["rain_entity"] or default["rain_entity"]
        if not entity_id:
            return None
        threshold = bed["rain_threshold"] or default["rain_threshold"]
        state = states.get(entity_id) or {"entity_id": entity_id, "state": "unavailable"}
        numeric = state["state"].lower() not in UNAVAILABLE and _is_number(state["state"])
        return {
            "entity_id": entity_id, "name": friendly_name(state), "state": state["state"],
            "unit": (state.get("attributes") or {}).get("unit_of_measurement", ""),
            "threshold": threshold if numeric else None,
            "paused": ha_client.rain_skip_active(entity_id, state["state"], threshold),
            "own": bool(bed["rain_entity"]),
        }

    def rain_settings(self) -> dict[str, Any]:
        return RainSettings.model_validate(self.db.get_setting("rain", {})).model_dump()

    async def watering_overview(self) -> dict[str, Any]:
        """Live state of every bed's zone. Still useful, with less in it, when HA is down."""
        beds = await run_in_threadpool(self.db.list_beds)
        last = await run_in_threadpool(self.db.last_watered)
        runs = {r["entity_id"]: r for r in await run_in_threadpool(self.db.active_runs)}
        rain = await run_in_threadpool(self.rain_settings)
        states, error = {}, None
        try:
            states = await self.ha.get_states()
        except HAError as err:
            error = str(err)
        zones = []
        for bed in beds:
            entity_id, state = bed["water_entity"], None
            if entity_id:
                state = states.get(entity_id) or {"entity_id": entity_id, "state": "unavailable"}
            run = runs.get(entity_id)
            zones.append({
                "bed_id": bed["id"], "bed_name": bed["name"], "minutes": bed["water_minutes"],
                "entity_id": entity_id,
                "entity_name": friendly_name(state) if state else None,
                "domain": domain_of(entity_id) if entity_id else None,
                "state": state["state"] if state else None,
                "on": is_on(state["state"]) if state else False,
                "run": {k: run[k] for k in ("started_at", "ends_at", "minutes", "last_error")} if run else None,
                "last_watered": last.get(bed["id"]),
                "rain": self._rain_status(bed, rain, states),
            })
        default = self._rain_status({"rain_entity": None, "rain_threshold": None}, rain, states)
        return {"zones": zones, "rain": default, "rain_settings": rain, "error": error}

    def due_summary(self) -> dict[str, Any]:
        """Feeds that are due and crops that are ready, or nearly ready, to pick."""
        today = self.today()
        feeds = self.db.list_feeds()
        groups: dict[tuple[Any, ...], dict[str, Any]] = {}
        for plant in self.db.list_plants():
            first, last = date.fromisoformat(plant["harvest_from"]), date.fromisoformat(plant["harvest_to"])
            if not first - timedelta(days=HARVEST_SOON_DAYS) <= today <= last + timedelta(days=30):
                continue
            key = (plant["bed_id"], plant["crop_id"], plant["planted_on"], plant["method"])
            group = groups.setdefault(key, {
                k: plant[k] for k in ("bed_id", "bed_name", "crop_id", "crop_name", "harvest_from", "harvest_to")
            } | {"plant_id": plant["id"], "count": 0, "days": (first - today).days, "past": today > last})
            group["count"] += 1
        month = today.month
        return {
            "feeds_due": [f for f in feeds if f["next_due"] <= today.isoformat()],
            "feeds_next": [f for f in feeds if f["next_due"] > today.isoformat()][:3],
            "harvest": sorted(groups.values(), key=lambda g: g["harvest_from"]),
            "plant_now": [
                {"id": c["id"], "name": c["name"], "family": c["family"],
                 "sow": month in c["sow_months"], "transplant": month in c["transplant_months"]}
                for c in self.db.list_crops() if month in {*c["sow_months"], *c["transplant_months"]}
            ],
        }

    def reminder_text(self) -> str:
        """The due reminder as plain text, or an empty string when nothing is due."""
        due, lines = self.due_summary(), []
        if due["feeds_due"]:
            lines.append("Feeds due:")
            for feed in due["feeds_due"]:
                where = " in ".join(filter(None, (feed["crop_name"], feed["bed_name"])))
                late = (self.today() - date.fromisoformat(feed["next_due"])).days
                dose = f", {text}" if (text := format_dose(feed)) else ""
                overdue = f" ({late} {'day' if late == 1 else 'days'} overdue)" if late else ""
                lines.append(f"• {feed['product']} for {where}{dose}{overdue}")
        ready = [g for g in due["harvest"] if g["days"] <= 0 and not g["past"]]
        if ready:
            lines.append("Ready to harvest:")
            lines += [f"• {g['crop_name']} in {g['bed_name']}" for g in ready]
        return "\n".join(lines)

    async def notify(self, title: str, message: str) -> str:
        target = self.options["notification_service"]
        if not target:
            raise Conflict("Set notification_service in the Garden Manager configuration first.")
        await ha_client.send_notification(self.ha, target, title, message)
        return target


def _sync_key(entity_id: str) -> str:
    return f"synced:{entity_id}"


def _is_number(text: str) -> bool:
    try:
        float(text)
    except ValueError:
        return False
    return True


async def repeat(job: Callable[[], Awaitable[Any]], seconds: float, name: str) -> None:
    """Run a job forever. A failure is logged and never ends the loop."""
    while True:
        try:
            await job()
        except HAError as err:
            log.warning("%s: %s", name, err)
        except Exception:
            log.exception("%s failed", name)
        await asyncio.sleep(seconds)


# ---------------------------------------------------------------------- application


class IngressOnly:
    """Refuse connections that don't come from the Home Assistant ingress proxy.

    Ingress has already authenticated the user, so nothing else may talk to this server.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and (scope.get("client") or ("",))[0] not in INGRESS_PEERS:
            await JSONResponse({"detail": "Open Garden Manager from Home Assistant."}, 403)(scope, receive, send)
            return
        await self.app(scope, receive, send)


def readable_errors(errors: Any) -> str:
    """Turn validation errors into sentences a person can act on."""
    lines = []
    for err in errors:
        field = next((str(p) for p in reversed(err["loc"]) if isinstance(p, str) and p != "body"), "")
        message = err["msg"].removeprefix("Value error, ")
        lines.append(f"{field.replace('_', ' ').capitalize()}: {message}" if field else message)
    return ". ".join(dict.fromkeys(line.rstrip(".") for line in lines)) + "."


def create_app(db: Database | None = None, ha: HAClient | None = None,
               options: dict[str, str] | None = None) -> FastAPI:
    supervised = bool(os.environ.get("SUPERVISOR_TOKEN"))
    garden = Garden(db or Database(), ha or ha_client.create_client(), options or load_options())

    async def sync_job() -> None:
        await garden.refresh_config()
        await garden.sync_history()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        garden.meta = await run_in_threadpool(garden.db.initialise, garden.options["climate_zone"])
        log.info("Garden Manager %s ready (%s mode, database %s)", VERSION, garden.ha.mode, garden.db.path)
        jobs = [
            asyncio.create_task(repeat(garden.check_runs, TICK_SECONDS, "Watering check")),
            asyncio.create_task(repeat(sync_job, SYNC_SECONDS, "Home Assistant sync")),
        ]
        yield
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        await garden.stop_all()
        await garden.ha.close()

    app = FastAPI(
        title="Garden Manager", version=VERSION, lifespan=lifespan,
        # Swagger UI needs absolute URLs and a CDN, so it is only offered on a desktop.
        docs_url=None if supervised else "/api/docs", redoc_url=None,
        openapi_url=None if supervised else "/api/openapi.json",
        redirect_slashes=False,  # a redirect would escape the ingress path
    )
    app.state.garden = garden
    if supervised:
        app.add_middleware(IngressOnly)
    db = garden.db

    @app.exception_handler(NotFound)
    async def not_found(_: Request, err: NotFound) -> JSONResponse:
        return JSONResponse({"detail": str(err)}, 404)

    @app.exception_handler(Conflict)
    async def conflict(_: Request, err: Conflict) -> JSONResponse:
        return JSONResponse({"detail": str(err)}, 409)

    @app.exception_handler(HAError)
    async def ha_failed(_: Request, err: HAError) -> JSONResponse:
        return JSONResponse({"detail": str(err)}, err.status)

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, err: RequestValidationError) -> JSONResponse:
        return JSONResponse({"detail": readable_errors(err.errors())}, 422)

    # ---------------------------------------------------------------- general

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/api/health")
    def health() -> dict[str, str]:
        db.get_setting("health")
        return {"status": "ok"}

    @app.get("/api/status")
    async def status() -> dict[str, Any]:
        connected, error = True, None
        try:
            await garden.ha.get_states()
        except HAError as err:
            connected, error = False, str(err)
        now = garden.now()
        season = next((s for s in garden.meta["seasons"] if now.month in s["months"]), None)
        return {
            "version": VERSION, "mode": garden.ha.mode, "connected": connected, "error": error,
            "today": now.date().isoformat(), "time_zone": getattr(garden.timezone, "key", None),
            "location": garden.location, "options": garden.options,
            "region": garden.meta["region"]["name"], "season": season,
            "max_water_minutes": MAX_WATER_MINUTES,
        }

    @app.get("/api/dashboard")
    def dashboard() -> dict[str, Any]:
        return garden.due_summary()

    # ---------------------------------------------------------------- crops

    @app.get("/api/crops")
    def list_crops() -> list[dict[str, Any]]:
        return db.list_crops()

    @app.post("/api/crops", status_code=201)
    def create_crop(crop: CropIn) -> dict[str, Any]:
        return db.create_crop(crop.model_dump())

    @app.patch("/api/crops/{crop_id}")
    def update_crop(crop_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        return db.update_crop(crop_id, apply_changes(CropIn, db.get_crop(crop_id), changes))

    @app.post("/api/crops/{crop_id}/reset")
    def reset_crop(crop_id: str) -> dict[str, Any]:
        return db.reset_crop(crop_id, garden.options["climate_zone"])

    @app.delete("/api/crops/{crop_id}", status_code=204)
    def delete_crop(crop_id: str) -> None:
        db.delete_crop(crop_id)

    # ---------------------------------------------------------------- beds and plants

    @app.get("/api/beds")
    def list_beds() -> list[dict[str, Any]]:
        return db.list_beds()

    @app.post("/api/beds", status_code=201)
    def create_bed(bed: BedIn) -> dict[str, Any]:
        if bed.water_entity:
            db.set_setting(_sync_key(bed.water_entity), None)  # read its past week again for this bed
        return db.create_bed(bed.model_dump())

    @app.patch("/api/beds/{bed_id}")
    async def update_bed(bed_id: int, changes: dict[str, Any]) -> dict[str, Any]:
        current = await run_in_threadpool(db.get_bed, bed_id)
        values = apply_changes(BedIn, current, changes)
        if values["water_entity"] != current["water_entity"]:
            await _require_idle(current)
            if values["water_entity"]:
                await run_in_threadpool(db.set_setting, _sync_key(values["water_entity"]), None)
        return await run_in_threadpool(db.update_bed, bed_id, values)

    @app.delete("/api/beds/{bed_id}", status_code=204)
    async def delete_bed(bed_id: int) -> None:
        await _require_idle(await run_in_threadpool(db.get_bed, bed_id))
        await run_in_threadpool(db.delete_bed, bed_id)

    async def _require_idle(bed: dict[str, Any]) -> None:
        runs = await run_in_threadpool(db.active_runs)
        if any(r["entity_id"] == bed["water_entity"] for r in runs):
            raise Conflict("This bed is being watered. Turn the water off first.")

    @app.get("/api/plants")
    def list_plants(bed_id: int | None = None, archived: bool = False) -> list[dict[str, Any]]:
        return db.list_plants(bed_id, archived)

    @app.post("/api/plants", status_code=201)
    def create_plants(planting: PlantingIn) -> list[dict[str, Any]]:
        values = planting.model_dump(mode="json", exclude={"positions"})
        planted_on = planting.planted_on or garden.today()
        values["planted_on"] = planted_on.isoformat()
        # A planting entered after the fact belongs on its own day in the activity log.
        backdated = datetime.combine(planted_on, time(12)) if planted_on < garden.today() else None
        return db.create_plants(values, [p.model_dump() for p in planting.positions], garden.to_utc(backdated))

    @app.patch("/api/plants/{plant_id}")
    def update_plant(plant_id: int, changes: dict[str, Any]) -> dict[str, Any]:
        return db.update_plant(plant_id, apply_changes(PlantEdit, db.get_plant(plant_id), changes))

    @app.post("/api/plants/{plant_id}/harvest")
    def harvest_plant(plant_id: int, harvest: HarvestIn) -> dict[str, Any]:
        return db.finish_plant(
            plant_id, today=garden.today().isoformat(), occurred_at=utc_iso(), harvest=True,
            archive=harvest.remove, group=harvest.group, weight_g=harvest.weight_g,
            quantity=harvest.quantity, notes=harvest.notes,
        )

    @app.post("/api/plants/{plant_id}/remove")
    def remove_plant(plant_id: int, removal: RemoveIn) -> dict[str, Any]:
        return db.finish_plant(
            plant_id, today=garden.today().isoformat(), occurred_at=utc_iso(), harvest=False,
            archive=True, group=removal.group, reason=removal.reason,
        )

    @app.delete("/api/plants/{plant_id}", status_code=204)
    def delete_plant(plant_id: int) -> None:
        db.delete_plant(plant_id)

    # ---------------------------------------------------------------- feeding

    @app.get("/api/feeds")
    def list_feeds() -> list[dict[str, Any]]:
        return db.list_feeds()

    @app.post("/api/feeds", status_code=201)
    def create_feed(feed: FeedIn) -> dict[str, Any]:
        return db.create_feed(feed.model_dump(mode="json"))

    @app.patch("/api/feeds/{feed_id}")
    def update_feed(feed_id: int, changes: dict[str, Any]) -> dict[str, Any]:
        return db.update_feed(feed_id, apply_changes(FeedIn, db.get_feed(feed_id), changes))

    @app.delete("/api/feeds/{feed_id}", status_code=204)
    def delete_feed(feed_id: int) -> None:
        db.delete_feed(feed_id)

    @app.post("/api/feeds/{feed_id}/apply")
    def apply_feed(feed_id: int) -> dict[str, Any]:
        return db.apply_feed(feed_id, garden.today(), utc_iso())

    # ---------------------------------------------------------------- activity log

    @app.get("/api/activity")
    def list_activity(
        bed_id: int | None = None,
        type: Annotated[list[str] | None, Query()] = None,
        before: Annotated[str | None, Query(pattern=r"^[0-9TZ:-]{20},\d+$")] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 30,
    ) -> dict[str, Any]:
        cursor = None
        if before:
            at, _, row_id = before.partition(",")
            cursor = (at, int(row_id))
        items = db.list_activity(bed_id=bed_id, types=type, before=cursor, limit=limit + 1)
        page = items[:limit]
        more = f"{page[-1]['occurred_at']},{page[-1]['id']}" if len(items) > limit else None
        return {"items": page, "next": more}

    @app.post("/api/activity", status_code=201)
    def add_activity(entry: ActivityIn) -> dict[str, Any]:
        values = entry.model_dump(exclude={"occurred_at"})
        titles = {"watering": "Watered by hand", "feeding": "Fed", "note": "Note"}
        values["title"] = values["title"] or titles[entry.type]
        return db.add_activity(values | {"source": "manual", "occurred_at": garden.to_utc(entry.occurred_at)})

    @app.delete("/api/activity/{activity_id}", status_code=204)
    def delete_activity(activity_id: int) -> None:
        db.delete_activity(activity_id)

    # ---------------------------------------------------------------- watering and Home Assistant

    @app.get("/api/watering")
    async def watering() -> dict[str, Any]:
        return await garden.watering_overview()

    @app.put("/api/watering/rain")
    async def set_rain(settings: RainSettings) -> dict[str, Any]:
        await run_in_threadpool(db.set_setting, "rain", settings.model_dump())
        return await garden.watering_overview()

    @app.post("/api/beds/{bed_id}/water/start")
    async def start_water(bed_id: int, request: WaterStart) -> dict[str, Any]:
        bed = await run_in_threadpool(db.get_bed, bed_id)
        await garden.start_water(bed, request.minutes or bed["water_minutes"])
        return await garden.watering_overview()

    @app.post("/api/beds/{bed_id}/water/stop")
    async def stop_water(bed_id: int) -> dict[str, Any]:
        await garden.stop_water(await run_in_threadpool(db.get_bed, bed_id))
        return await garden.watering_overview()

    @app.post("/api/ha/sync")
    async def sync_now() -> dict[str, int]:
        return {"added": await garden.sync_history()}

    @app.get("/api/ha/states")
    async def ha_states(domains: Annotated[str, Query(pattern=r"^[a-z_,]*$")] = "") -> list[dict[str, Any]]:
        """Entities for the pickers, read live from Home Assistant."""
        wanted = set(filter(None, domains.split(",")))
        states = await garden.ha.get_states()
        rows = [
            {"entity_id": s["entity_id"], "name": friendly_name(s), "state": s["state"],
             "device_class": (s.get("attributes") or {}).get("device_class"),
             "unit": (s.get("attributes") or {}).get("unit_of_measurement", "")}
            for s in states.values() if not wanted or domain_of(s["entity_id"]) in wanted
        ]
        return sorted(rows, key=lambda r: (str(r["name"]).lower(), r["entity_id"]))

    @app.post("/api/notifications/test")
    async def test_notification() -> dict[str, str]:
        target = await garden.notify("Garden Manager", "Test message. Reminders will arrive here.")
        return {"sent_to": target}

    @app.post("/api/notifications/due")
    async def due_notification() -> dict[str, str | None]:
        message = await run_in_threadpool(garden.reminder_text)
        if not message:
            return {"sent_to": None}
        return {"sent_to": await garden.notify("In the garden today", message)}

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
app = create_app()
