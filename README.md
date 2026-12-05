# MDP Hospital Delivery Robot: App Layer & Delivery Logic

Owner: Riddhik Bose (26BCE1160). Covers the staff web app, the delivery state machine, the audit log and system integration.

Runs on a laptop today with a **simulated robot**. Later the same code runs on the Raspberry Pi with the real robot (`ROBOT=ros`); nothing else changes.

## Run it

Needs Python 3.10 or newer.

```bash
cd mdp-delivery-app
python -m venv .venv
# Windows:        .venv\Scripts\activate
# macOS / Linux:  source .venv/bin/activate
pip install -r requirements.txt

uvicorn app.main:app --reload
```

Open <http://127.0.0.1:8000>.

Optional settings (environment variables):

| Variable | Default | Meaning |
|---|---|---|
| `SIM_SPEED` | `1.5` | Simulated robot speed in m/s. Use `4` for a faster demo |
| `PICKUP_TIMEOUT` | `120` | Seconds the robot waits at the ward for a PIN before returning |
| `DB_PATH` | `data/mdp.db` | SQLite file. Delete it to start with an empty history |
| `ROBOT` | `mock` | `ros` = use the real robot over ROS 2 (Phase 2) |

Windows example: `set SIM_SPEED=4` then `uvicorn app.main:app`.

## Run the tests

```bash
pytest -q        # 21 tests: state machine + full delivery flows
```

## Demo script for Review 3 (about 3 minutes)

1. **Send a delivery:** pick Ward C, enter a name and contents, then press *Send robot*. A 4-digit PIN appears.
2. Watch the status move Waiting → Dispatched → Driving, with the progress bar filling.
3. **Safety:** press *Person ahead*. The robot pauses and a banner shows why. Press *Path clear* and it resumes. Both events appear in the log.
4. **Arrival:** enter a **wrong** PIN first. It is rejected and logged. Then enter the correct PIN and the box unlocks.
5. **Confirm receipt:** enter "Nurse Ravi" and confirm. The box relocks and the robot returns home.
6. Show the **event log** (every step timestamped) and the **history/statistics** (success rate, average delivery time, safety stops). These feed the Results slide.
7. Failure handling: press *Make next trip fail*, send again, and show it returns home marked *failed*. Or press *Cancel delivery* mid-trip.

## Structure

```
app/
  state_machine.py  States, events and the allowed-transition table (pure Python)
  manager.py        Runs a delivery: robot + state machine + DB + live updates
  robot.py          RobotInterface + MockRobot (simulated corridor)
  robot_ros.py      Phase 2 skeleton: same interface over ROS 2 (untested)
  db.py             SQLite: deliveries + audit event log + statistics
  main.py           FastAPI: REST API + WebSocket /ws
  static/index.html Staff web app
tests/              pytest
```

## Delivery state machine

```
WAITING --dispatch--> DISPATCHED --nav_started--> DRIVING --nav_succeeded--> ARRIVED
ARRIVED --unlock_ok (correct PIN)--> UNLOCKED --receipt_confirmed--> CONFIRMED
CONFIRMED --start_return--> RETURNING --returned_home--> WAITING

DRIVING   --nav_failed-->      FAILED  --start_return--> RETURNING
ARRIVED   --pickup_timeout-->  RETURNING            (outcome: not_collected)
DISPATCHED/DRIVING/ARRIVED/UNLOCKED --abort--> ABORTED --start_return--> RETURNING
RETURNING --nav_failed-->      ERROR   --reset (manual)--> WAITING
DRIVING/RETURNING: safety_stop / safety_clear = pause / resume (no state change, logged)
```

Rules: one delivery at a time; the PIN is shown only to the sender; 5 wrong PINs lock out unlocking; if the box is open when a delivery is cancelled, it is relocked first.

## API

| Method | Path | Body |
|---|---|---|
| GET | `/api/status` | — |
| GET | `/api/waypoints` | — |
| POST | `/api/deliveries` | `{destination, requested_by, note}` → `{delivery_id, pin}` |
| GET | `/api/deliveries` | — (history) |
| GET | `/api/events?delivery_id=` | — (audit log) |
| GET | `/api/stats` | — |
| POST | `/api/unlock` | `{pin}` |
| POST | `/api/confirm` | `{received_by}` |
| POST | `/api/abort` | — |
| POST | `/api/reset` | — (only from ERROR) |
| WS | `/ws` | live status snapshots |
| POST | `/api/sim/safety`, `/api/sim/fail_next` | simulation only |

## Interface contract with the team (Phase 2)

| Teammate | Interface | Type |
|---|---|---|
| Hardik (navigation) | `/navigate_to_pose` | action `nav2_msgs/NavigateToPose` (goal pose, feedback distance_remaining, result) |
| Sarvesh (safety) | `/safety/status` | topic `std_msgs/String`: clear / person / obstacle / estop |
| Soorya (ESP32 latch) | `/payload/set_latch` | service `std_srvs/SetBool` (true = lock) |
| Hardik | waypoint poses for HOME, WARD_A, WARD_B, WARD_C | fill `POSES` in `robot_ros.py` |

The safety layer must stop the motors on its own. The app only displays and logs safety stops.

## Next steps

- [ ] Agree on the interface contract above with the team
- [ ] First real hardware: drive the latch from the *Unlock* button (`/payload/set_latch`)
- [ ] Subscribe to `/safety/status` from Sarvesh's node
- [ ] Send navigation goals to Hardik's planner; record corridor trials
- [ ] Measure obstacle-to-stop reaction time from the event log plus wheel velocity
