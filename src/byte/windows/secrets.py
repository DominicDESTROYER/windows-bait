"""Per-user generic Windows credentials. No disk, environment or plaintext fallback."""

import json
import os

from byte.core.types import ByteError


class Vault:
    def __init__(self, backend=None):
        self._backend = backend

    def _api(self):
        if self._backend is not None:
            return self._backend
        if os.name != "nt":
            raise ByteError("vault", "Для входа нужен диспетчер учётных данных Windows.")
        import win32cred

        return win32cred

    @staticmethod
    def _key(provider: str):
        if provider not in {"yandex", "spotify"}:
            raise ByteError("vault", "Неизвестный сервис.")
        return "ByteAssistant/" + provider

    def read(self, provider: str) -> dict:
        api = self._api()
        try:
            raw = api.CredRead(self._key(provider), api.CRED_TYPE_GENERIC, 0)["CredentialBlob"]
            data = json.loads(
                raw.decode("utf-16-le").rstrip("\x00") if isinstance(raw, bytes) else raw
            )
            if not isinstance(data, dict):
                raise ValueError()
            return data
        except ByteError:
            raise
        except Exception as exc:
            if getattr(exc, "winerror", None) == 1168:
                return {}
            raise ByteError(
                "vault", "Windows не смогла прочитать данные входа. Подключите аккаунт заново."
            ) from None

    def write(self, provider: str, value: dict):
        api = self._api()
        try:
            # pywin32 311 CredWrite accepts Unicode and CredRead returns UTF-16LE bytes.
            blob = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            if len(blob.encode("utf-16-le")) > 2560:
                raise ValueError()
            api.CredWrite(
                {
                    "Type": api.CRED_TYPE_GENERIC,
                    "TargetName": self._key(provider),
                    "UserName": "ByteAssistant",
                    "CredentialBlob": blob,
                    "Persist": api.CRED_PERSIST_LOCAL_MACHINE,
                },
                0,
            )
        except Exception:
            raise ByteError(
                "vault", "Не удалось сохранить вход в диспетчере учётных данных Windows."
            ) from None

    def delete(self, provider: str):
        api = self._api()
        try:
            api.CredDelete(self._key(provider), api.CRED_TYPE_GENERIC, 0)
        except Exception as exc:
            if getattr(exc, "winerror", None) != 1168:
                raise ByteError(
                    "vault",
                    "Проверьте удаление записи ByteAssistant в диспетчере учётных данных Windows.",
                ) from None
