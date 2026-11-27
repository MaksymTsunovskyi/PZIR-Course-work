from dataclasses import dataclass
from datetime import datetime

INACTIVITY_LIMIT_SEC = 600  # 10 хвилин за варіантом 29

@dataclass
class DeskState:
    occupied: bool = False
    last_active_at: str | None = None  # UTC ISO рядок

def evaluate_desk(
    state: DeskState,
    value: int,
    observed_at_iso: str,
    timeout_sec: int = INACTIVITY_LIMIT_SEC
) -> tuple[DeskState, str | None]:
    """
    Повертає (новий_стан, дія_або_None).
    Дія 'release_desk' формується, якщо місце було зайняте і активності немає >= timeout_sec.
    """
    now = datetime.fromisoformat(observed_at_iso.replace("Z", "+00:00"))

    # Зафіксовано рух -> місце зайняте, оновлюємо час останньої активності
    if value == 1:
        return DeskState(occupied=True, last_active_at=now.isoformat()), None

    # Руху немає (value == 0)
    if not state.occupied or state.last_active_at is None:
        return state, None

    last_active = datetime.fromisoformat(state.last_active_at.replace("Z", "+00:00"))
    idle_seconds = (now - last_active).total_seconds()

    if idle_seconds >= timeout_sec:
        # 10 хвилин вичерпано -> генеруємо команду на зняття зайнятості
        return DeskState(occupied=False, last_active_at=None), "release_desk"

    return state, None