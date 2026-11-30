# Комплект для независимого аудита

Комплект рассчитан на размещение отдельной папкой `qwen-studio-pro/` в согласованной ветке. Корневые файлы существующего репозитория, включая зависимости Discord-бота, сохраняются.

## Происхождение

- Базовый коммит `Arthu27-patch-3` имеет SHA `cf588187d19dff804197ccd59008571e92ff64ff`. Studio в нём хранится ZIP-архивом. Из 30 записей локального и GitHub-архивов отличается только браузерный тест.
- Все файлы агентного ядра совпадают побайтно с последним локальным Preview. Изменены только стартовый PowerShell-скрипт, пути по умолчанию в оболочке и пути тестового запуска. [Хеши оригинала](PREVIEW_PROVENANCE.json)
- Оригинальный `research.py` из снимка QwenDevStudio-v04 побайтно совпадает с установленной копией. `engine.py` подгружает `document` и `ResearchError`; `dev_engine.py` также использует `search`. Зависимости `research` ограничены стандартной библиотекой Python. Дополнены оригинальные модули и фикстуры legacy-тестов. [Аудит импортов](IMPORTS.md)
- Исторический манифест сохраняет хеши и имена файлов. Машинные пути заменены метками; сведения о базах в манифесте ограничены схемой и агрегированными счётчиками. Полный текст ТЗ находится в `MASTER_SPEC_1.0.md` с удалённым путём к домашнему каталогу.

## Чистый запуск и проверки

Проверяемая конфигурация — Windows x64, CPython 3.11 и отдельная виртуальная среда. В PowerShell из каталога Studio:

```powershell
py -3.11 -m venv .venv
$python = '.\.venv\Scripts\python.exe'
& $python -m pip install -r requirements-win-py311.lock.txt
& $python -m pip check
& $python -X utf8 -m unittest discover -p 'test_qde1_*.py'
& $python -X utf8 QwenDevStudio-v04/selftest.py
& $python -X utf8 test_qde1_mcp.py
& $python -m playwright install chromium
& $python -X utf8 test_qde1_native_e2e.py
& $python -X utf8 qde1_benchmark_fixtures.py .\test-project
.\Start-Preview.ps1 -Project .\test-project\python
```

`requirements.txt` задаёт прямые зависимости запуска. `requirements-test.txt` добавляет Playwright. Файл `requirements-win-py311.lock.txt` фиксирует транзитивные версии для проверенной среды. Для ручного чата нужен работающий LM Studio с локальным OpenAI-совместимым API на порту 1234 и моделью Qwen. Для браузерного теста без `--real` модель имитируется. При использовании установленного Chrome можно задать его путь через `QDE_CHROME_EXECUTABLE`.

Win32-слой работает с дескрипторами файлов, точками повторной обработки и идентичностью файлов. Проверяйте допуск, запись, откат и MCP на локальном NTFS. Тесты символических ссылок требуют разрешения ОС на их создание. Для необязательной диагностики AppContainer и Job Object нужны Windows x64 и установленный компилятор .NET Framework. Диагностика создаёт временный профиль. Запуск произвольных проектов в Preview остаётся BLOCKED.

## Результаты проверки

В отдельном окружении Windows x64 импортированы 22 модуля, проверены ленивые импорты `research`, `pip check` завершился успешно. Прошли 40 тестов Preview, 116 тестов сопутствующего движка и браузерный сценарий Chrome с семью запросами и отменой. В legacy-наборе два теста символических ссылок пропущены, поскольку их создание недоступно в проверенной сессии Windows. Отдельно прошёл реальный MCP по stdio. В этом аудите браузер использовал тестовую модель.

Состав архива ограничен исходным кодом, документацией, тестовыми фикстурами и декларациями зависимостей. Проверка содержимого и имён файлов не выявила рабочих баз, журналов, распространённых форматов секретов и путей к личному профилю.

---

# Передача Fable → Codex · PR 1

Текст выше написан Codex: это заметки к комплекту, они сохранены без изменений. Ниже — передача Fable по разделу 31 ТЗ.

## Что сделано

Ветка `fable/agent-intelligence-upgrade`, PR в `Arthu27-patch-3`. Коммиты по порядку:

1. Исходники из `QDE_Stage2_Native_Agent_Preview.zip` распакованы в `qwen-studio-pro/` без изменений, 30 файлов, SHA-256 сверены с архивом. Архив в корне ветки оставлен.
2. Правила путей и секретов вынесены в `src/qwen_access_rules.py`; `qwen_workspace_access` реэкспортирует те же объекты (P0-3 в `FABLE_AUDIT.md`).
3. Область контрольного профиля берётся из `target_paths` отчёта профиля, а не из имени `extra.py` (P0-1).
4. Исходник, который агент требует изучить перед правкой, гарантированно попадает в промпт (P0-2).
5. Workflow `.github/workflows/qwen-studio-tests.yml`: четыре юнит-набора на `windows-latest` и `ubuntu-latest`, Python 3.11.
6. `FABLE_AUDIT.md`, эта передача, запись в `CHANGELOG.md`.

## Изменённые файлы

`src/qwen_access_rules.py` (новый), `src/qwen_workspace_access.py`, `src/qwen_native_agent.py`, `src/qwen_project_intelligence.py` (только строка импорта), `src/qwen_python_checks.py`, `test_qde1_native.py`, `test_qde1_python_checks.py`, `.github/workflows/qwen-studio-tests.yml`, `FABLE_AUDIT.md`, `FABLE_HANDOFF.md` (дописан), `CHANGELOG.md` (дописан). `qwen_v089.py`, `qwen_pro.py`, `qwen_studio.py`, `qwen_transactions.py`, `qwen_write_handles.py`, HTML и v04 не менялись. Рабочая установка Stage 1 не затронута.

## Решения и причины

- **Правила отдельно от Win32.** Минимальный перенос без изменения значений, а не ленивая загрузка kernel32. Win32-слой на Windows остаётся побайтно тем же, кроме блока импорта.
- **Профиль объявляет свои файлы.** Знание о фикстуре остаётся в профиле (`qwen_python_checks.SOURCE_PATH`) и в связке воркера (`qwen_v089.py:2715`). Ядро работает с любым профилем, который вернул `target_paths`. Если списка нет, задача останавливается без записи.
- **Обязательное наблюдение.** Модель просят изучить исходник, значит он обязан дойти до неё целиком (до лимита правки 8000 байт). Остальные наблюдения при нехватке места вытесняются первыми.

## Проверки, выполненные удалённо

| Где | Команда | Результат |
|---|---|---|
| Linux, Python 3.11.2, коммит 1 (как в архиве) | `python -X utf8 -m unittest <набор>` по каждому набору | `test_qde1_python_checks` 2 OK, `test_qde1_orders_checks` 3 OK; `test_qde1_native` и `test_qde1_intelligence` падают на импорте (`ctypes.WinDLL`) |
| Linux, Python 3.11.2, голова ветки | `python -X utf8 -m unittest test_qde1_native test_qde1_python_checks test_qde1_intelligence test_qde1_orders_checks` | 45 тестов, OK |
| GitHub Actions `windows-latest` и `ubuntu-latest`, Python 3.11 | то же, `-v` | 45 тестов, OK на обоих |
| Linux | новые тесты против кода до исправлений | падают: 2 теста P0-1 и 2 теста P0-2 |

## Проверки на Windows (Codex, компьютер пользователя)

Из папки `qwen-studio-pro` в PowerShell, тот же Python BionicTools, что использует Preview:

```powershell
python -X utf8 -m unittest -v test_qde1_native test_qde1_python_checks test_qde1_intelligence test_qde1_orders_checks
```
Ожидается: `Ran 45 tests`, `OK`. Тест `test_agent_core_imports_without_the_win32_layer` на Windows дополнительно проверяет, что `qwen_workspace_access.AccessError is qwen_access_rules.AccessError`.

```powershell
python -X utf8 .\test_qde1_native_e2e.py
```
Ожидается: семь сценариев с имитацией модели и отмена проходят, как до PR. Тексты, которые проверяет сценарий (`+++ after/extra.py` и т. п.), не менялись.

Если есть недостающие файлы комплекта (`research.py`, `requirements*.txt`, `selftest.py`, `test_qde1_mcp.py`), добавьте их в ветку и запустите команды из раздела «Чистый запуск» выше. В этой ветке их нет.

## Проверки с LM Studio и Qwen 3.5 4B (Codex)

1. `python -X utf8 .\test_qde1_native_e2e.py --real`: ожидается PASS, как в последнем отчёте Codex.
2. `python -X utf8 .\test_qde1_native_e2e.py --self-correction`: ожидается FAIL → исправление → PASS на `extra.py`. Профиль теперь передаёт `target_paths: ["extra.py"]`, поведение должно совпасть с прежним.
3. **Новый размер промпта (P0-2).** На любом проекте попросите исправить функцию в Python-файле размером 6,5–8 КБ, который агент ещё не читал целиком. Ожидается: в журнале строка `[AGENT] Читаю исходник для проверки влияния · <файл>`, на следующем шаге — правка без ошибки контекста LM Studio. Запишите `prompt_tokens` из строки `[AGENT] Токены модели` и загруженный размер контекста модели. Если LM Studio возвращает ошибку переполнения контекста, сообщите число: лимит 20000 байт нужно будет согласовать с контекстом.
4. Повторите серию «Проверка внутри Agent Mode» из `TEST_MATRIX.md` с `QDE_ORDERS_FIXTURE=1`. Ожидается тот же результат, что и раньше.

Ничего из этого раздела Fable не запускал. GTX 1060, LM Studio и реальная Qwen недоступны из удалённого окружения.

## Известные ограничения и риски

- На шаге после `impact_read` промпт больше прежнего (в тесте 13 360 байт; для 8 КБ файла с множеством кавычек и обратных слэшей наблюдение после повторного экранирования может быть почти вдвое больше лимита 20000 байт). Нужна проверка п. 3 на реальном контексте.
- Проблемы P1–P3 из `FABLE_AUDIT.md` не исправлялись в этом PR.
- Workflow запускается только при изменениях в `qwen-studio-pro/` и проверяет юнит-наборы. Браузерный e2e и Win32-слой на NTFS остаются локальными проверками.

## Откат

Весь PR: `git revert -m 1 <merge-коммит>` в `Arthu27-patch-3`. Отдельное исправление — `git revert <коммит>`. Коммиты независимы, кроме того, что тесты P0-1 и P0-2 лежат в `test_qde1_native.py` вместе с тестом P0-3. Рабочая установка Stage 1 не затронута, данные пользователя не переносились.

## Следующие задачи

См. раздел 5 `FABLE_AUDIT.md`: точечный патч вместо полной замены, фактические токены, формат наблюдений, затем Secure Execution и Quality Gate.
