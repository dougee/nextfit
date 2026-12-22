"""Local-only dashboard and durable scheduler. No live booking submission."""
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
from .calendar import discover, CALENDAR, DiscoveryResult, DiscoveryError
from .calendar_export import calendar_export
from .store import Store, now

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

def create_app(db_path=None, discovery=discover, background=True):
    store=Store(db_path or os.getenv("NEXTFIT_DB","data/nextfit.db"))
    sync_lock=asyncio.Lock()
    interval=int(os.getenv("NEXTFIT_DISCOVERY_INTERVAL_MINUTES","0"))
    if interval and interval<60:
        raise ValueError("Discovery interval must be 0 or at least 60 minutes")
    password=os.getenv("NEXTFIT_DASHBOARD_PASSWORD","")
    state={"syncing":False}
    async def refresh():
        if sync_lock.locked(): return
        async with sync_lock:
            state["syncing"]=True
            state["last_attempt"]=now()
            try:
                result=await asyncio.to_thread(discovery)
                if isinstance(result, DiscoveryResult):
                    items, warning = result.items, result.warning
                else:
                    # Retain compatibility with injected fixture/adapter lists.
                    items, warning = result, ""
                if not items:
                    raise DiscoveryError("No recognizable occurrences")
                await asyncio.to_thread(store.import_classes,items,"perfectmind",warning=warning)
            except DiscoveryError as e:
                # Only fixed parser messages and counts, never raw page contents.
                log.warning("Public discovery failed: %s", str(e))
                await asyncio.to_thread(store.sync_failed,"Public discovery failed: "+str(e))
            except Exception as e:
                # Do not expose arbitrary browser logs or potential account data.
                log.warning("Public discovery failed: %s",type(e).__name__)
                await asyncio.to_thread(store.sync_failed,"Public discovery failed ("+type(e).__name__+"). Check local diagnostics and try later.")
            finally:
                state["syncing"]=False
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
    @asynccontextmanager
    async def lifespan(app):
        tasks=[asyncio.create_task(worker())] if background else []
        if background and interval: tasks.append(asyncio.create_task(discovery_worker()))
        try:
            yield
        finally:
            for task in tasks: task.cancel()
            for task in tasks:
                with suppress(asyncio.CancelledError): await task
    app=FastAPI(title="NextFit",version="0.1.2",lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)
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
        return {**store.dashboard(),"syncing":state["syncing"],"calendar_url":CALENDAR,"live_booking":False,"version":"0.1.2"}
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
