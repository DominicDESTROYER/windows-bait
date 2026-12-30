"""Pure in-memory document generation. The preview bytes are the bytes written."""

import csv
import io
import json
import os
import sys
import threading
from datetime import date
from pathlib import Path

from byte.core.spec import read_json
from byte.core.types import ByteError, Creation, Template
from byte.windows.filesystem import SOURCES

FORMATS = {
    ".md": "Markdown",
    ".txt": "Текст",
    ".csv": "CSV",
    ".json": "JSON",
    ".docx": "Word",
    ".xlsx": "Excel",
    ".pdf": "PDF",
    ".c": "C",
    ".cpp": "C++",
    ".h": "Заголовок",
    ".py": "Python",
}
LAYOUTS = {
    "empty": (),
    "project": ("src", "tests", "docs"),
    "study": ("Лекции", "Практика", "Материалы"),
}
STARTERS = {
    ".c": "#include <stdio.h>\n\nint main(void) {\n    return 0;\n}\n",
    ".cpp": "#include <iostream>\n\nint main() {\n    return 0;\n}\n",
    ".h": "#pragma once\n",
    ".py": 'def main():\n    pass\n\n\nif __name__ == "__main__":\n    main()\n',
}
_PDF_LOCK = threading.Lock()


def templates(suffix: str):
    if suffix in SOURCES:
        return (Template.EMPTY, Template.STARTER)
    if suffix in {".csv", ".xlsx"}:
        return (Template.TABLE, Template.EMPTY, Template.TEXT)
    if suffix == ".json":
        return (Template.EMPTY, Template.TEXT)
    return (Template.NOTE, Template.TASKS, Template.EMPTY, Template.TEXT)


def check_options(c: Creation, directory=False):
    if (
        not isinstance(c.template, Template)
        or type(c.open_after) is not bool
        or c.separator not in {",", ";"}
        or not isinstance(c.text, str)
        or c.template != Template.TEXT
        and c.text
    ):
        raise ByteError("format", "Проверьте параметры документа.")
    if directory:
        if c.text or c.layout not in LAYOUTS:
            raise ByteError("layout", "Укажите встроенную структуру папки.")
        return
    suffix = Path(c.name).suffix.casefold()
    if suffix not in FORMATS or c.layout != "empty":
        raise ByteError("format", "Выберите доступный формат нового документа.")
    if c.template not in templates(suffix):
        raise ByteError(
            "template", "Содержимое не подходит для выбранного формата. Измените шаблон."
        )
    if len(c.text) > 65536 or "\0" in c.text:
        raise ByteError("content", "Допустим текст без нулевых символов длиной до 65 536 знаков.")


def tree(c: Creation) -> str:
    children = LAYOUTS[c.layout]
    return "\n".join(
        [
            c.name + "/",
            *(
                ("└─ " if i == len(children) - 1 else "├─ ") + part + "/"
                for i, part in enumerate(children)
            ),
        ]
    )


def _plain(c: Creation, today: date) -> str:
    if c.template == Template.TEXT:
        return c.text
    if c.template == Template.EMPTY:
        return ""
    if c.template == Template.STARTER:
        return STARTERS[Path(c.name).suffix.casefold()]
    title = Path(c.name).stem
    markdown = c.name.casefold().endswith(".md")
    heading = "# " if markdown else ""
    section = "## Задачи" if markdown else "Задачи"
    tasks = "- [ ] " if markdown else "☐ "
    if c.template == Template.TASKS:
        section = ""
    return (
        f"{heading}{title}\n\n{today:%d.%m.%Y}\n\n"
        + (section + "\n" if section else "")
        + tasks
        + "\n"
    )


def _rows(c: Creation) -> list[list[str]]:
    if c.template == Template.TABLE:
        return [["Задача", "Срок", "Статус"]]
    if not c.text:
        return []
    # The form uses tabs between columns, so a literal comma or semicolon is data.
    rows = [line.split("\t") for line in c.text.splitlines()]
    if max((len(row) for row in rows), default=0) > 256 or any(
        len(cell) > 32767 for row in rows for cell in row
    ):
        raise ByteError("table", "Сократите текст ячеек или количество столбцов.")
    return rows


def _csv(c: Creation, rows: list[list[str]]) -> str:
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, delimiter=c.separator, lineterminator="\r\n", quoting=csv.QUOTE_ALL)
    for row in rows:
        # A spreadsheet opened via file association must not evaluate user formulas.
        writer.writerow(
            ["'" + s if s.lstrip().startswith(("=", "+", "-", "@")) else s for s in row]
        )
    return buf.getvalue()


def _xlsx(rows: list[list[str]]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.utils import get_column_letter

    book = Workbook()
    sheet = book.active
    sheet.title = "Лист 1"
    widths = {}
    for i, row in enumerate(rows, 1):
        for j, value in enumerate(row, 1):
            cell = sheet.cell(i, j, value)
            cell.data_type = "s"
            widths[j] = max(widths.get(j, 12), min(64, len(value) + 4))
    for j, width in widths.items():
        sheet.column_dimensions[get_column_letter(j)].width = width
    out = io.BytesIO()
    book.save(out)
    book.close()
    return out.getvalue()


def _docx(c: Creation, text: str) -> bytes:
    from docx import Document

    doc = Document()
    doc.core_properties.author = "Байт"
    doc.core_properties.comments = ""
    for i, line in enumerate(text.splitlines() or [""]):
        if not i and c.template in {Template.NOTE, Template.TASKS}:
            doc.add_heading(line, 0)
        elif line == "Задачи" and c.template == Template.NOTE:
            doc.add_heading(line, 1)
        else:
            doc.add_paragraph(line)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def _pdf(c: Creation, text: str) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import simpleSplit
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen.canvas import Canvas

    paths = [
        Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[3]))
        / "assets"
        / "DejaVuSans.ttf",
        Path(os.getenv("WINDIR", "C:/Windows")) / "Fonts" / "arial.ttf",
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ]
    with _PDF_LOCK:
        font = "ByteSans"
        if font not in pdfmetrics.getRegisteredFontNames():
            source = next((p for p in paths if p.is_file()), None)
            if not source:
                raise ByteError(
                    "module", "Для PDF нужен шрифт с кириллицей. Можно выбрать Markdown."
                )
            pdfmetrics.registerFont(TTFont(font, str(source)))
        out = io.BytesIO()
        pdf = Canvas(out, pagesize=A4, pageCompression=1)
        pdf.setTitle(Path(c.name).stem)
        pdf.setAuthor("Байт")
        width, height = A4
        y = height - 67
        for i, line in enumerate(text.expandtabs(4).splitlines() or [""]):
            title = not i and c.template in {Template.NOTE, Template.TASKS}
            size = 21 if title else 11
            limit = width - 112
            for part in simpleSplit(line, font, size, limit) or [""]:
                # Wrap unbroken strings too, with linear total work.
                while True:
                    if y < 55:
                        pdf.showPage()
                        y = height - 67
                    pdf.setFont(font, size)
                    pdf.setFillColorRGB(0.25, 0.17, 0.48) if title else pdf.setFillColorRGB(
                        0.11, 0.12, 0.18
                    )
                    end = min(240, len(part))
                    if pdfmetrics.stringWidth(part[:end], font, size) > limit:
                        lo, hi = 1, end
                        while lo + 1 < hi:
                            mid = (lo + hi) // 2
                            if pdfmetrics.stringWidth(part[:mid], font, size) <= limit:
                                lo = mid
                            else:
                                hi = mid
                        end = lo
                    pdf.drawString(56, y, part[:end])
                    y -= size * 1.52
                    if end == len(part):
                        break
                    part = part[end:]
        pdf.showPage()
        pdf.save()
        return out.getvalue()


def generate(c: Creation, today: date) -> tuple[bytes, str]:
    check_options(c)
    suffix = Path(c.name).suffix.casefold()
    try:
        if suffix in {".csv", ".xlsx"}:
            rows = _rows(c)
            if suffix == ".xlsx":
                return _xlsx(rows), "\n".join("   |   ".join(row) for row in rows)
            text = _csv(c, rows)
        else:
            text = _plain(c, today)
            if suffix == ".json":
                if not text.strip():
                    text = "{}\n"
                read_json(text)
                json.dumps(json.loads(text), allow_nan=False)
            if suffix == ".docx":
                return _docx(c, text), text
            if suffix == ".pdf":
                return _pdf(c, text), text
        return text.encode("utf-8"), text
    except ByteError:
        raise
    except ImportError as exc:
        raise ByteError(
            "module", "Модуль формата недоступен. Выберите Markdown или установите полную сборку."
        ) from exc
    except (ValueError, TypeError, UnicodeError, OverflowError, csv.Error) as exc:
        raise ByteError(
            "content", "Не удалось сформировать документ. Проверьте содержимое."
        ) from exc
