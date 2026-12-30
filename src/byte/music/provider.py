"""Remote control contract. No audio transport, local playback or system volume."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import quote

from byte.core.types import ByteError, Op

NAMES = {"yandex": "Яндекс Музыка", "spotify": "Spotify"}
PLAYBACK = frozenset({Op.STATE, Op.PAUSE, Op.RESUME, Op.NEXT, Op.PREVIOUS})
MUSIC = PLAYBACK | {Op.VOLUME, Op.PLAY}
ERRORS = {
    "auth": "Требуется вход. Подключите аккаунт в разделе «Музыка».",
    "permission": "У сервиса нет разрешения на это действие. Проверьте права приложения и аккаунта.",
    "premium": "Для управления воспроизведением нужен Spotify Premium.",
    "offline": "Музыкальный сервис недоступен. Проверьте сеть и подключение.",
    "device": "Нет активного плеера. Запустите музыку на устройстве и выберите его в «Музыке».",
    "device_changed": "Активный плеер изменился. Выберите устройство заново в разделе «Музыка».",
    "unsupported": "Выбранный плеер не поддерживает эту команду.",
    "link": "Запуск плейлиста недоступен. Можно открыть его страницу в сервисе.",
    "unconfirmed": "Команда отправлена, изменение не подтверждено.",
    "play_unconfirmed": "Команда отправлена, запуск не подтверждён.",
    "limit": "Сервис ограничил частоту запросов. Повторите позже.",
    "queue": "Достигнута граница очереди. Другого трека нет.",
    "cancel": "Управление остановлено.",
    "denied_login": "Вход отклонён или срок подтверждения истёк.",
    "content": "Ответ сервиса не удалось проверить.",
    "busy": "Идёт другая операция с плеером. Дождитесь её завершения.",
}


def issue(code: str):
    return ByteError(code, ERRORS[code])


def clean(label: object, limit=120) -> str:
    return re.sub(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", " ", str(label or "")).strip()[
        :limit
    ]


@dataclass(frozen=True, slots=True)
class Device:
    id: str
    name: str
    active: bool
    volume: bool = False
    restricted: bool = False
    kind: str = ""


@dataclass(frozen=True, slots=True)
class State:
    device: str
    paused: bool
    track_id: str = ""
    title: str = ""
    artist: str = ""
    position_ms: int | None = None
    volume: float | None = None
    context: str = ""

    @property
    def text(self):
        parts = ["Пауза" if self.paused else "Играет"]
        if self.title:
            parts.append(self.title)
        if self.artist:
            parts.append(self.artist)
        if self.position_ms is not None:
            seconds = max(0, self.position_ms // 1000)
            parts.append(f"{seconds // 60}:{seconds % 60:02d}")
        return "  ·  ".join(parts)


def link_for(provider: str, key: str) -> str:
    """Construct canonical links from provider identifiers, never from an API-returned URL."""
    if provider == "spotify":
        m = re.fullmatch(r"spotify:(artist|playlist|track|album):([A-Za-z0-9]{1,64})", key)
        if m:
            return f"https://open.spotify.com/{m[1]}/{m[2]}"
    if provider == "yandex":
        m = re.fullmatch(r"yandex:(artist|track|album):(\d{1,32})", key)
        if m:
            return f"https://music.yandex.ru/{m[1]}/{m[2]}"
        m = re.fullmatch(r"yandex:playlist:([a-zA-Z0-9][a-zA-Z0-9_.@-]{0,99}):(\d{1,32})", key)
        if m:
            return f"https://music.yandex.ru/users/{quote(m[1], safe='')}/playlists/{m[2]}"
        m = re.fullmatch(r"yandex:playlist:uuid:([a-fA-F0-9-]{32,40})", key)
        if m:
            return "https://music.yandex.ru/playlists/" + m[1]
    raise issue("content")


@dataclass(frozen=True, slots=True)
class Item:
    provider: str
    account: str
    id: str
    name: str
    owner: str = ""
    count: int | None = None

    @property
    def url(self):
        return link_for(self.provider, self.id)

    @property
    def playlist(self):
        return self.id.startswith(self.provider + ":playlist:")

    @property
    def subtitle(self):
        return "  ·  ".join(
            filter(
                None,
                [
                    self.owner,
                    f"{self.count} треков" if self.count is not None else "",
                    NAMES[self.provider],
                ],
            )
        )


class MusicProvider(Protocol):
    id: str
    account: str

    def connect(self) -> None: ...
    def disconnect(self) -> None: ...
    def devices(self) -> list[Device]: ...
    def capabilities(self, device: Device) -> frozenset[Op]: ...
    def search(self, query: str, kind: str) -> list[Item]: ...
    def playlists(self) -> list[Item]: ...
    def open_link(self, key: str, open_url: Callable[[str], None]) -> None: ...
    def state(self, device: str, *, details: bool = False) -> State: ...
    def pause(self, device: str) -> None: ...
    def resume(self, device: str) -> None: ...
    def next(self, device: str) -> None: ...
    def previous(self, device: str) -> None: ...
    def set_volume(self, device: str, volume: float) -> None: ...
    def play_context(self, device: str, item_id: str) -> None: ...


class Links:
    id: str

    def open_link(self, key: str, open_url: Callable[[str], None]) -> None:
        open_url(link_for(self.id, key))
