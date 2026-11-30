# Карта импортов

| Компонент | Локальные зависимости | Внешние зависимости |
|---|---|---|
| Браузерная оболочка | `qwen_pro`, `qwen_studio`, `qwen_transport`, `qwen_workspace`, `qwen_workspace_access` | Стандартная библиотека, Win32 через ctypes |
| Воркер и агент | `qwen_v089`, `qwen_native_agent`, `qwen_execution`, `qwen_project_intelligence`, `qwen_python_checks`, `qde1_orders_checks`, `qwen_transactions`, `qwen_write_handles` | `httpx`, `mcp`; их транзитивные версии закреплены в lock-файле |
| Сопутствующий движок | `engine`, `token_budget`, `memory`, `dev_engine`, `checks`, `research` | Playwright при выборе браузерной проверки. Node.js для необязательных проверок JavaScript |
| Research | Локальных импортов нет | `http.client`, `ipaddress`, `socket`, `ssl`, `time`, `html.parser`, `urllib.parse` из стандартной библиотеки |
| Legacy-тесты | `selftest`, `ui_client`, `benchmark`, оригинальные `test_v2` и `test_engine` | Playwright для отдельного браузерного сценария |

Воркер разрешает путь к движку как соседний каталог `QwenDevStudio-v04`, поэтому при переносе сохраняйте структуру. `tkinter` нужен только для отдельного Tk-интерфейса. Встроенный MCP запускается через stdio. Внешний поиск `research` использует сеть при вызове, а тесты проверяют его с локальными фикстурами и подменами. Записи с проверочными паролями и URL с `example.org` или `example.com` являются искусственными тестовыми данными.
