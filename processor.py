from cloud_sync import push_to_adafruit

import json
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
import paho.mqtt.client as mqtt

from contract import ALLOWED_SENSORS, validate_event
from policy import DeskState, evaluate_desk

DB_PATH = "course.db"
DEVICE_ID = "mega-01"
TOPIC_TELEMETRY = f"pzir/course/{DEVICE_ID}/telemetry"
TOPIC_COMMAND = f"pzir/course/{DEVICE_ID}/command"
TOPIC_ACK = f"pzir/course/{DEVICE_ID}/ack"
COMMAND_TTL_SEC = 10


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def init_db(path: str = DB_PATH):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS events (
                event_id TEXT PRIMARY KEY,
                device_id TEXT NOT NULL,
                sensor_id TEXT NOT NULL,
                observed_at TEXT NOT NULL,
                received_at TEXT NOT NULL,
                metric TEXT NOT NULL,
                value INTEGER NOT NULL,
                unit TEXT NOT NULL,
                source TEXT NOT NULL
            )
        """)
        db.execute("CREATE INDEX IF NOT EXISTS idx_events_time ON events(device_id, observed_at)")

        db.execute("""
            CREATE TABLE IF NOT EXISTS desk_states (
                sensor_id TEXT PRIMARY KEY,
                occupied INTEGER NOT NULL,
                last_active_at TEXT,
                updated_at TEXT NOT NULL
            )
        """)
        now_str = to_iso(utc_now())
        for sensor in sorted(ALLOWED_SENSORS):
            db.execute(
                "INSERT OR IGNORE INTO desk_states (sensor_id, occupied, last_active_at, updated_at) VALUES (?, 0, NULL, ?)",
                (sensor, now_str),
            )

        db.execute("""
            CREATE TABLE IF NOT EXISTS commands (
                command_id TEXT PRIMARY KEY,
                device_id TEXT NOT NULL,
                sensor_id TEXT NOT NULL,
                action TEXT NOT NULL,
                status TEXT NOT NULL,
                issued_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                ack_at TEXT
            )
        """)


def load_desk_state(sensor_id: str, path: str = DB_PATH) -> DeskState:
    with closing(sqlite3.connect(path)) as db:
        row = db.execute(
            "SELECT occupied, last_active_at FROM desk_states WHERE sensor_id = ?",
            (sensor_id,),
        ).fetchone()
    if not row:
        return DeskState()
    return DeskState(occupied=bool(row[0]), last_active_at=row[1])


def save_desk_state(sensor_id: str, state: DeskState, path: str = DB_PATH):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            """
            INSERT INTO desk_states (sensor_id, occupied, last_active_at, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(sensor_id) DO UPDATE SET
                occupied = excluded.occupied,
                last_active_at = excluded.last_active_at,
                updated_at = excluded.updated_at
            """,
            (sensor_id, int(state.occupied), state.last_active_at, to_iso(utc_now())),
        )


def process_telemetry_event(event: dict, publish_fn, path: str = DB_PATH) -> str:
    """
    Обробляє одну подію телеметрії: валідація -> дедуплікація -> правило -> команда.
    Повертає статус: 'saved', 'duplicate' або викликає ValueError при помилці валідації.
    """
    validate_event(event, expected_device_id=DEVICE_ID)
    received_at = to_iso(utc_now())

    with closing(sqlite3.connect(path)) as db, db:
        cursor = db.execute(
            """
            INSERT OR IGNORE INTO events
            (event_id, device_id, sensor_id, observed_at, received_at, metric, value, unit, source)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event["event_id"],
                event["device_id"],
                event["sensor_id"],
                event["observed_at"],
                received_at,
                event["metric"],
                event["value"],
                event["unit"],
                event["source"],
            ),
        )
        if cursor.rowcount == 0:
            return "duplicate"

    push_to_adafruit(
        f"{event['sensor_id']}:motion={event['value']} ({event['event_id']})",
        sensor_id=event["sensor_id"],
        value=event["value"],
    )
    sensor_id = event["sensor_id"]
    current_state = load_desk_state(sensor_id, path)
    new_state, action = evaluate_desk(current_state, event["value"], event["observed_at"])
    save_desk_state(sensor_id, new_state, path)

    if action:
        now = utc_now()
        cmd_id = "cmd-" + uuid.uuid4().hex[:8]
        issued_at = to_iso(now)
        expires_at = to_iso(now + timedelta(seconds=COMMAND_TTL_SEC))

        cmd_payload = {
            "command_id": cmd_id,
            "device_id": DEVICE_ID,
            "sensor_id": sensor_id,
            "action": action,
            "issued_at": issued_at,
            "expires_at": expires_at,
        }

        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                """
                INSERT INTO commands
                (command_id, device_id, sensor_id, action, status, issued_at, expires_at, ack_at)
                VALUES (?, ?, ?, ?, 'created', ?, ?, NULL)
                """,
                (cmd_id, DEVICE_ID, sensor_id, action, issued_at, expires_at),
            )

        publish_fn(TOPIC_COMMAND, json.dumps(cmd_payload, ensure_ascii=False))

        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                "UPDATE commands SET status = 'sent' WHERE command_id = ? AND status = 'created'",
                (cmd_id,),
            )
        print(f"COMMAND SENT -> id={cmd_id} sensor={sensor_id} action={action}", flush=True)

    return "saved"


def process_ack_message(ack: dict, path: str = DB_PATH):
    cid = ack.get("command_id")
    status = ack.get("status")
    ack_at = ack.get("ack_at") or to_iso(utc_now())
    if not cid or status not in ("applied", "duplicate", "expired"):
        raise ValueError("invalid ack payload")

    with closing(sqlite3.connect(path)) as db, db:
        updated = db.execute(
            """
            UPDATE commands
            SET status = ?, ack_at = ?
            WHERE command_id = ? AND status IN ('created', 'sent', 'unknown')
            """,
            (status, ack_at, cid),
        ).rowcount
    if updated:
        push_to_adafruit(f"ACK:{cid}:{status}")
        print(f"ACK RECEIVED -> id={cid} status={status.upper()}", flush=True)
        


def check_command_timeouts(path: str = DB_PATH):
    now_iso = to_iso(utc_now())
    with closing(sqlite3.connect(path)) as db, db:
        rows = db.execute(
            "SELECT command_id, sensor_id FROM commands WHERE status = 'sent' AND expires_at < ?",
            (now_iso,),
        ).fetchall()
        for cid, sensor_id in rows:
            db.execute("UPDATE commands SET status = 'unknown' WHERE command_id = ?", (cid,))
            print(f"COMMAND TIMEOUT -> id={cid} sensor={sensor_id} status=UNKNOWN", flush=True)


def timeout_watcher(stop_event: threading.Event):
    while not stop_event.is_set():
        check_command_timeouts()
        stop_event.wait(1.0)


def main():
    init_db()
    client_id = "pzir-processor-" + uuid.uuid4().hex[:8]
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)

    def publish_cmd(topic: str, payload: str):
        info = client.publish(topic, payload, qos=1)
        info.wait_for_publish(timeout=5)

    def on_connect(mqtt_client, userdata, flags, reason_code, properties):
        if reason_code == 0:
            mqtt_client.subscribe(TOPIC_TELEMETRY, qos=1)
            mqtt_client.subscribe(TOPIC_ACK, qos=1)
            print(f"PROCESSOR READY | subscribed to {TOPIC_TELEMETRY} & {TOPIC_ACK}", flush=True)
        else:
            print("PROCESSOR CONNECT FAILED:", reason_code, flush=True)

    def on_message(mqtt_client, userdata, message):
        try:
            payload = json.loads(message.payload.decode("utf-8"))
            if message.topic == TOPIC_TELEMETRY:
                res = process_telemetry_event(payload, publish_cmd)
                ev_id = payload.get("event_id")
                sensor = payload.get("sensor_id")
                val = payload.get("value")
                if res == "saved":
                    print(f"SAVED {ev_id} | {sensor} val={val}", flush=True)
                else:
                    print(f"DUPLICATE {ev_id} (ignored)", flush=True)
            elif message.topic == TOPIC_ACK:
                process_ack_message(payload)
        except (ValueError, TypeError, UnicodeDecodeError) as exc:
            print(f"REJECTED [{message.topic}]: {exc}", flush=True)

    client.on_connect = on_connect
    client.on_message = on_message
    client.connect("127.0.0.1", 1883, 60)

    stop_event = threading.Event()
    watcher = threading.Thread(target=timeout_watcher, args=(stop_event,), daemon=True)
    watcher.start()

    try:
        client.loop_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        client.disconnect()


if __name__ == "__main__":
    main()