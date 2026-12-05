"""FastAPI server: REST API for staff actions + WebSocket for live status.

Run:  uvicorn app.main:app --reload
Then open http://127.0.0.1:8000
"""
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .db import Database
from .manager import DeliveryManager, ManagerError
from .robot import WAYPOINTS, MockRobot

STATIC = Path(__file__).parent / "static"
state: dict = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    if os.getenv("ROBOT", "mock") == "ros":
        import asyncio
        from .robot_ros import RosRobot  # needs ROS 2 installed (Raspberry Pi)
        robot = RosRobot(asyncio.get_running_loop())
    else:
        robot = MockRobot(speed_mps=float(os.getenv("SIM_SPEED", "1.5")))
    db = Database(os.getenv("DB_PATH", "data/mdp.db"))
    state["robot"] = robot
    state["manager"] = DeliveryManager(
        robot, db, pickup_timeout_s=float(os.getenv("PICKUP_TIMEOUT", "120")))
    yield


app = FastAPI(title="MDP Hospital Delivery Robot – App Layer", lifespan=lifespan)


def mgr() -> DeliveryManager:
    return state["manager"]


async def run(coro):
    try:
        return await coro
    except ManagerError as e:
        raise HTTPException(status_code=409, detail=str(e))


class NewDelivery(BaseModel):
    destination: str
    requested_by: str = Field(min_length=1, max_length=60)
    note: str = Field(default="", max_length=200)


class PinIn(BaseModel):
    pin: str = Field(pattern=r"^\d{4}$")


class ConfirmIn(BaseModel):
    received_by: str = Field(default="", max_length=60)


class SafetyIn(BaseModel):
    status: str = Field(pattern=r"^(clear|person|obstacle|estop)$")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/waypoints")
def waypoints():
    return [{"id": k, **v} for k, v in WAYPOINTS.items()]


@app.get("/api/status")
def status():
    return mgr().snapshot()


@app.post("/api/deliveries")
async def create_delivery(body: NewDelivery):
    return await run(mgr().create_delivery(body.destination, body.requested_by, body.note))


@app.get("/api/deliveries")
def list_deliveries():
    return mgr().db.list_deliveries()


@app.get("/api/events")
def list_events(delivery_id: int | None = None):
    return mgr().db.list_events(delivery_id)


@app.get("/api/stats")
def stats():
    return mgr().db.stats()


@app.post("/api/unlock")
async def unlock(body: PinIn):
    await run(mgr().unlock(body.pin))
    return {"ok": True}


@app.post("/api/confirm")
async def confirm(body: ConfirmIn):
    await run(mgr().confirm(body.received_by))
    return {"ok": True}


@app.post("/api/abort")
async def abort():
    await run(mgr().abort())
    return {"ok": True}


@app.post("/api/reset")
async def reset():
    await run(mgr().reset())
    return {"ok": True}


# ---- Simulation controls (demo only; remove when the real robot is connected)
def sim_robot() -> MockRobot:
    if not isinstance(state["robot"], MockRobot):
        raise HTTPException(status_code=400, detail="Simulation controls are off: real robot connected.")
    return state["robot"]


@app.post("/api/sim/safety")
def sim_safety(body: SafetyIn):
    sim_robot().set_safety(body.status)
    return {"ok": True}


@app.post("/api/sim/fail_next")
def sim_fail_next():
    sim_robot().fail_next = True
    return {"ok": True}


@app.websocket("/ws")
async def ws(websocket: WebSocket):
    await websocket.accept()
    q = mgr().subscribe()
    try:
        await websocket.send_json(mgr().snapshot())
        while True:
            await websocket.send_json(await q.get())
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        mgr().unsubscribe(q)
