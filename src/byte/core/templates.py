"""Editable starting scenarios. Their identifiers have no authority of their own."""

from byte.core.spec import parse_scenario

CODING = parse_scenario(
    {
        "version": 1,
        "id": "coding",
        "name": "Пора кодить",
        "phrases": ["пора кодить", "режим разработки"],
        "steps": [
            {
                "id": "s1",
                "op": "project.open",
                "project": "project.neural",
                "app": "app.vscode",
                "on_error": "stop",
            },
            {"id": "s2", "op": "folder.open", "folder": "project.neural", "on_error": "continue"},
            {"id": "s3", "op": "music.resume", "provider": "yandex", "on_error": "continue"},
            {
                "id": "s4",
                "op": "timer.start",
                "minutes": 50,
                "label": "Разработка",
                "on_error": "stop",
            },
        ],
    }
)
STUDY = parse_scenario(
    {
        "version": 1,
        "id": "study",
        "name": "Учёба",
        "phrases": ["учёба", "подготовь всё для лабы"],
        "parameters": [{"id": "subject", "kind": "folder", "label": "Папка предмета"}],
        "steps": [
            {"id": "s1", "op": "folder.open", "folder": "param.subject"},
            {
                "id": "s2",
                "op": "note.create",
                "folder": "param.subject",
                "name": "Конспект {today}.md",
            },
            {"id": "s3", "op": "document.open", "file": "result.s2", "on_error": "continue"},
            {"id": "s4", "op": "timer.start", "minutes": 25, "label": "Учёба"},
        ],
    }
)
REST = parse_scenario(
    {
        "version": 1,
        "id": "break",
        "name": "Перерыв",
        "phrases": ["перерыв", "пора отдохнуть"],
        "steps": [
            {"id": "s1", "op": "music.pause", "provider": "yandex", "on_error": "continue"},
            {"id": "s2", "op": "timer.start", "minutes": 5, "label": "Пора вернуться"},
        ],
    }
)
TEMPLATES = (CODING, STUDY, REST)
