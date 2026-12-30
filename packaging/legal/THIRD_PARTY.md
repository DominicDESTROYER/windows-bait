# Компоненты автономной версии

Байт использует динамически загружаемые библиотеки. В варианте PyInstaller они расположены в папке `_internal`. В варианте со встроенным Python они расположены в `runtime`.

- CPython 3.12.10 для Windows x64, Copyright Python Software Foundation. Условия и уведомления находятся в `licenses/Python.txt` или `runtime/LICENSE.txt`. [Дистрибутив и исходный код](https://www.python.org/downloads/release/python-31210/).
- Для основного варианта используется загрузчик PyInstaller 6.17.0, Copyright PyInstaller Development Team, Giovanni Bajo и McMillan Enterprises. Лицензия GPL с исключением для загрузчика находится в `licenses/PyInstaller.txt`. [Исходный код](https://github.com/pyinstaller/pyinstaller/releases/tag/v6.17.0).
- Qt 6.8.3, PySide6 Essentials и Shiboken 6.8.3, Copyright The Qt Company Ltd и другие авторы. В этой сборке используются библиотеки под GNU LGPL версии 3. См. приложенные LGPL-3.0.txt и GPL-3.0.txt. [Исходники Qt](https://download.qt.io/archive/qt/6.8/6.8.3/submodules/), [исходники Qt for Python](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.8.3-src/). Совместимые библиотеки можно заменить в `_internal` или `runtime/Lib/site-packages`. Условия использования Байта не ограничивают модификацию этих библиотек и обратную разработку для отладки таких изменений.
- pywin32 311, Copyright Mark Hammond и другие авторы. Уведомления из пакета размещены в `licenses` или вместе с библиотеками win32 и win32com. [Исходный код](https://github.com/mhammond/pywin32/releases/tag/b311).
- Рабочие библиотеки Microsoft Visual C++ входят в официальные пакеты Python и Qt. Права на них принадлежат Microsoft.
- SQLite включена в дистрибутив CPython. [Статус общественного достояния](https://sqlite.org/copyright.html).

Перед распространением собственной сборки проверьте условия соответствующих компонентов, включая предоставление исходных текстов LGPL.



## Дополнительные компоненты версии 1.0

- Клиент [yandex-music 3.3.1](https://pypi.org/project/yandex-music/3.3.1/) и Ynison от MarshalX и участников проекта используются согласно LGPL-3.0-only. Полный текст лицензии приведён в `LGPL-3.0.txt` и `GPL-3.0.txt`. Независимые исходные модули клиента находятся в `_internal/yandex_music` или `runtime/Lib/site-packages/yandex_music`. Совместимую версию можно заменить. Модификация библиотек и обратная разработка для отладки этих изменений не ограничиваются условиями Байта.
- [Vosk API 0.3.45](https://github.com/alphacep/vosk-api) от Alpha Cephei и [vosk-model-small-ru-0.22](https://alphacephei.com/vosk/models) поставляются по Apache License 2.0. Файл `Apache-2.0.txt` содержит текст лицензии. Встроенная модель не требует регистрации.
- [python-sounddevice](https://python-sounddevice.readthedocs.io/) и [PortAudio](https://www.portaudio.com/) распространяются по MIT. Сборка использует стандартную Windows x64 DLL без ASIO. Уведомление PortAudio приведено в `PortAudio.txt`.
- В `betterproto.txt` приведены сведения об авторстве и MIT-лицензия [betterproto 1.2.5](https://pypi.org/project/betterproto/1.2.5/).
- Для создания PDF используется DejaVu Sans. Лицензия на шрифт находится в `DejaVu-LICENSE.txt`. Включены ReportLab, Pillow, python-docx, lxml, openpyxl и et_xmlfile.
- Pydantic, ядро проверки типов, библиотеки HTTP, WebSocket и другие зависимости зафиксированы в `requirements.txt`. Уведомления авторов из дистрибутивов находятся в `licenses/python` либо в метаданных пакетов каталога `runtime/Lib/site-packages`.
- Ollama, Qwen3, тестовый синтезатор eSpeak NG, клиенты музыкальных сервисов, подписки и аудиозаписи в состав программы не входят. Для Spotify используется официальный Web API. Байт не связан с правообладателями музыкальных сервисов.
