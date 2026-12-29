# Компоненты автономной версии

Байт использует динамически загружаемые библиотеки. В варианте PyInstaller они расположены в папке `_internal`. В варианте со встроенным Python они расположены в `runtime`.

- CPython 3.12.10 для Windows x64, Copyright Python Software Foundation. Условия и уведомления находятся в `licenses/Python.txt` или `runtime/LICENSE.txt`. [Дистрибутив и исходный код](https://www.python.org/downloads/release/python-31210/).
- Для основного варианта используется загрузчик PyInstaller 6.17.0, Copyright PyInstaller Development Team, Giovanni Bajo и McMillan Enterprises. Лицензия GPL с исключением для загрузчика находится в `licenses/PyInstaller.txt`. [Исходный код](https://github.com/pyinstaller/pyinstaller/releases/tag/v6.17.0).
- Qt 6.8.3, PySide6 Essentials и Shiboken 6.8.3, Copyright The Qt Company Ltd и другие авторы. В этой сборке используются библиотеки под GNU LGPL версии 3. См. приложенные LGPL-3.0.txt и GPL-3.0.txt. [Исходники Qt](https://download.qt.io/archive/qt/6.8/6.8.3/submodules/), [исходники Qt for Python](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.8.3-src/). Совместимые библиотеки можно заменить в `_internal` или `runtime/Lib/site-packages`. Условия использования Байта не ограничивают модификацию этих библиотек и обратную разработку для отладки таких изменений.
- pywin32 311, Copyright Mark Hammond и другие авторы. Уведомления из пакета размещены в `licenses` или вместе с библиотеками win32 и win32com. [Исходный код](https://github.com/mhammond/pywin32/releases/tag/b311).
- Рабочие библиотеки Microsoft Visual C++ входят в официальные пакеты Python и Qt. Права на них принадлежат Microsoft.
- SQLite включена в дистрибутив CPython. [Статус общественного достояния](https://sqlite.org/copyright.html).

Перед распространением собственной сборки проверьте условия соответствующих компонентов, включая предоставление исходных текстов LGPL.
