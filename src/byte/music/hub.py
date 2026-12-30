"""Serialize player requests. A stale selection never transfers playback to another client."""

import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from uuid import uuid4

from byte.core.types import ActionPlan, ByteError, Op, Result, Service
from byte.music.provider import (
    MUSIC,
    NAMES,
    Device,
    Item,
    MusicProvider,
    State,
    clean,
    issue,
    link_for,
)
from byte.storage.database import Store
from byte.windows.secrets import Vault


class MusicHub:
    def __init__(
        self,
        store: Store,
        browse: Callable[[str], None],
        vault=None,
        *,
        clock=time.monotonic,
        sleep=time.sleep,
    ):
        self.store = store
        self.browse = browse
        self.vault = vault or Vault()
        self.clock = clock
        self.sleep = sleep
        self.providers: dict[str, MusicProvider] = {}
        self._locks = {name: threading.Lock() for name in NAMES}
        self._closing = threading.Event()
        self._epochs = {name: 0 for name in NAMES}

    @contextmanager
    def _guard(self, name: str, *, wait=False):
        if name not in NAMES:
            raise issue("content")
        lock = self._locks[name]
        if not lock.acquire(blocking=wait):
            raise issue("busy")
        try:
            yield
        except ByteError:
            raise
        except Exception:
            raise issue("offline") from None
        finally:
            lock.release()

    def _client(self, name: str) -> MusicProvider:
        if name not in NAMES or not self.account(name) or self._closing.is_set():
            raise issue("auth")
        if name not in self.providers:
            if name == "yandex":
                from byte.music.yandex import Yandex

                self.providers[name] = Yandex(self.vault)
            elif name == "spotify":
                from byte.music.spotify import Spotify

                self.providers[name] = Spotify(self.vault)
        client = self.providers[name]
        client.connect()
        if not client.account or client.account != self.account(name):
            raise issue("auth")
        return client

    def attach(self, client: MusicProvider):
        """Called only after a successful login and an authenticated account check."""
        name = client.id
        if not client.account:
            raise issue("auth")
        with self._guard(name, wait=True):
            if self._closing.is_set():
                client.disconnect()
                raise issue("cancel")
            old = self.providers.get(name)
            if old and old is not client:
                old.disconnect()
            self.providers[name] = client
            self._epochs[name] += 1
            with self.store.write() as db:
                db.execute("DELETE FROM settings WHERE key LIKE ?", (f"music.{name}.%",))
                db.execute(
                    "DELETE FROM playlists WHERE provider=? AND account<>?", (name, client.account)
                )
                db.execute(
                    "INSERT INTO settings VALUES(?,?)", (f"music.{name}.account", client.account)
                )
                self._invalidate(db, name)

    @staticmethod
    def _invalidate(db, name):
        db.execute(
            "UPDATE scenarios SET trusted='' WHERE trusted<>'' AND instr(definition,?)>0", (name,)
        )

    def account(self, name: str) -> str:
        return self.store.get(f"music.{name}.account")

    def selection(self, name: str) -> tuple[str, str]:
        return self.store.get(f"music.{name}.device"), self.store.get(f"music.{name}.label")

    def _choose(self, name: str, device: Device | None):
        with self.store.write() as db:
            db.execute(
                "INSERT OR REPLACE INTO settings VALUES(?,?)",
                (f"music.{name}.device", device.id if device else ""),
            )
            db.execute(
                "INSERT OR REPLACE INTO settings VALUES(?,?)",
                (f"music.{name}.label", clean(device.name) if device else ""),
            )
            self._invalidate(db, name)

    def devices(self, name: str) -> list[tuple[Device, frozenset[Op]]]:
        with self._guard(name):
            client = self._client(name)
            devices = client.devices()
            selected, _ = self.selection(name)
            if selected and not any(d.active and d.id == selected for d in devices):
                self._choose(name, None)
            return [(d, client.capabilities(d)) for d in devices]

    def select(self, name: str, key: str):
        with self._guard(name):
            client = self._client(name)
            devices = client.devices()
            active = [d for d in devices if d.active]
            if not key or len(active) != 1 or active[0].id != key:
                raise issue("device_changed" if active else "device")
            if active[0].restricted:
                raise issue("permission")
            self._choose(name, active[0])
            return client.capabilities(active[0])

    def sign_out(self, name: str):
        if name not in NAMES:
            raise issue("content")
        self._epochs[name] += 1
        with self._guard(name, wait=True):
            client = self.providers.pop(name, None)
            try:
                if client:
                    client.disconnect()
            finally:
                with self.store.write() as db:
                    db.execute("DELETE FROM settings WHERE key LIKE ?", (f"music.{name}.%",))
                    db.execute("DELETE FROM playlists WHERE provider=?", (name,))
                    self._invalidate(db, name)
                self.vault.delete(name)

    def close(self):
        self._closing.set()
        for name in NAMES:
            with self._guard(name, wait=True):
                client = self.providers.pop(name, None)
                if client:
                    client.disconnect()

    def catalog(self, name: str, query: str = "", kind: str = "playlist") -> list[Item]:
        if kind not in {"artist", "playlist", "track", "album"} or len(query) > 200:
            raise issue("content")
        with self._guard(name):
            client = self._client(name)
            items = client.search(query.strip(), kind) if query.strip() else client.playlists()
            result = []
            for item in items:
                if item.provider == name and item.account == self.account(name):
                    try:
                        link_for(name, item.id)
                    except ByteError:
                        continue
                    result.append(item)
            return result

    def open(self, item: Item):
        with self._guard(item.provider):
            if not self.account(item.provider) or self.account(item.provider) != item.account:
                raise issue("auth")
            self.browse(item.url)
        return Result("Открыта страница сервиса. Воспроизведение не подтверждено.")

    def remember(self, item: Item, label: str) -> str:
        if (
            not item.playlist
            or not item.account
            or self.account(item.provider) != item.account
            or not label.strip()
            or len(label) > 100
        ):
            raise issue("content")
        link_for(item.provider, item.id)
        with self.store.write() as db:
            key = db.execute(
                """INSERT INTO playlists VALUES(?,?,?,?,?)
                 ON CONFLICT(provider,account,item) DO UPDATE SET label=excluded.label RETURNING id""",
                (uuid4().hex, item.provider, item.account, item.id, clean(label, 100)),
            ).fetchone()[0]
        return key

    def forget(self, key: str):
        with self.store.write() as db:
            db.execute("DELETE FROM playlists WHERE id=?", (key,))
            db.execute("UPDATE scenarios SET trusted='' WHERE instr(bindings,?)>0", (key,))

    def saved(self, name: str) -> list[tuple[str, Item]]:
        account = self.account(name)
        return [
            (r["id"], Item(name, account, r["item"], r["label"]))
            for r in self.store.db.execute(
                "SELECT * FROM playlists WHERE provider=? AND account=? ORDER BY label",
                (name, account),
            )
        ]

    def snapshot(
        self, name: str, *, percent=0, item: Item | None = None, open_link=False
    ) -> Service:
        if name not in NAMES or not self.account(name):
            raise issue("auth")
        account = self.account(name)
        device, label = self.selection(name)
        if item and (item.provider != name or item.account != account or not item.playlist):
            raise issue("auth")
        if item:
            link_for(name, item.id)
        if not device and not (item and open_link):
            raise issue("device")
        return Service(
            key=item.id if item else "",
            provider=name,
            device=device,
            label=label,
            account=account,
            value=percent,
            open_link=open_link,
        )

    def validate(self, plan: ActionPlan):
        s = plan.service
        if (
            plan.op not in MUSIC
            or not s
            or s.provider not in NAMES
            or not s.account
            or s.account != self.account(s.provider)
        ):
            raise issue("auth")
        if (s.device, s.label) != self.selection(s.provider):
            raise issue("device_changed")
        if not s.device and not (plan.op == Op.PLAY and s.open_link):
            raise issue("device")
        if plan.op == Op.VOLUME and (type(s.value) is not int or not 0 <= s.value <= 100):
            raise ByteError("volume", "Выберите громкость от 0 до 100%.")
        if plan.op == Op.PLAY:
            if not s.key.startswith(s.provider + ":playlist:"):
                raise issue("content")
            link_for(s.provider, s.key)

    def _check(self, client, plan, *, testing=False):
        s = plan.service
        self.validate(plan)
        active = [d for d in client.devices() if d.active]
        if not active:
            raise issue("device")
        if len(active) != 1 or active[0].id != s.device:
            self._choose(s.provider, None)
            raise issue("device_changed")
        if active[0].restricted:
            raise issue("permission")
        if plan.op != Op.STATE and getattr(client, "product", "") not in {"premium", ""}:
            raise issue("premium")
        requested = Op.RESUME if testing else plan.op
        if requested not in client.capabilities(active[0]):
            raise issue("link" if plan.op == Op.PLAY else "unsupported")

    def probe(self, plan: ActionPlan):
        """Read-only preflight, including current device capabilities."""
        self.validate(plan)
        s = plan.service
        if not s.device:
            # validate() only allows a missing target for explicit playlist links.
            return
        with self._guard(s.provider):
            try:
                self._check(self._client(s.provider), plan)
            except ByteError as exc:
                if not (s.open_link and plan.op == Op.PLAY and exc.code in {"device", "link"}):
                    raise

    @staticmethod
    def _verified(plan: ActionPlan, before: State, state: State):
        s = plan.service
        if state.device != s.device:
            raise issue("device_changed")
        if plan.op == Op.PAUSE:
            return state.paused
        if plan.op == Op.RESUME:
            return not state.paused
        if plan.op in {Op.NEXT, Op.PREVIOUS}:
            return bool(before.track_id and state.track_id and before.track_id != state.track_id)
        if plan.op == Op.PLAY:
            return state.context == s.key and not state.paused
        return state.volume is not None and abs(state.volume - s.value / 100) < 0.0051

    def perform(self, plan: ActionPlan, cancelled: Callable[[], bool] = lambda: False) -> Result:
        return self._perform(plan, cancelled)

    def test_playlist(
        self, plan: ActionPlan, cancelled: Callable[[], bool] = lambda: False
    ) -> Result:
        """Only an explicit Spotify diagnostic can establish remote context support."""
        if (
            plan.op != Op.PLAY
            or not plan.service
            or plan.service.provider != "spotify"
            or plan.service.open_link
        ):
            raise issue("unsupported")
        return self._perform(plan, cancelled, testing=True)

    def _perform(self, plan, cancelled, *, testing=False) -> Result:
        self.validate(plan)
        op, s = plan.op, plan.service
        name = s.provider
        epoch = self._epochs[name]

        def check_cancel():
            if cancelled() or self._closing.is_set() or epoch != self._epochs[name]:
                raise issue("cancel")

        with self._guard(name):
            check_cancel()
            if not s.device:
                # The active client may belong to a different device. Do not query
                # it or turn an explicit link into permission to control a player.
                self.validate(plan)
                self.browse(link_for(name, s.key))
                return Result(
                    "Открыта страница плейлиста.", warning="Запуск музыки не подтверждён."
                )
            client = self._client(name)
            try:
                self._check(client, plan, testing=testing)
            except ByteError as exc:
                if op == Op.PLAY and s.open_link and exc.code in {"device", "link"}:
                    check_cancel()
                    client.open_link(s.key, self.browse)
                    return Result(
                        "Открыта страница плейлиста.", warning="Запуск музыки не подтверждён."
                    )
                raise
            before = client.state(s.device, details=op == Op.STATE)
            if before.device != s.device:
                raise issue("device_changed")
            if op == Op.STATE:
                return Result(before.text)
            if op in {Op.PAUSE, Op.RESUME, Op.VOLUME} and self._verified(plan, before, before):
                return Result("Уже выполнено · " + s.label)
            self.validate(plan)
            check_cancel()
            # Exactly one write. After it, only read state until confirmed or timed out.
            if op == Op.VOLUME:
                client.set_volume(s.device, s.value / 100)
            elif testing:
                if before.context == s.key and not before.paused:
                    raise ByteError(
                        "test", "Этот плейлист уже играет. Для проверки выберите другой."
                    )
                client.test_context(s.device, s.key)
            elif op == Op.PLAY:
                client.play_context(s.device, s.key)
            else:
                {
                    Op.PAUSE: client.pause,
                    Op.RESUME: client.resume,
                    Op.NEXT: client.next,
                    Op.PREVIOUS: client.previous,
                }[op](s.device)
            deadline = self.clock() + 5
            while self.clock() < deadline:
                check_cancel()
                try:
                    state = client.state(s.device)
                except ByteError as exc:
                    if exc.code in {"auth", "limit", "device_changed", "permission"}:
                        raise
                    break
                if self.clock() <= deadline and self._verified(plan, before, state):
                    if testing:
                        client.verified_device = s.device
                    suffix = {
                        Op.PAUSE: "Пауза",
                        Op.RESUME: "Воспроизведение продолжено",
                        Op.VOLUME: f"Громкость музыки {s.value}%",
                        Op.NEXT: "Следующий трек",
                        Op.PREVIOUS: "Предыдущий трек",
                        Op.PLAY: "Плейлист запущен",
                    }[op]
                    return Result(f"{suffix} · {s.label}")
                self.sleep(max(0, min(0.35, deadline - self.clock())))
            raise issue("play_unconfirmed" if op == Op.PLAY else "unconfirmed")
