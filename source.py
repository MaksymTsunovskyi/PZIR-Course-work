import argparse
import json
import time
import uuid
from datetime import datetime, timedelta, timezone
import paho.mqtt.client as mqtt

TOPIC_TELEMETRY = "pzir/course/mega-01/telemetry"

def build_scenario(base_time: datetime) -> list[dict]:
    """
    Формує 33 події для трьох датчиків HC-SR501 (desk-01, desk-02, desk-03)
    у трьох режимах + 1 дублікат + 1 невалідне повідомлення.
    """
    events = []
    seq = 0
    t = base_time

    def add(sensor: str, val: int, step_sec: int, custom_id: str | None = None):
        nonlocal seq, t
        t = t + timedelta(seconds=step_sec)
        seq += 1
        events.append({
            "schema_version": 1,
            "event_id": custom_id or f"mega-01-{seq:03d}",
            "device_id": "mega-01",
            "sensor_id": sensor,
            "observed_at": t.isoformat().replace("+00:00", "Z"),
            "metric": "motion",
            "value": val,
            "unit": "state",
            "source": "simulated",
        })

    # Режим 1: Нормальна робота — люди прийшли на всі 3 місця та періодично рухаються (12 подій)
    for _ in range(4):
        add("desk-01", 1, 60)
        add("desk-02", 1, 60)
        add("desk-03", 1, 60)

    # Режим 2: Тривала відсутність активності > 10 хв на desk-01 та desk-02 (12 подій)
    # Час просувається вперед з кроком 3 хвилини (180 с), desk-03 ще активний на початку
    add("desk-01", 0, 180)   # +3 хв без руху
    add("desk-02", 0, 10)    # +3 хв без руху
    add("desk-03", 1, 10)    # desk-03 ще зайнятий
    add("desk-01", 0, 240)   # +7 хв без руху
    add("desk-02", 0, 10)    # +7 хв без руху
    add("desk-03", 0, 10)    # +4 хв без руху на desk-03
    add("desk-01", 0, 240)   # +11 хв без руху -> має спрацювати release_desk для desk-01!
    add("desk-02", 0, 10)    # +11 хв без руху -> має спрацювати release_desk для desk-02!
    add("desk-03", 0, 10)    # +8 хв без руху (ще не 10 хв!)
    add("desk-01", 0, 180)   # вже вільний, повторної команди не має бути
    add("desk-02", 0, 10)    # вже вільний
    add("desk-03", 0, 180)   # +11 хв без руху -> має спрацювати release_desk для desk-03!

    # Режим 3: Повернення працівників після перерви (6 подій)
    add("desk-01", 1, 120)   # знову зайнято
    add("desk-02", 1, 60)    # знову зайнято
    add("desk-01", 1, 120)
    add("desk-03", 1, 60)    # знову зайнято
    add("desk-02", 0, 120)
    add("desk-03", 1, 60)

    # Тестові вставки для перевірки надійності (3 події):
    # 1) Повторний event_id (дублікат першої події)
    dup = dict(events[0])
    events.append(dup)

    # 2) Некоректне значення value=5 (має бути лише 0 або 1)
    add("desk-01", 5, 30, custom_id="mega-01-bad-val")

    # 3) Невідповідність device_id у тілі повідомлення
    bad_dev = dict(events[-3])
    bad_dev["event_id"] = "mega-01-bad-dev"
    bad_dev["device_id"] = "alien-99"
    events.append(bad_dev)

    return events

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--interval", type=float, default=0.25, help="Пауза між публікаціями в секундах")
    args = parser.parse_args()

    client_id = "pzir-source-" + uuid.uuid4().hex[:8]
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
    client.connect("127.0.0.1", 1883, 60)
    client.loop_start()

    start_utc = datetime.now(timezone.utc).replace(microsecond=0)
    scenario = build_scenario(start_utc)

    print(f"[{client_id}] START scenario: {len(scenario)} events", flush=True)
    try:
        for idx, event in enumerate(scenario, start=1):
            payload = json.dumps(event, ensure_ascii=False)
            info = client.publish(TOPIC_TELEMETRY, payload, qos=1)
            info.wait_for_publish(timeout=5)
            print(
                f"[{idx:02d}/{len(scenario)}] SENT {event['event_id']} "
                f"| {event['sensor_id']} val={event['value']} at {event['observed_at']}",
                flush=True
            )
            time.sleep(args.interval)
    finally:
        client.disconnect()
        client.loop_stop()
        print("SIMULATION FINISHED", flush=True)

if __name__ == "__main__":
    main()