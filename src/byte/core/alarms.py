"""Persistent timers, text-only reminders and opt-in local calendar schedules."""

import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import uuid4

from byte.core.types import ActionPlan, App, ByteError, Op, changed
from byte.storage.database import Store
from byte.storage.library import Entry, Library


def app_stamp(app: App | None) -> str:
    return f"{app.identity.encode()}:{app.mtime_ns}:{app.size}" if app else ""


def daily_after(due: float, now: float) -> float:
    former = datetime.fromtimestamp(due)
    day = datetime.fromtimestamp(now).date()
    value = datetime.combine(day, former.time())
    if value.timestamp() <= now:
        value += timedelta(days=1)
    return value.timestamp()


def display_time(value: float):
    return datetime.fromtimestamp(value).strftime("%d.%m.%Y в %H:%M")


def valid_date(value: str, now: float) -> float:
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is not None or not ("T" in value or " " in value):
            raise ValueError()
        result = dt.timestamp()
        if result <= now or datetime.fromtimestamp(result) != dt:
            raise ValueError()
        return result
    except (ValueError, TypeError, OverflowError, OSError) as exc:
        raise ByteError(
            "date", "Укажите будущее местное время в формате ГГГГ-ММ-ДД ЧЧ:ММ."
        ) from exc


@dataclass(frozen=True, slots=True)
class Alarm:
    id: str
    kind: str
    label: str
    due: float
    app_id: str | None
    app_stamp: str

    def remaining(self, now: float) -> str:
        n = max(0, int(self.due - now + 0.999))
        hours, n = divmod(n, 3600)
        minutes, seconds = divmod(n, 60)
        return (f"{hours} ч " if hours else "") + f"{minutes} мин {seconds:02d} с"


@dataclass(frozen=True, slots=True)
class Schedule:
    scenario_id: str
    due: float
    daily: bool
    enabled: bool
    revision: int

    @property
    def text(self):
        if not self.enabled:
            return "Отключено"
        return ("Ежедневно · " if self.daily else "Один раз · ") + display_time(self.due)


class Alarms:
    def __init__(self, store: Store, clock=time.time):
        self.store = store
        self.clock = clock
        self.library = Library(store)

    def start(self, minutes: int, label="Таймер") -> Alarm:
        if type(minutes) is not int or not 1 <= minutes <= 180:
            raise ByteError("timer", "Задайте таймер от 1 до 180 минут.")
        return self._add("timer", label, self.clock() + minutes * 60)

    def remind(self, label: str, due: float, app: App | None = None) -> Alarm:
        if not self.clock() < due <= self.clock() + 366 * 86400 * 100:
            raise ByteError("date", "Время напоминания прошло. Задайте его заново.")
        return self._add("reminder", label, due, app)

    def _add(self, kind, label, due, app=None) -> Alarm:
        if not label.strip() or len(label) > 100:
            raise ByteError("label", "Используйте от 1 до 100 символов для текста.")
        alarm = Alarm(uuid4().hex, kind, label, due, app.id if app else None, app_stamp(app))
        with self.store.write() as db:
            if app and (not app.approved or self.store.app(app.id) != app):
                raise changed()
            db.execute(
                "INSERT INTO timers VALUES(?,?,?,?,?,?)",
                (alarm.id, kind, label, due, alarm.app_id, alarm.app_stamp),
            )
        return alarm

    def pending(self, kind: str = "") -> list[Alarm]:
        return [
            Alarm(*row)
            for row in self.store.db.execute("SELECT * FROM timers ORDER BY due,id")
            if not kind or row["kind"] == kind
        ]

    def cancel(self, key: str):
        with self.store.write() as db:
            if not db.execute("DELETE FROM timers WHERE id=?", (key,)).rowcount:
                raise ByteError("timer", "Таймер уже завершён или отменён.")

    def notification_action(self, alarm: Alarm) -> ActionPlan:
        # Offered only on a separate click, followed by the normal executable validator.
        if not alarm.app_id or app_stamp(app := self.store.app(alarm.app_id)) != alarm.app_stamp:
            raise changed()
        return ActionPlan(Op.APP, app=app)

    def schedule(self, entry: Entry, due: float, daily: bool):
        if not entry.revision or not entry.enabled or not self.clock() < due < 253402128000:
            raise ByteError("date", "Сохраните активный сценарий и выберите будущее время.")
        with self.store.write() as db:
            if self.library.entry(entry.scenario.id).revision != entry.revision:
                raise changed()
            db.execute(
                "INSERT OR REPLACE INTO schedules VALUES(?,?,?,1,?)",
                (entry.scenario.id, due, daily, entry.revision),
            )

    def unschedule(self, key: str):
        with self.store.write() as db:
            db.execute("DELETE FROM schedules WHERE scenario_id=?", (key,))

    def schedules(self) -> list[Schedule]:
        return [Schedule(*r) for r in self.store.db.execute("SELECT * FROM schedules ORDER BY due")]

    def tick(self, *, resuming=False) -> tuple[list[Alarm], list[Entry]]:
        """Atomically claim events before notifying. Missed scenario launches never catch up."""
        now = self.clock()
        due = self.store.db.execute("SELECT 1 FROM timers WHERE due<=? LIMIT 1", (now,)).fetchone()
        scheduled = self.store.db.execute(
            "SELECT 1 FROM schedules WHERE enabled=1 AND due<=? LIMIT 1", (now,)
        ).fetchone()
        alarms = []
        entries = []
        if due or scheduled:
            with self.store.write() as db:
                if due:
                    alarms = [
                        Alarm(*r)
                        for r in db.execute(
                            "SELECT * FROM timers WHERE due<=? ORDER BY due", (now,)
                        )
                    ]
                    db.execute("DELETE FROM timers WHERE due<=?", (now,))
                if scheduled:
                    for sch in self.schedules():
                        if not sch.enabled or sch.due > now:
                            continue
                        entry = self.library.entry(sch.scenario_id)
                        valid = entry.enabled and entry.revision == sch.revision
                        active = self.store.get("scheduling") == "1"
                        if valid and active and not resuming and now - sch.due < 5:
                            entries.append(entry)
                        if sch.daily and valid:
                            db.execute(
                                "UPDATE schedules SET due=? WHERE scenario_id=?",
                                (daily_after(sch.due, now), sch.scenario_id),
                            )
                        else:
                            db.execute(
                                "UPDATE schedules SET enabled=0 WHERE scenario_id=?",
                                (sch.scenario_id,),
                            )
        return alarms, entries
