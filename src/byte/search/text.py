import re
import unicodedata


def norm(text: str) -> str:
    text = unicodedata.normalize("NFC", text).casefold().replace("ё", "е")
    return " ".join(text.split())


def words(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", norm(text)))


def alias_key(text: str) -> str:
    key = norm(text)
    return {"студию": "студия", "телегу": "телега", "телеграмм": "телеграм"}.get(key, key)
