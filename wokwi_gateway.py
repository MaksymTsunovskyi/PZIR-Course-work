import argparse
import json
import time
import uuid
from datetime import datetime, timezone
import paho.mqtt.client as mqtt
import serial

DEVICE_ID = "mega-01"
TOPIC_TELEMETRY = f"pzir/course/{DEVICE_ID}/telemetry"
TOPIC_COMMAND = f"pzir/course/{DEVICE_ID}/command"
TOPIC_ACK = f"pzir/course/{DEVICE_ID}/ack"


def utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="rfc2217://localhost:4000", help="Адреса віртуального порту Wokwi")
    args = parser.parse_args()

    print(f"Підключення до симулятора Wokwi ({args.url})...", flush=True)
    board = serial.serial_for_url(args.url, baudrate=9600, timeout=1)
    time.sleep(1.5)
    board.reset_input_buffer()

    client_id = "pzir-wokwi-gw-" + uuid.uuid4().hex[:8]
    mqtt_client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)

    def on_connect(client, userdata, flags, reason_code, properties):
        if reason_code == 0:
            client.subscribe(TOPIC_COMMAND, qos=1)
            print(f"GATEWAY READY | listening {TOPIC_COMMAND}", flush=True)

    def on_command(client, userdata, message):
        try:
            cmd = json.loads(message.payload.decode("utf-8"))
            cid = cmd["command_id"]
            sensor_id = cmd["sensor_id"]
            action = cmd["action"]
            expires_at = datetime.fromisoformat(cmd["expires_at"].replace("Z", "+00:00"))

            if datetime.now(timezone.utc) > expires_at:
                print(f"GATEWAY SKIPPED expired command {cid}", flush=True)
                return

            # Надсилаємо текстовий кадр команди у прошивку Arduino Mega
            frame = f"C,{cid},{sensor_id},{action}\n".encode("ascii")
            board.write(frame)
            print(f"GW -> MCU: {frame.decode().strip()}", flush=True)
        except (KeyError, ValueError, TypeError, serial.SerialException) as exc:
            print("GATEWAY CMD ERROR:", exc, flush=True)

    mqtt_client.on_connect = on_connect
    mqtt_client.on_message = on_command
    mqtt_client.connect("127.0.0.1", 1883, 60)
    mqtt_client.loop_start()

    gateway_seq = 0
    try:
        while True:
            raw = board.readline().decode("ascii", errors="replace").strip()
            if not raw:
                continue

            # Кадр телеметрії від плати: T,<board_seq>,<sensor_id>,<0|1>
            if raw.startswith("T,"):
                parts = raw.split(",")
                if len(parts) != 4:
                    continue
                _, _board_seq, sensor_id, val_str = parts
                val = int(val_str)
                gateway_seq += 1
                event_id = f"{DEVICE_ID}-hw-{uuid.uuid4().hex[:6]}-{gateway_seq}"

                event = {
                    "schema_version": 1,
                    "event_id": event_id,
                    "device_id": DEVICE_ID,
                    "sensor_id": sensor_id,
                    "observed_at": utc_iso(),
                    "metric": "motion",
                    "value": val,
                    "unit": "state",
                    "source": "simulated",
                }
                info = mqtt_client.publish(TOPIC_TELEMETRY, json.dumps(event, ensure_ascii=False), qos=1)
                info.wait_for_publish(timeout=5)
                print(f"MCU -> MQTT [{sensor_id}] val={val} ({event_id})", flush=True)

            # Кадр підтвердження від плати: A,<command_id>,<sensor_id>,<applied|rejected>
            elif raw.startswith("A,"):
                parts = raw.split(",")
                if len(parts) != 4:
                    continue
                _, cid, sensor_id, status = parts
                ack = {
                    "command_id": cid,
                    "device_id": DEVICE_ID,
                    "sensor_id": sensor_id,
                    "status": status,
                    "ack_at": utc_iso(),
                }
                mqtt_client.publish(TOPIC_ACK, json.dumps(ack, ensure_ascii=False), qos=1)
                print(f"MCU -> ACK [{cid}] sensor={sensor_id} status={status}", flush=True)

    except KeyboardInterrupt:
        pass
    finally:
        mqtt_client.disconnect()
        mqtt_client.loop_stop()
        board.close()


if __name__ == "__main__":
    main()