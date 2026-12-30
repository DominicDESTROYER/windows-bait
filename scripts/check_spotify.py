"""Exercise the actual PKCE callback over 127.0.0.1 with a simulated browser.

No Spotify account, real client ID, browser launch or external connection is used.
The report omits codes, state, verifier and full URLs.
"""

import http.client
import json
import threading
from urllib.parse import parse_qs, urlencode, urlsplit

from byte.core.types import ByteError
from byte.music.spotify import (
    CALLBACK_PORT,
    PRIVATE,
    REDIRECT,
    SCOPES,
    Login,
    challenge,
    wait_for_code,
)


def check_flow(mode):
    login = Login("0" * 32, private=mode == "private")
    cancel = threading.Event()
    checks = []
    workers = []

    def browse(url):
        query = parse_qs(urlsplit(url).query)
        assert query["code_challenge"] == [challenge(login.verifier)]
        assert query["redirect_uri"] == [REDIRECT]
        assert query["code_challenge_method"] == ["S256"]
        scopes = (*SCOPES, PRIVATE) if login.private else SCOPES
        assert query["scope"] == [" ".join(scopes)]
        assert "client_secret" not in query and "code_verifier" not in query
        if mode == "cancel":
            cancel.set()
            return
        if mode == "timeout":
            return

        def deliver():
            params = {"state": query["state"][0]}
            if mode == "denial":
                params["error"] = "access_denied"
            else:
                params["code"] = "simulation"
            for arguments in ({"state": "mismatch", "code": "invalid"}, params):
                connection = http.client.HTTPConnection("127.0.0.1", CALLBACK_PORT, timeout=4)
                try:
                    connection.request("GET", "/callback?" + urlencode(arguments))
                    response = connection.getresponse()
                    page = response.read()
                    checks.append(
                        (
                            response.status,
                            response.getheader("Cache-Control") == "no-store"
                            and response.getheader("Referrer-Policy") == "no-referrer"
                            and login.verifier.encode() not in page
                            and login.state.encode() not in page,
                        )
                    )
                finally:
                    connection.close()

        thread = threading.Thread(target=deliver)
        workers.append(thread)
        thread.start()

    try:
        result = wait_for_code(login, browse, cancel, timeout=0.15 if mode == "timeout" else 6)
    except ByteError as exc:
        result = exc.code
    for worker in workers:
        worker.join(timeout=6)
    expected = {"cancel": "cancel", "timeout": "denied_login", "denial": "denied_login"}.get(
        mode, "simulation"
    )
    expected_checks = (
        []
        if mode in {"cancel", "timeout"}
        else [(400, True), (400 if mode == "denial" else 200, True)]
    )
    if checks != expected_checks or result != expected:
        status = (
            result
            if result in ("port", "content", "denied_login", "cancel")
            else "unexpected response"
        )
        raise RuntimeError(
            f"Local callback test failed for {mode} ({status}). Check port {CALLBACK_PORT}."
        )


def probe():
    report = {"account_checked": False, "remote_requests": 0, "port": CALLBACK_PORT}
    for mode in ("denial", "success", "private", "cancel", "timeout"):
        check_flow(mode)
        report[mode] = "passed"
    report["wrong_state_ignored"] = True
    report["pkce_s256"] = True
    return report


if __name__ == "__main__":
    print(json.dumps(probe(), indent=2))
