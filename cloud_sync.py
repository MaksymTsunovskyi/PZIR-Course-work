import json
import os
import queue
import threading
import time
import urllib.error
import urllib.request

_last_sent_state: dict[str, int] = {}
_send_queue: queue.Queue[str] = queue.Queue(maxsize=50)
_worker_started = False
_lock = threading.Lock()


def _cloud_worker():
    while True:
        payload_text = _send_queue.get()
        username = os.environ.get("AIO_USERNAME")
        aio_key = os.environ.get("AIO_KEY")
        feed = os.environ.get("AIO_FEED", "workplace-events")

        if username and aio_key:
            url = f"https://io.adafruit.com/api/v2/{username}/feeds/{feed}/data"
            body = json.dumps({"value": payload_text}).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "X-AIO-Key": aio_key,
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=5) as resp:
                    if resp.status in (200, 201):
                        print(f"CLOUD SYNC OK -> {payload_text}", flush=True)
            except urllib.error.URLError as exc:
                print(f"CLOUD SYNC ERROR: {exc}", flush=True)

        # Пауза 2.2 с гарантує <= 27 запитів/хв (ліміт Adafruit IO Free — 30/хв)
        time.sleep(2.2)
        _send_queue.task_done()


def _ensure_worker():
    global _worker_started
    with _lock:
        if not _worker_started:
            t = threading.Thread(target=_cloud_worker, daemon=True)
            t.start()
            _worker_started = True


def push_to_adafruit(payload_text: str, sensor_id: str | None = None, value: int | None = None):
    if not os.environ.get("AIO_USERNAME") or not os.environ.get("AIO_KEY"):
        return

    # Фільтруємо лише повтори однакового стану того самого датчика
    if sensor_id is not None and value is not None:
        if _last_sent_state.get(sensor_id) == value:
            return
        _last_sent_state[sensor_id] = value

    _ensure_worker()
    try:
        _send_queue.put_nowait(payload_text)
    except queue.Full:
        print("CLOUD SYNC WARNING: черга переповнена, запис пропущено", flush=True)