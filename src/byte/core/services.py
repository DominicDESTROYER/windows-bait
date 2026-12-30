"""Typed service operations share the same validator and executor as file plans."""

import hashlib

from byte.core.alarms import Alarms, display_time
from byte.core.executor import invalid
from byte.core.types import ActionPlan, ByteError, Op, Result, Service, changed
from byte.music.hub import MusicHub
from byte.music.provider import MUSIC
from byte.storage.database import Store
from byte.storage.library import Library, Site


def site_snapshot(site: Site) -> Service:
    return Service(
        key=site.id, label=site.name, stamp=hashlib.sha256(site.url.encode()).hexdigest()
    )


class Services:
    def __init__(self, store: Store, browse, *, alarms=None, music=None):
        self.store = store
        self.library = Library(store)
        self.alarms = alarms or Alarms(store)
        self.music = music or MusicHub(store, browse)
        self.browse = browse

    def validate(self, plan: ActionPlan):
        s = plan.service
        if not isinstance(s, Service):
            raise invalid()
        if plan.op in MUSIC:
            self.music.validate(plan)
        elif plan.op == Op.SITE:
            if site_snapshot(self.library.site(s.key)) != s:
                raise changed()
        elif plan.op in {Op.TIMER, Op.REMINDER}:
            if not isinstance(s.label, str) or not 1 <= len(s.label.strip()) <= 100:
                raise ByteError("label", "Укажите текст длиной до 100 символов.")
            if plan.op == Op.TIMER and (type(s.value) is not int or not 1 <= s.value <= 180):
                raise ByteError("timer", "Задайте таймер от 1 до 180 минут.")
            if plan.op == Op.REMINDER and (
                type(s.due) not in {float, int} or not self.alarms.clock() < s.due < 253402128000
            ):
                raise ByteError("date", "Укажите будущее время напоминания.")
        else:
            raise invalid()

    def perform(self, plan: ActionPlan, cancelled):
        if cancelled():
            raise ByteError("cancel", "Выполнение остановлено.")
        if plan.op in MUSIC:
            return self.music.perform(plan, cancelled)
        s = plan.service
        with self.store.lock:
            self.validate(plan)
            if plan.op == Op.SITE:
                self.browse(self.library.site(s.key).url)
                return Result(f"Открыт сайт «{s.label}»")
            if plan.op == Op.TIMER:
                self.alarms.start(s.value, s.label)
                return Result(f"Таймер на {s.value} мин запущен · {s.label}")
            if plan.op == Op.REMINDER:
                self.alarms.remind(s.label, s.due, plan.app)
                return Result(f"Напоминание сохранено на {display_time(s.due)}")
        raise invalid()
