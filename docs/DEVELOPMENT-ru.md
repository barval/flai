# Разработка

Руководство для контрибьюторов ПЛИИ: где лежит код, как запускать набор тестов и какие CLI-инструменты поставляются вместе с приложением. Правила проекта и жёсткие ограничения описаны в [../AGENTS.md](../AGENTS.md) — этот документ предполагает, что вы их уже прочитали.

## Расположение кода

| Путь | Что там находится |
|------|------------------|
| `app/__init__.py` | `create_app()` — точка входа Flask и регистрация блюпринтов |
| `app/routes/` | HTTP-слой: auth, chat, admin, queue, messages, sessions, documents, backups, events, debug, rlm, `/v1` |
| `app/queue.py` | `RedisRequestQueue` — быстрый (CPU) и медленный (GPU) воркеры, сериализация VRAM, обработчики задач |
| `app/resource_manager.py` | Стоимость KV-кэша по модулям, оценка VRAM, `ensure_vram_for()` |
| `app/llamacpp_client.py` | `DirectLlamaBackend` и `LlamaSwapBackend` |
| `app/database.py` | `get_db()`, инициализация схемы, `_autofit_context()` |
| `app/tasks/` | Фоновые задачи: `dry_load.py`, `health_monitor.py` |
| `modules/` | Подсистемы моделей: base/router, multimodal, sd_cpp, cam, rag, audio, tts, slm, search, video, crawler, rlm |
| `prompts/ru/`, `prompts/en/` | Шаблоны промптов, `skills.txt` (единственный источник правды для списков возможностей) |
| `services/` | Сервисы не на Python (kokoro TTS, обёртка ltxvideo) |
| `tests/` | Набор тестов pytest, `tests/load/` для Locust |
| `translations/` | Каталоги Flask-Babel (`en`, `ru`) |

## Линт и проверка типов

```bash
ruff check .
mypy app/ modules/               # блокирует CI; заглушённых модулей не осталось
```

## Зависимости и lock-файл

Диапазоны версий, которые правит человек, лежат в `requirements.txt` и `pyproject.toml`; точный
набор, который ставится в образ, закреплён в `requirements.lock`. Поскольку образ ставится из
lock-файла, повышение версии разрешается из манифеста в отдельном контейнере, фиксируется в
lock-файле и затем пересобирается, чтобы образ гарантированно ему соответствовал:

```bash
docker run --rm -v "$PWD":/src -w /src python:3.13-slim \
  sh -c "pip install -q --no-cache-dir -r requirements.txt && pip freeze" > requirements.lock
docker compose -f docker-compose.gpu.yml build web
docker run --rm flai-web:latest pip freeze > /tmp/lock-check
diff <(sort requirements.lock) <(sort /tmp/lock-check)   # должно быть пусто
```

`setuptools` закреплён в lock-файле явно: базовый образ приносит свою копию, а lock поднимает её до
исправленного выпуска; `pip freeze` в образе показывает установленный дистрибутив, поэтому проверка
выше сравнивает lock-файл целиком.

test-job в CI сначала ставит `requirements.lock` и добавляет только тестовый инструментарий, поэтому
тесты идут на тех же зависимостях приложения, что и образ. CI проверяет `requirements.lock` через
`pip-audit`, поэтому версия с известной уязвимостью поднимается в манифесте, lock-файле и теге образа
сразу. Закреплённые образы сканируются Trivy в режиме отчёта: их публикуют третьи стороны, и находка
в них исправляется пересборкой наверху, а не здесь. Базовые образы с плавающим тегом
(`python:3.13-slim`, `searxng`) закреплены дайджестом — осознанное обновление заменяет значение
`sha256:`, а не номер версии. Действие сканирования закреплено коммитом по той же причине: в марте
2026 года компрометация Trivy переписала его версионные теги.

## Тесты

ПЛИИ поставляет тесты для каждого ключевого компонента, а также нагрузочные тесты для веб-интерфейса.

Защитные тесты релиза v14.2 покрывают цитаты RAG (`test_rag_citations.py`), поиск по сессиям/группы/закрепление (`test_session_search.py`), устанавливаемое PWA и уведомления (`test_pwa.py`), пакет наблюдаемости и подробные метрики (`test_monitoring_pack.py`, `test_metrics_detail.py`), проверку обновлений в админке (`test_admin_update_check.py`), откат развёртывания (`test_deploy_rollback.py`), необязательный фоновый Web Push (`test_web_push.py`), регенерацию/ветвление ответов (`test_message_branching.py`), языковую гигиену ответов (`test_text_hygiene.py`), кнопки сообщений в умной справке (`test_help_topics.py`), ограничение памяти по `skip_slm` (`test_context_assembly.py`) и точечные правки документов (`test_document_targeted_edits.py`).

Защитные тесты релиза v14.3 добавляют трёхслойный голосовой диалог и совмещённый triage (`test_voice_dialog.py`, `test_voice_dialog_ui.py`, `test_voice_triage.py`, `test_voice_help.py`; бенчмарк `bench/voice_triage.py`), уточняющие вопросы об изображениях (`test_session_images.py`), разбор Docling (`test_docling_client.py`), интерпретатор `run_python` (`test_code_interpreter.py`), мажорную миграцию PostgreSQL в скриптах развёртывания (`test_deploy_pg_migration.py`), аддитивные сценарии `.env` для новой установки и обновления (`test_deploy_scripts.py`), строки карточек документов (`test_document_card_rows.py`), отображение цитат и сохранённых ссылок (`test_links_new_tab_ui.py`, `test_documents_preview_ui.py`) и Unicode-помощники подсветки слов (`test_tts_sentences_js.py`, `test_voice_dialog_ui.py`).

**Язык:** код тестов — только на английском: имена тестов, докстринги, комментарии и фикстуры, не являющиеся языковыми данными. Русские входные и ожидаемые строки допустимы только там, где тест проверяет поведение для русского языка (морфология, извлечение SLM, слова дат, каталоги локализации); всё остальное пишется по-английски.

### Установка

```bash
pip install -e ".[test]"
```

### Запуск

```bash
pytest                           # everything
pytest -m unit                   # only unit tests (no external deps)
pytest -m "not slow"             # skip slow tests
pytest -m "not (requires_db or requires_redis)"
pytest --cov=app --cov=modules --cov-report=html
pytest tests/test_queue.py       # a specific file
```

Каждый тестовый модуль создаёт собственные Flask-приложения (`create_app()` → потоки воркеров, Redis, Qdrant), поэтому между модулями может протекать состояние. В CI весь набор запускается как `pytest --forked` (`pytest-forked` в dev-зависимостях (extras)): каждый модуль выполняется в собственном подпроцессе, что изолирует это состояние и проявляет ошибки отдельного модуля вместо межмодульных эффектов порядка. На одиночной машине разработки та же изоляция применима на более крупном уровне — запускайте только затронутые наборы (о бюджете памяти см. AGENTS.md), а сборка Docker-образа выполняется только при успешном прохождении набора. `./deploy.sh --run-tests` прогоняет этот набор после завершения развёртывания.

ПЛИИ включает комплексное тестирование всех ключевых компонентов и нагрузочное тестирование веб-интерфейса.

### Нагрузочное тестирование

Нагрузочные тесты используют [Locust](https://locust.io/) для эмуляции одновременных пользователей.

```bash
# Install Locust (if not already installed)
pip install locust

# Web interface — open http://localhost:8089
locust -f tests/load/locustfile.py --host http://localhost:5000

# Headless mode — 10 users, spawn 2/sec, run 1 minute
locust -f tests/load/locustfile.py --headless -u 10 -r 2 --run-time 1m

# Using the convenience script
./tests/load/run_load_test.sh --host http://localhost:5000 --users 10 --spawn-rate 2 --run-time 1m
```

---

### Бенчмарки

В `bench/` лежат скрипты, которые замеряют один горячий путь на реальной базе. Они не входят в набор тестов: скрипт создаёт и удаляет собственные синтетические строки и работает секунды.

```bash
# Статистика корпуса для BM25: живой подсчёт против кэша
DATABASE_URL=... python -m bench.lexical stats --chunks 10000

# Зеркалирование чанков: вставка по одной строке против одного executemany
DATABASE_URL=... python -m bench.lexical store --chunks 300
```

Что именно замеряет каждая подкоманда — в [bench/README.md](../bench/README.md).

Подробные инструкции по нагрузочному тестированию — в [tests/load/README-ru.md](../tests/load/README-ru.md).

---

### Структура тестов

- **Фикстуры** в `tests/conftest.py`:
  - `test_app` — изолированное приложение + временные каталоги
  - `client` — тестовый клиент Flask
  - `runner` — раннер CLI

### Моки внешних сервисов

**Внешние сервисы ВСЕГДА заменяются моками**:
- Redis (`redis.from_url`)
- llama.cpp (`app.llamacpp_client.LlamaCppClient`)
- Qdrant (`modules.rag.QdrantClient`)

### Режим базы данных

- **По умолчанию мок** (без `DATABASE_URL`).
- **Отдельная база для тестов**, когда нужен настоящий PostgreSQL: тесты пишут, удаляют и очищают таблицы, поэтому запускаются только против базы, имя которой оканчивается на `_test`. С любым другим `DATABASE_URL` все тесты с маркером `requires_db` пропускаются — собственная база установки никогда не является целью тестов.

```bash
docker exec flai-postgres psql -U flai -d postgres -c "CREATE DATABASE flai_test OWNER flai"
docker exec flai-postgres sh -lc 'pg_dump -U flai --schema-only -d flai | psql -U flai -d flai_test'
DATABASE_URL=postgresql://flai:<пароль>@<хост postgres>:5432/flai_test pytest -m requires_db
```

### Фоновые воркеры

Потоки `RedisRequestQueue` останавливаются через `stop_workers(timeout=3)` в teardown фикстуры `test_app`, чтобы pytest не зависал.

### Доступные маркеры

- `unit` — быстрые юнит-тесты
- `integration` — тесты, требующие внешних сервисов (мокируются)
- `e2e` — сквозные тесты
- `slow` — долгие тесты
- `requires_db` — тесты, требующие PostgreSQL
- `requires_redis` — тесты, требующие Redis

### Примеры тестов

`tests/test_resource_manager_ltx_unload.py`

11 тестов в 4 классах:
  - `Preflight` — логика предварительной проверки
  - `Cache` — поведение кэша результатов на 30 с
  - `SuccessCondition` — достижимое условие успеха
  - `DockerRestart` — перезапуск Docker после трёх таймаутов подряд

`tests/test_morph.py` **(НОВОЕ в v9.0)**

16 тестов морфологического анализа pymorphy3 для названий комнат камер.

`tests/test_memory_store.py` **(НОВОЕ в v14.1)**

25 тестов хранилища памяти в PostgreSQL: токенизация и оценка по ключевым словам, свежесть и временные окна, косинусное сходство, адаптивный порог recall и его настройки, миграция старого SQLite и структурная полнота замены `flai-memory-embed`.

`tests/test_slm_module.py` / `tests/test_slm_warmup.py` **(ОБНОВЛЕНО в v14.1)**

19 + 2 теста интерфейса `SlmModule` на PostgreSQL, изоляции профилей, архивации, сходства, адаптивного recall/эмбеддингов и прогрева БД или сайдкара.

`tests/test_slm_rules.py` **(НОВОЕ в v9.0)**

29 тестов извлечения фактов SLM на основе правил: разбиение на предложения, оценка по паттернам категорий (предпочтения, факты, инструкции, особенности личности), нормализация текста, сходство по Левенштейну, извлечение фактов, дедупликация и разбор явного запроса «запомни».

`tests/test_slm_merge_rules.py` **(НОВОЕ в v9.0)**

16 тестов слияния фактов SLM на основе правил: fast_cleanup (точные дубликаты, фрагменты), edit_distance_merge (почти-дубликаты по Левенштейну), fragment_merge (более строгое определение подстрок), temporal_decay (автоархивирование старых фактов с низкой уверенностью) и логика планирования слияния.

`tests/test_backups.py`

Исправлено в v9.0:
в фикстуру `app` добавлен `Babel(flask_app)` (вызывало KeyError 'babel')
`test_restore_backup` исправлен через `dirs_exist_ok=True` в `app/routes/backups.py:restore_backup()` (старые файлы `data/slm` теперь лишь необязательные данные совместимости)

`tests/test_api_docs.py` **(НОВОЕ в v12.3)**

5 тестов интерактивного справочника по API: Swagger UI отдаётся без ссылок на CDN (атрибуты `src`/`href` только у тегов `script`/`link`/`img` — обычные ссылки-атрибуции `<a href>` ничего не загружают), валидный документ OpenAPI 3.0.3 по адресу `/v1/openapi.json`, объявлена глобальная Bearer-аутентификация, **защита от расхождения маршрутов** (каждый зарегистрированный маршрут `/v1` обязан иметь запись в спеке и наоборот; маршруты документации `/v1/docs*` + `/v1/openapi.json` исключены) и наличие ключевых путей. Эта защита не даёт `docs/openapi-v1.yaml` отстать от реализации.

`tests/test_api_inventory.py` **(НОВОЕ в v12.3)**

Контрактный тест, перечисляющий все 26 ожидаемых путей `/v1` с их наборами методов; сборка падает при отсутствующем или неожиданном маршруте (маршруты документации `/v1/docs`, `/v1/docs/oauth2-redirect.html`, `/v1/openapi.json` вынесены в отдельный белый список).

Файлы тестов публичного API `/v1` (все добавлены в v12.3): `test_api_v1_auth.py` (Bearer-аутентификация, 8 тестов), `test_api_v1_chat.py` (чат sync/SSE/непрерывность сессии, 28 тестов), `test_api_v1_embeddings.py` (12 тестов), `test_api_v1_media.py` (генерация изображений/видео/аудио, 77 тестов), `test_api_v1_ratelimit.py` (9 тестов), `test_api_chat_async.py` (асинхронный чат + поллинг, 16 тестов), `test_api_tasks.py` (список/статус/отмена/содержимое задач с проверкой владельца, 27 тестов), `test_api_documents.py` (12 тестов), `test_api_rlm.py` (8 тестов), `test_api_sessions.py` (8 тестов), `test_api_limits.py` (19 тестов: лимит слотов ожидания, CORS), `test_api_bridge.py` (68 тестов: разрешение сессии, постановка в очередь, ожидание, стриминг, проверка владельца при перепостановке), `test_api_tokens.py` (управление API-ключами, 11 тестов).

**Файлы тестов веб-краулера (Crawl4AI, v12.4) (все новые в v12.4):** `test_crawler_guard.py` (8 тестов: диапазоны SSRF, credentials, порт), `test_crawler_config.py` (3 теста: значения allow-list по умолчанию, разбор env), `test_crawler_module.py` (15 тестов: доступность, контракт /md, область клиентского BFS, капы, дедлайн, антибот `SiteBlockedError`), `test_read_page_tool.py` (7 тестов: схема инструмента, гейтинг, локализованные ошибки), `test_router_crawl.py` (2 теста: разбор маркера `[-CRAWL-]`, маркер поиска не тронут), `test_crawl_task.py` (42 теста: выделенный исполнитель, отсутствие связки с GPU вне лока индексации, замена домена, квота, бюджет контекста, откат на веб-поиск при антиботе), `test_crawl_ui.py` (15 тестов: размещение сервиса в compose + отсутствие опубликованных портов, `docker compose config`, метки стадий в каталогах ru/en против msgid в chat.html, счётчик читает `data.pages`, инициализация флага деплоя).

### Известные проблемы с тестами
  - **Скорость юнит-тестов:** у `CamModule` есть 5 повторов инициализации по 2 с, из-за чего `test_cam.py` занимает ~10 с на фикстуру. Сборку не блокирует, но медленно.
  - **Нагрузочные тесты** (`tests/load/`) исключены из коллекции pytest — им нужны фикстуры locust. Запускаются отдельно: `locust -f tests/load/locustfile.py --host http://localhost:5000` или `locust -f tests/load/locustfile_public.py --host http://localhost:5000` для публичных эндпоинтов.

### Исправления тестовой инфраструктуры (v9.0)
  - `tests/test_backups.py`: добавлен `Babel(flask_app)`.
  - `tests/test_resource_manager.py`: `patch("app.resource_manager.requests.X", new=mock)`.
  - `app/routes/backups.py:restore_backup()`: `dirs_exist_ok=True`.
  - `tests/test_morph.py` **(НОВОЕ):** 16 тестов морфологического анализа pymorphy3.

## Настройка для контрибьюторов

При добавлении или изменении переменных окружения в `app/config.py` обновлять нужно и `.env`, и `.env.example`. В `.env` лежат реальные значения, в `.env.example` — плейсхолдеры и комментарии. Порядок секций должен совпадать, и секреты из `.env` никогда не должны попадать в `.env.example`. Полный справочник переменных — в [CONFIGURATION-ru.md](CONFIGURATION-ru.md).

## CLI-инструменты

```bash
docker exec flai-web flask admin-password <password>
docker exec flai-web flask cleanup-uploads
docker exec flai-web flask migrate-messages-format [--dry-run]
docker exec flai-web flask backfill-attachment-paths [--dry-run]
docker exec flai-web flask import-history-to-slm [--force] [user_id]
```

`backfill-attachment-paths` переносит на диск вложения старых сообщений чата, которые всё ещё лежат base64 внутри JSON-контента: каждая часть сохраняется через `save_uploaded_file` (первичная переиспользует `file_path` строки), полезная нагрузка заменяется сохранённым относительным путём, а колонка `file_data` очищается только там, где есть `file_path`. Base64 на уровне колонки очищается только когда файл по указанному пути существует на диске; если файл пропал, полезная нагрузка сначала записывается обратно по сохранённому пути, чтобы последняя копия вложения никогда не терялась. Коммит по строкам, идемпотентность (повторный запуск обновляет 0 строк), `--dry-run` только отчитывается без записи; сначала — резервная копия БД.

Обслуживание долговременной памяти идёт через CLI веб-контейнера и PostgreSQL:

```bash
docker exec flai-web flask memory-report --user <login>
docker exec flai-web flask memory-profile --user <login> [--apply]
docker exec flai-web flask memory-eval --user <login> --dataset /app/data/q.jsonl
docker exec flai-web flask memory-migrate-slm --user <login> --sqlite /app/data/slm-readonly/memory.db --meta /app/data/slm-readonly/flai_fact_meta.db
```

### Оценка ядра запросов

`flask kernel-eval --dataset tests/data/kernel_eval.jsonl --mode kernel --matrix`
отвечает, насколько хорошо ядро классифицирует запросы. В наборе не меньше десяти
кейсов на каждый intent в двух языках (276 кейсов, 12 intent'ов); `--matrix`
печатает полную матрицу «ожидалось × предсказано», `--misses` называет каждое
неверное решение с его сообщением, `--out` пишет JSON-отчёт.

Два правила подсчёта намеренные. `schedule` считается выполненным через `none`:
инструменты планировщика живут в цикле чата, и ядро отображает этот intent в то же
действие — метка нужна только чтобы увести запрос от поиска и рассуждения. И
только кейсы `none` оценивают инструменты, потому что остальные intent'ы
обслуживает подсистема со своими инструментами.

Базовый замер 2026-12-04 на эталонном хосте: intent 0.953, tool exact 1.000,
0 ложных инструментов, навыки 0.975. Оставшиеся промахи — пограничные случаи
(рисунок, который мог бы быть SVG-документом; запрос, похожий на собственные файлы
пользователя). Набор **написан**, а не снят с реального трафика: это сеть
регрессий, и один кейс из настоящего разговора ценнее десяти придуманных.

## Сервер разработки

```bash
python wsgi.py                  # 0.0.0.0:5000, debug=True
gunicorn -c gunicorn_config.py wsgi:app   # production: 1 worker, 900s timeout
```

## Образы развёртывания

`.github/workflows/images.yml` собирает образы сервисов по релизному тегу `v*` или
вручную через `workflow_dispatch` и отправляет каждый в GHCR (`ghcr.io/barval/flai-*`)
и в зеркало Docker Hub (`docker.io/barval/flai-*`). В GitHub Container Registry он
входит по `GITHUB_TOKEN`, в Docker Hub — по секретам репозитория `DOCKERHUB_USERNAME`
и `DOCKERHUB_TOKEN`; в репозитории секреты не хранятся. Репозитории образов:
`flai-web`, `flai-sd-cpp` (`-cuda`/`-cpu`/`-vulkan`), `flai-ltxvideo`
(`-cuda`/`-cpu`), `flai-music` (`-cuda`/`-cpu`), `flai-wemm` (`-cuda`/`-cpu`),
`flai-voice-isolator` (`-cuda`/`-cpu`), `flai-stem-separator`, `flai-docling`,
`flai-code-interpreter`, `flai-kokoro`, `flai-piper`, `flai-memory-embed`,
`flai-netdiag` и `flai-llamaswap` (`-vulkan`), все с тегом `APP_VERSION`.
Compose-файлы задают образы через `FLAI_IMAGE_REGISTRY` (по умолчанию
`ghcr.io/barval`) и `FLAI_IMAGE_TAG` (по умолчанию `14.3`), сохраняя `build:` для
локальной сборки. `deploy.sh` по умолчанию
загружает готовые образы (при неудаче — зеркало Docker Hub, затем локальная сборка);
`--build` принудительно собирает все сервисы локально.

`.github/workflows/dockerhub-metadata.yml` запускается по релизным тегам и вручную:
он читает `.github/dockerhub-metadata.json` и обновляет в Docker Hub описание
репозитория, overview и категории, используя те же секреты
`DOCKERHUB_USERNAME` / `DOCKERHUB_TOKEN` (для обновления метаданных токену нужен
scope `repo:admin`).

## Документация

Документация уровня README ориентирована на пользователя и переводится. Документация уровня кода — только на английском. См. правило 6 в [../AGENTS.md](../AGENTS.md).

### Оглавление README

`scripts/update_toc.py` пересобирает оглавление в обоих README из их заголовков `##`. Запускайте его после переименования, добавления или удаления раздела.

Якоря подчиняются правилу GitHub/Gitea, которое легко нарушить вручную:

- удаляется всё, кроме букв, цифр, `_` и `-` — эмодзи оставляет после себя пробел, поэтому якорь начинается с дефиса;
- каждый оставшийся пробел превращается в один дефис, и пробелы не схлопываются: удалённый `&` в `Types of Requests & Search Mechanisms` оставляет два пробела, поэтому якорь — `-types-of-requests--search-mechanisms`, а не `-types-of-requests-search-mechanisms`;
- текст сначала приводится к нижнему регистру и не обрезается.

Написанные от руки якоря ломали это оглавление уже не раз. Никогда не набирайте якорь вручную: пересоберите оглавление, затем откройте отрендеренный README и убедитесь, что ссылка работает.
