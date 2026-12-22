"""Local-only dashboard, reminders and the separately approved booking trial."""
import asyncio
import base64
import hmac
import logging
import os
from typing import Literal
from contextlib import asynccontextmanager, suppress
from datetime import date, timedelta
from pathlib import Path
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from pydantic import BaseModel, ConfigDict
from . import __version__
from .calendar import discover, CALENDAR, DiscoveryResult, DiscoveryError
from .calendar_export import calendar_export
from .store import Store, now
from .trial import POLL_SECONDS, Trial, TrialError
from .trial_runner import run_trial

STATIC=Path(__file__).parent/"static"
log=logging.getLogger("nextfit")

class Settings(BaseModel):
    model_config=ConfigDict(extra="forbid")
    paused: bool
    holiday_from: date | None=None
    holiday_to: date | None=None
class Toggle(BaseModel):
    model_config=ConfigDict(extra="forbid")
    enabled: bool

class Follow(BaseModel):
    model_config=ConfigDict(extra="forbid")
    location_scope: Literal["room", "facility"] = "room"

class TrialRule(BaseModel):
    model_config=ConfigDict(extra="forbid")
    rule_id: int | None

class TrialMode(BaseModel):
    model_config=ConfigDict(extra="forbid")
    mode: Literal["enabled", "paused", "disabled"]

class TrialNotifications(BaseModel):
    model_config=ConfigDict(extra="forbid")
    desktop_events: list[Literal["success", "failure", "session", "manual"]]


def create_app(db_path=None, discovery=discover, background=True, *, approved_trial_rule=None):
    store=Store(db_path or os.getenv("NEXTFIT_DB","data/nextfit.db"))
    sync_lock=asyncio.Lock()
    trial_wake=asyncio.Event()
    if background and approved_trial_rule is None:
        configured_rule = os.getenv("NEXTFIT_TRIAL_APPROVED_RULE_ID", "")
        if configured_rule:
            approved_trial_rule = int(configured_rule)
            if approved_trial_rule < 1:
                raise ValueError("NEXTFIT_TRIAL_APPROVED_RULE_ID must identify a single real rule")
    trial = Trial(store, now, approved_rule=approved_trial_rule)
    interval=int(os.getenv("NEXTFIT_DISCOVERY_INTERVAL_MINUTES","0"))
    if interval and interval<60:
        raise ValueError("Discovery interval must be 0 or at least 60 minutes")
    password=os.getenv("NEXTFIT_DASHBOARD_PASSWORD","")
    state={"syncing":False}
    async def read_calendar():
        state["syncing"]=True
        state["last_attempt"]=now()
        try:
            result=await asyncio.to_thread(discovery)
            if isinstance(result, DiscoveryResult):
                items, warning = result.items, result.warning
            else:
                items, warning = result, ""
            if not items:
                raise DiscoveryError("No recognizable occurrences")
            await asyncio.to_thread(store.import_classes,items,"perfectmind",warning=warning)
            return True
        except DiscoveryError as e:
            log.warning("Public discovery failed: %s", str(e))
            await asyncio.to_thread(store.sync_failed,"Public discovery failed: "+str(e))
        except Exception as e:
            log.warning("Public discovery failed: %s",type(e).__name__)
            await asyncio.to_thread(store.sync_failed,"Public discovery failed ("+type(e).__name__+"). Check local diagnostics and try later.")
        finally:
            state["syncing"]=False
        return False

    async def refresh():
        if sync_lock.locked(): return
        async with sync_lock:
            await read_calendar()
    async def worker():
        while True:
            try:
                await asyncio.to_thread(store.tick)
            except Exception:
                log.exception("Scheduler error")
            await asyncio.sleep(10)
    async def discovery_worker():
        while True:
            recent=state.get("last_attempt")
            if not sync_lock.locked() and (recent is None or now()-recent>=timedelta(minutes=interval)):
                await refresh()
            await asyncio.sleep(30)

    async def execute_trial(run):
        try:
            async with sync_lock:
                recent = state.get("last_attempt")
                if recent is not None:
                    await asyncio.sleep(max(0, 60 - (now() - recent).total_seconds()))
                refreshed = await asyncio.to_thread(trial.running, run) and await read_calendar()
            if refreshed:
                await asyncio.to_thread(run_trial, trial, run)
            else:
                await asyncio.to_thread(trial.finish, run, "blocked", "The trial stopped before a fresh public calendar could be verified.")
        except Exception:
            log.error("Controlled trial stopped unexpectedly")
            await asyncio.to_thread(trial.finish, run, "failure", "The trial stopped unexpectedly. Review Activity before taking another action.")

    async def trial_worker():
        active = job = None
        try:
            while True:
                if job is not None and job.done():
                    try:
                        await job
                    except Exception:
                        log.error("Controlled trial outcome could not be saved")
                    active = job = None
                trial_wake.clear()
                try:
                    run, delay = await asyncio.to_thread(trial.poll, active.authorization.run_id if active else None)
                    if run is not None:
                        active, job = run, asyncio.create_task(execute_trial(run))
                except Exception:
                    delay = POLL_SECONDS
                    log.error("Controlled trial scheduler check failed")
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(trial_wake.wait(), timeout=delay)
        finally:
            if job is not None and not job.done():
                await asyncio.to_thread(trial.stop_running, active)
                await job

    @asynccontextmanager
    async def lifespan(app):
        tasks=[asyncio.create_task(worker()), asyncio.create_task(trial_worker())] if background else []
        if background and interval: tasks.append(asyncio.create_task(discovery_worker()))
        try:
            yield
        finally:
            for task in tasks: task.cancel()
            for task in tasks:
                with suppress(asyncio.CancelledError): await task
    app=FastAPI(title="NextFit",version=__version__,lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)
    app.state.store=store
    app.add_middleware(TrustedHostMiddleware,allowed_hosts=["localhost","127.0.0.1","[::1]"]+(["testserver"] if not background else []))

    @app.middleware("http")
    async def protect(request:Request,call_next):
        if password:
            header=request.headers.get("authorization","")
            try:
                expected=("nextfit:"+password).encode()
                supplied=base64.b64decode(header[6:],validate=True) if header.startswith("Basic ") else b""
                valid=hmac.compare_digest(expected,supplied)
            except ValueError: valid=False
            if not valid:
                return HTMLResponse("Authentication required",401,headers={"WWW-Authenticate":'Basic realm="NextFit"'})
        if request.method not in {"GET","HEAD","OPTIONS"} and request.headers.get("x-nextfit-request")!="dashboard":
            return JSONResponse({"detail":"Missing same-origin request header"},403)
        response=await call_next(request)
        response.headers["Cache-Control"]="no-store"
        response.headers["X-Content-Type-Options"]="nosniff"
        response.headers["X-Frame-Options"]="DENY"
        response.headers["Content-Security-Policy"]="default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        response.headers["Referrer-Policy"]="no-referrer"
        return response

    @app.get("/",response_class=HTMLResponse)
    def index(): return (STATIC/"index.html").read_text()
    @app.get("/api/dashboard")
    def dashboard():
        return {**store.dashboard(),"syncing":state["syncing"],"calendar_url":CALENDAR,
                "live_booking":False,"version":__version__,"booking_trial":trial.snapshot()}

    def trial_control(control, *args):
        try:
            control(*args)
        except TrialError as error:
            raise HTTPException(409, str(error)) from None
        trial_wake.set()
        return trial.snapshot()

    @app.put("/api/trial/rule")
    async def select_trial_rule(value: TrialRule):
        return trial_control(trial.select_rule, value.rule_id)

    @app.put("/api/trial/mode")
    async def set_trial_mode(value: TrialMode):
        return trial_control(trial.set_mode, value.mode)

    @app.put("/api/trial/notifications")
    async def set_trial_notifications(value: TrialNotifications):
        return trial_control(trial.set_desktop_events, value.desktop_events)

    @app.post("/api/trial/continue")
    async def continue_trial():
        return trial_control(trial.continue_manual)
    @app.get("/calendar/confirmed.ics")
    def confirmed_calendar():
        return Response(calendar_export(store.confirmed_classes()), media_type="text/calendar",
                        headers={"Content-Disposition": 'attachment; filename="nextfit-confirmed.ics"'})
    @app.post("/api/discover")
    async def sync():
        if sync_lock.locked(): raise HTTPException(409,"Discovery already running")
        if state.get("last_attempt") and now()-state["last_attempt"]<timedelta(minutes=1):
            raise HTTPException(429,"Wait one minute between public refreshes")
        await refresh()
        return {"settings":store.dashboard()["settings"]}
    @app.post("/api/demo")
    def demo(): return {"count":store.seed_demo()}
    @app.post("/api/follow/{class_id:path}")
    def follow(class_id:str, value: Follow | None = None):
        try: store.follow(class_id, location_scope=value.location_scope if value else "room")
        except KeyError: raise HTTPException(404,"Class not found")
        except ValueError as error: raise HTTPException(422, str(error)) from None
        return {"ok":True}
    @app.patch("/api/rules/{rid}")
    def toggle(rid:int, value:Toggle):
        try: store.toggle_rule(rid,value.enabled)
        except KeyError: raise HTTPException(404,"Rule not found")
        return {"ok":True}
    @app.put("/api/settings")
    def set_settings(value:Settings):
        try: store.set_settings(value.paused,value.holiday_from.isoformat() if value.holiday_from else None,value.holiday_to.isoformat() if value.holiday_to else None)
        except ValueError as e: raise HTTPException(422,str(e))
        return {"ok":True}
    @app.post("/api/tick")
    def tick(): return {"processed":store.tick()}
    app.mount("/static",StaticFiles(directory=STATIC),name="static")
    return app

def run():
    import uvicorn
    uvicorn.run(create_app(),host=os.getenv("NEXTFIT_HOST","127.0.0.1"),port=int(os.getenv("NEXTFIT_PORT","8765")))
if __name__=="__main__": run()
