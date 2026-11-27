import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Додаємо кореневу папку проєкту в шлях пошуку модулів
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from contract import validate_event
from policy import DeskState, evaluate_desk
from processor import (
    check_command_timeouts,
    init_db,
    load_desk_state,
    process_ack_message,
    process_telemetry_event,
)


def make_sample_event(
    event_id: str = "test-001",
    sensor_id: str = "desk-01",
    value: int = 1,
    observed_at: str = "2026-11-27T10:00:00Z",
    device_id: str = "mega-01",
) -> dict:
    return {
        "schema_version": 1,
        "event_id": event_id,
        "device_id": device_id,
        "sensor_id": sensor_id,
        "observed_at": observed_at,
        "metric": "motion",
        "value": value,
        "unit": "state",
        "source": "simulated",
    }


class CourseSystemTests(unittest.TestCase):
    def test_t01_motion_occupies_desk(self):
        """T1: Нормальний режим — фіксація руху (1) переводить місце у стан зайнято."""
        state, action = evaluate_desk(DeskState(), 1, "2026-11-27T10:00:00Z")
        self.assertTrue(state.occupied)
        self.assertEqual(state.last_active_at, "2026-11-27T10:00:00+00:00")
        self.assertIsNone(action)

    def test_t02_boundary_before_10_minutes_no_command(self):
        """T2: Гранична перевірка — через 9 хв 59 с (599 с) місце ще зайняте, команди немає."""
        s1, _ = evaluate_desk(DeskState(), 1, "2026-11-27T10:00:00Z")
        s2, action = evaluate_desk(s1, 0, "2026-11-27T10:09:59Z")
        self.assertTrue(s2.occupied)
        self.assertIsNone(action)

    def test_t03_exact_10_minutes_triggers_release(self):
        """T3: Гранична перевірка — рівно через 10 хв (600 с) генерується команда release_desk."""
        s1, _ = evaluate_desk(DeskState(), 1, "2026-11-27T10:00:00Z")
        s2, action = evaluate_desk(s1, 0, "2026-11-27T10:10:00Z")
        self.assertFalse(s2.occupied)
        self.assertIsNone(s2.last_active_at)
        self.assertEqual(action, "release_desk")

    def test_t04_activity_resets_inactivity_timer(self):
        """T4: Повторний рух на 8-й хвилині обнуляє таймер простою."""
        s1, _ = evaluate_desk(DeskState(), 1, "2026-11-27T10:00:00Z")
        s2, _ = evaluate_desk(s1, 1, "2026-11-27T10:08:00Z")
        s3, action = evaluate_desk(s2, 0, "2026-11-27T10:15:00Z")  # минуло лише 7 хв від 10:08
        self.assertTrue(s3.occupied)
        self.assertIsNone(action)

    def test_t05_duplicate_event_is_idempotent(self):
        """T5: Повторний event_id ігнорується (не створює дубль у БД та не шле повторну команду)."""
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "test.db")
            init_db(db)
            published = []
            ev = make_sample_event(event_id="dup-1", value=1)

            res1 = process_telemetry_event(ev, lambda t, p: published.append((t, p)), db)
            res2 = process_telemetry_event(ev, lambda t, p: published.append((t, p)), db)

            self.assertEqual(res1, "saved")
            self.assertEqual(res2, "duplicate")
            with closing(sqlite3.connect(db)) as conn:
                count = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            self.assertEqual(count, 1)

    def test_t06_rejects_invalid_value_and_unknown_sensor(self):
        """T6: Відмова при некоректному значенні (value=5) або невідомому датчику."""
        with self.assertRaises(ValueError):
            validate_event(make_sample_event(value=5))
        with self.assertRaises(ValueError):
            validate_event(make_sample_event(sensor_id="desk-99"))

    def test_t07_rejects_device_id_mismatch(self):
        """T7: Відмова при невідповідності device_id у тілі повідомлення."""
        with self.assertRaises(ValueError):
            validate_event(make_sample_event(device_id="other-board"), expected_device_id="mega-01")

    def test_t08_command_lifecycle_and_ack(self):
        """T8: Повний цикл команди — створення при простої 10 хв та підтвердження applied через ACK."""
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "test.db")
            init_db(db)
            sent_messages = []

            ev1 = make_sample_event("e-1", "desk-02", 1, "2026-11-27T10:00:00Z")
            ev2 = make_sample_event("e-2", "desk-02", 0, "2026-11-27T10:11:00Z")

            process_telemetry_event(ev1, lambda t, p: sent_messages.append(p), db)
            process_telemetry_event(ev2, lambda t, p: sent_messages.append(p), db)

            self.assertEqual(len(sent_messages), 1)
            with closing(sqlite3.connect(db)) as conn:
                cmd_id, status = conn.execute("SELECT command_id, status FROM commands").fetchone()
            self.assertEqual(status, "sent")

            process_ack_message({"command_id": cmd_id, "status": "applied"}, db)
            with closing(sqlite3.connect(db)) as conn:
                new_status = conn.execute("SELECT status FROM commands WHERE command_id = ?", (cmd_id,)).fetchone()[0]
            self.assertEqual(new_status, "applied")

    def test_t09_command_timeout_sets_unknown_status(self):
        """T9: Відсутність ACK до дедлайну переводить команду у стан unknown."""
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "test.db")
            init_db(db)
            past = (datetime.now(timezone.utc) - timedelta(seconds=20)).isoformat().replace("+00:00", "Z")

            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute(
                    """
                    INSERT INTO commands (command_id, device_id, sensor_id, action, status, issued_at, expires_at, ack_at)
                    VALUES ('cmd-timeout', 'mega-01', 'desk-01', 'release_desk', 'sent', ?, ?, NULL)
                    """,
                    (past, past),
                )

            check_command_timeouts(db)
            with closing(sqlite3.connect(db)) as conn:
                status = conn.execute("SELECT status FROM commands WHERE command_id = 'cmd-timeout'").fetchone()[0]
            self.assertEqual(status, "unknown")

    def test_t10_state_persists_across_restart(self):
        """T10: Відновлення стану робочого місця з БД після перезапуску обробника."""
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "test.db")
            init_db(db)

            ev1 = make_sample_event("e-10", "desk-03", 1, "2026-11-27T12:00:00Z")
            process_telemetry_event(ev1, lambda t, p: None, db)

            # Імітуємо новий запуск обробника — читаємо стан безпосередньо з файлу БД
            restored = load_desk_state("desk-03", db)
            self.assertTrue(restored.occupied)
            self.assertEqual(restored.last_active_at, "2026-11-27T12:00:00+00:00")


if __name__ == "__main__":
    unittest.main()