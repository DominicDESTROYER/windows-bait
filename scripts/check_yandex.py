"""Optional public Device Flow reachability test. No browser, login or token polling."""

import json
import time
from importlib.metadata import version
from urllib.parse import urlsplit

from byte.core.types import ByteError
from byte.music.yandex import request_login


def probe():
    from yandex_music.ynison import YnisonClient

    data = {
        "library": version("yandex-music"),
        "sdk_methods": {
            method: callable(getattr(YnisonClient, method, None))
            for method in (
                "session",
                "pause",
                "resume",
                "next_track",
                "previous_track",
                "set_volume",
                "start",
                "play_queue",
            )
        },
        "account_checked": False,
        "device_control_checked": False,
    }
    start = time.monotonic()
    try:
        login = request_login()
        data["device_code"] = "received"
        data["confirmation_host"] = urlsplit(login.url).hostname
    except ByteError as exc:
        data["device_code"] = exc.code
    data["elapsed_ms"] = round((time.monotonic() - start) * 1000)
    return data


if __name__ == "__main__":
    print(json.dumps(probe(), indent=2))
