import argparse
import json
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
import paho.mqtt.client as mqtt

DB_PATH = "agent-state.db"
TOPIC_CMD = "pzir/course/mega-01/command"
TOPIC_ACK = "pzir/course/mega-01/ack"

def init_agent_db(path: str = DB_PATH):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS executed_commands (
                command_id TEXT PRIMARY KEY,
                sensor_id TEXT NOT NULL,
                action TEXT NOT NULL,
                status TEXT NOT NULL,
                ack_at TEXT NOT NULL
            )
        """)

def on_connect(client, userdata, flags, reason_code, properties):
    if reason_code == 0:
        client.subscribe(TOPIC_CMD, qos=1)
        print(f"AGENT READY | listening on {TOPIC_CMD}", flush=True)
    else:
        print("AGENT CONNECT FAILED:", reason_code, flush=True)

def on_message(client, userdata, message):
    try:
        cmd = json.loads(message.payload.decode("utf-8"))
        cid = cmd["command_id"]
        sensor_id = cmd["sensor_id"]
        action = cmd["action"]
        expires_at = datetime.fromisoformat(cmd["expires_at"].replace("Z", "+00:00"))
        now = datetime.now(timezone.utc)
        now_iso = now.isoformat().replace("+00:00", "Z")

        # Перевірка, чи вже виконували цю команду раніше
        with closing(sqlite3.connect(DB_PATH)) as db:
            existing = db.execute(
                "SELECT status FROM executed_commands WHERE command_id = ?", (cid,)
            ).fetchone()

        if existing:
            status = "duplicate"
        elif now > expires_at:
            status = "expired"
        elif action == "release_desk":
            status = "applied"
            with closing(sqlite3.connect(DB_PATH)) as db, db:
                db.execute(
                    "INSERT INTO executed_commands VALUES (?, ?, ?, ?, ?)",
                    (cid, sensor_id, action, status, now_iso)
                )
        else:
            print("AGENT REJECTED unknown action:", action, flush=True)
            return

        ack = {
            "command_id": cid,
            "device_id": "mega-01",
            "sensor_id": sensor_id,
            "status": status,
            "ack_at": now_iso,
        }
        client.publish(TOPIC_ACK, json.dumps(ack, ensure_ascii=False), qos=1)
        print(f"AGENT [{status.upper()}] cmd={cid} sensor={sensor_id} action={action}", flush=True)

    except (KeyError, ValueError, TypeError, UnicodeDecodeError) as exc:
        print("AGENT INVALID COMMAND:", exc, flush=True)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--ignore-commands", action="store_true",
                        help="Імітація зависання агента для тесту тайм-ауту (не шле ACK)")
    args = parser.parse_args()

    init_agent_db()
    client_id = "pzir-agent-" + uuid.uuid4().hex[:8]
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
    client.on_connect = on_connect
    if not args.ignore_commands:
        client.on_message = on_message
    client.connect("127.0.0.1", 1883, 60)
    client.loop_forever()

if __name__ == "__main__":
    main()