from datetime import datetime

ALLOWED_SENSORS = {"desk-01", "desk-02", "desk-03"}
ALLOWED_SOURCES = {"simulated", "modeled_adc", "sensor"}

def validate_event(event: dict, expected_device_id: str = "mega-01") -> dict:
    required = {
        "schema_version", "event_id", "device_id", "sensor_id",
        "observed_at", "metric", "value", "unit", "source"
    }
    if not isinstance(event, dict) or set(event.keys()) != required:
        raise ValueError("invalid fields")

    if type(event["schema_version"]) is not int or event["schema_version"] != 1:
        raise ValueError("unsupported schema_version")

    if not isinstance(event["event_id"], str) or not event["event_id"].strip():
        raise ValueError("invalid event_id")

    if event["device_id"] != expected_device_id:
        raise ValueError("device_id mismatch")

    if event["sensor_id"] not in ALLOWED_SENSORS:
        raise ValueError("unknown sensor_id")

    if event["metric"] != "motion" or event["unit"] != "state":
        raise ValueError("invalid metric or unit")

    if type(event["value"]) is not int or event["value"] not in (0, 1):
        raise ValueError("value must be 0 or 1")

    if event["source"] not in ALLOWED_SOURCES:
        raise ValueError("invalid source")

    try:
        stamp = datetime.fromisoformat(event["observed_at"].replace("Z", "+00:00"))
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError("timezone required")
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid observed_at timestamp") from exc

    return event