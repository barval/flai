# Конфигурация

## Переменные окружения (.env)

**Обязательные:**
```bash
SECRET_KEY=your_secret_key_here      # Flask session secret
TIMEZONE=Europe/Moscow              # Your timezone
DATABASE_URL=postgresql://flai:flai_password@postgres:5432/flai  # PostgreSQL connection
```

**Режим бэкенда:**
```bash
LLAMACP_BACKEND=llama-swap    # 'llama-swap' (default, recommended) or 'llamacpp' (direct)
LLAMA_SWAP_URL=http://flai-llamaswap:8080  # llama-swap endpoint
VRAM_WAIT_TIMEOUT_S=120                     # Сколько секунд ждать занятую GPU (ensure_vram_for / очередь / видеогейт), прежде чем сообщить о недоступности
VRAM_CO_RESIDENCY=auto                      # 'auto' оставляет резидентные модели, если новая помещается рядом; 'off' выгружает всё (поведение до v12.8)
VRAM_HEADROOM_MB=1200                       # Сколько VRAM оставлять свободной под буферы префилла при решении о совместном размещении
VRAM_FIT_PERCENT=95                         # Какую долю карты может занять полная загрузка, чтобы считаться «помещается»
```

**URL сервисов:**
```bash
SD_WRAPPER_URL=http://flai-sd:7861          # sd-wrapper HTTP API (sd-cli wrapper)
WHISPER_API_URL=http://flai-whisper:9000/asr
PIPER_URL=http://flai-piper:8888/tts
QDRANT_URL=http://flai-qdrant:6333
QDRANT_API_KEY=your_qdrant_api_key
CAMERA_API_URL=http://flai-room-snapshot-api:5000
 LTX_VIDEO_WRAPPER_URL=http://flai-ltxvideo:7872  # LTX-Video video generation
 MEMORY_EMBED_URL=http://flai-memory-embed:8767    # сайдкар эмбеддингов памяти (включён по умолчанию; --without-slm отключает)
 ```

**Kokoro TTS (необязательный бэкенд):**
```bash
KOKORO_URL=http://flai-kokoro:8888/tts  # Эндпоинт Kokoro; по умолчанию используется Piper
KOKORO_TIMEOUT=60                       # Таймаут синтеза на стороне клиента (секунды)
KOKORO_WARMUP_G2P=1                     # Один фоновый русский синтез при старте контейнера; 0 — выключить
KOKORO_G2P_IDLE_TIMEOUT=300             # Секунды без русских запросов до завершения G2P-воркера RUAccent (~3,1 ГБ); 0 — никогда
KOKORO_WORKER_IDLE_TIMEOUT=600          # Секунды без любых TTS-запросов до завершения torch-воркера (~1,5 ГБ); следующая фраза загружает модель заново (~1,5 с); 0 — никогда
```

**Параметры изображений и видео по умолчанию:**
```bash
SD_CPP_DEFAULT_WIDTH=1024
SD_CPP_DEFAULT_HEIGHT=1024
SD_CPP_DEFAULT_CFG_SCALE=1.0    # 1.0 for flow-matching models (Z_image_turbo)
SD_CPP_DEFAULT_STEPS=10         # 10 for Z_image_turbo
SD_CPP_TIMEOUT=900              # 15 min for editing
MAX_IMAGE_SIZE=2048             # Уменьшение загруженных изображений до 2048px по длинной стороне
MAX_IMAGE_SIZE_MULTI=1024       # Длинная сторона каждого изображения, когда приложено несколько
MAX_CHAT_IMAGES=4               # Max images per chat message (also for deep analysis)
MAX_CHAT_AUDIO=4                # Max audio items per message (1 voice + 3 files, or 4 files)
MAX_IMAGE_SIZE_MB=15            # Max upload size of an attached image
MAX_DOCUMENT_SIZE_MB=50         # Max upload size of a document
MAX_VOICE_SIZE_MB=15            # Максимальный размер голосового сообщения
MAX_AUDIO_SIZE_MB=15            # Максимальный размер аудиофайла в чате
MAX_AUDIO_DURATION_SECONDS=1800 # Максимальная длительность аудио для распознавания (0 — без ограничения)
MAX_SOUNDTRACK_SIZE_MB=25       # Максимальный размер аудио-файла как саундтрека
MEDIA_STILL_MAX_SECONDS=300     # Предел для статичной картинки со звуком
MEDIA_MUX_TIMEOUT_S=300         # Бюджет ffmpeg на склейку одного клипа
LTX_VIDEO_TIMEOUT=10800         # Максимальное время генерации видео (сек)
OCR_TIME_BUDGET_S=1800          # Бюджет OCR сканированного PDF на документ (0 = без лимита)
INDEX_DAILY_LIMIT=100           # Документов в день на аккаунт для индексации (0 = без лимита)
OCR_DAILY_PAGES=100             # Страниц сканов в день на аккаунт через vision OCR (0 = без лимита)
DOCLING_ENABLED=false           # Структурный разбор PDF/DOCX через сайдкар Docling
DOCLING_URL=                    # Адрес сайдкара Docling (--with-docling поднимает его)
DOCLING_API_TOKEN=your_docling_token_here  # Bearer-токен, общий с flai-docling
DOCLING_TIMEOUT_S=300           # Одна конвертация, на стороне сайдкара
DOCLING_MAX_FILE_MB=100         # Наибольший файл, который принимает сайдкар
CODE_INTERPRETER_ENABLED=false  # Предлагать run_python в чате; включается --with-code-interpreter
CODE_INTERPRETER_URL=           # Адрес песочницы (--with-code-interpreter поднимает её)
CODE_INTERPRETER_API_TOKEN=your_code_interpreter_token_here  # Bearer-токен, общий с песочницей
CODE_INTERPRETER_TIMEOUT_S=60   # Предел времени одного запуска Python
CODE_INTERPRETER_DAILY_RUNS=100 # Запусков на аккаунт в день (0 = без лимита)
# Лимиты на стороне сайдкара (читает контейнер code-interpreter):
# CODE_INTERPRETER_MEMORY_MB=1024, CODE_INTERPRETER_MAX_FILES=10,
# CODE_INTERPRETER_MAX_FILE_MB=10, CODE_INTERPRETER_MAX_OUTPUT_MB=25
```

**Видеобэкенд:**
```bash
VIDEO_BACKEND=ltx               # ltx (быстро, до 10 с) | wan (качество, 5 с, только GPU)
# LTX-Video (flai-ltxvideo, PyTorch)
LTX_VIDEO_WRAPPER_URL=http://flai-ltxvideo:7872
LTX_VIDEO_MODEL=ltxv-2b-0.9.8-distilled
LTX_VIDEO_CPU_TIME_BUDGET_S=0   # только CPU; 0 = 85 % от LTX_VIDEO_TIMEOUT
# Wan 2.2 TI2V 5B (flai-sd, stable-diffusion.cpp)
WAN_VIDEO_URL=http://flai-sd:7861
WAN_VIDEO_MODEL=wan2.2-ti2v-5b-turbo-Q4_K_M.gguf
WAN_VIDEO_TIMEOUT=1800          # измерено 209 с на 832×480×121
WAN_VIDEO_STEPS=4               # Turbo-чекпойнт
WAN_VIDEO_CFG_SCALE=1.0
WAN_VIDEO_FLOW_SHIFT=3.0
WAN_VIDEO_ALLOW_CPU=0           # 1 = разрешить Wan на хосте только с CPU (очень медленно)
```

**Генерация музыки (сайдкар ACE-Step 1.5):**
```bash
MUSIC_URL=http://flai-music:8001  # пусто — модуль выключен (профиль with-music)
MUSIC_TIMEOUT_S=900               # первая песня после старта контейнера идёт ~170 с
MUSIC_MODEL=acestep-v15-turbo     # DiT 2B; XL 4B — отдельная загрузка
MUSIC_LM_MODEL=acestep-5Hz-lm-0.6B
MUSIC_DEFAULT_DURATION_S=30       # 3-5 секунд звука на строку текста
MUSIC_MAX_DURATION_S=600          # более длинный запрос отклоняется, а не обрезается
MUSIC_FORMAT=mp3                  # mp3 | wav | flac | opus | aac
```

**Выделение голоса (сайдкар Inworld Voice Isolator v1):**
```bash
VOICE_ISOLATION_URL=http://flai-voice-isolator:8002  # пусто — действие выключено (профили with-voice-* поднимают его)
VOICE_ISOLATION_ENABLED=1         # общий выключатель
VOICE_ISOLATION_TIMEOUT_S=7200    # один файл на стороне сайдкара; на CPU это 12-20x длительности записи
VOICE_ISOLATION_MAX_MB=100        # наибольший загружаемый файл
VOICE_ISOLATION_MAX_MINUTES=30    # жёсткий потолок сайдкара
VOICE_ISOLATION_ACTION_MAX_SECONDS=300  # наибольшая длительность для действия
VOICE_ISOLATION_VRAM_MB=0         # 0 — вывести из чанка рендера (измеренная таблица)
VOICE_ISOLATION_CHUNK_SECONDS=2   # поставляется 2 с (3200 МБ) — ниже 2 с хуже; 0 — 8 с чекпойнта (8500 МБ)
VOICE_ISOLATION_OVERLAP_SECONDS=0 # 0 — 2 с чекпойнта
VOICE_ISOLATION_FORMAT=mp3        # готовый файл: mp3 или wav
VOICE_ISOLATION_HEALTH_TTL_S=60   # сколько доверять ответу о доступности
VOICE_DIALOG_ENABLED=true         # эндпоинт и точки входа голосового диалога
VOICE_DIALOG_HISTORY_MESSAGES=6   # недавних реплик истории для совмещённого triage
VOICE_DIALOG_HISTORY_MSG_CHARS=400 # лимит символов на сообщение этой истории
VOICE_DIALOG_MAX_TOKENS=300       # предел длины голосового ответа
VOICE_DIALOG_MAX_SECONDS=30       # максимальная длительность записи голосового диалога
STEM_SEPARATION_URL=              # сайдкар Demucs; пусто — separate_stems выключен (--with-stems поднимает его)
STEM_SEPARATION_ENABLED=1         # главный переключатель
STEM_MAX_MINUTES=15               # самая длинная запись, которую принимает разделитель
STEM_SEPARATION_TIMEOUT_S=3600    # одно разделение на стороне сайдкара; на CPU ~1,5x длительности
SVG_TRACE_URL=                    # сайдкар Unlimited-SVG; пусто — image_to_svg выключен (--with-svg-trace поднимает его)
SVG_TRACE_ENABLED=1               # главный переключатель
SVG_TRACE_TIMEOUT_S=900           # одна трассировка изображения на стороне сайдкара
SVG_TRACE_MAX_TOKENS=12000        # предел токенов на один трассированный SVG
SVG_TRACE_DEADLINE_S=180         # предел времени на одну трассировку; фото здесь останавливается
SVG_TRACE_HEALTH_TTL_S=60         # сколько доверять ответу о доступности
SVG_TRACE_IDLE_TIMEOUT_S=1800     # останавливать контейнер после стольких секунд простоя (0 — никогда; холодный старт ~14 с)
WEMM_VIDEO_URL=                   # сайдкар WeMM-Video; пусто выключает понимание видео
WEMM_VIDEO_ENABLED=1              # главный переключатель
WEMM_VIDEO_TIMEOUT_S=900          # один анализ на стороне сайдкара
WEMM_VIDEO_MAX_SECONDS=120        # максимальная длительность клипа
WEMM_VIDEO_MAX_FRAMES=32          # потолок кадров (максимум 128)
WEMM_VIDEO_FPS=1                  # кадров в секунду выборки
WEMM_VIDEO_CONTEXT=32768          # окно контекста рантайма
WEMM_VIDEO_THREADS=0              # потоки CPU (0 = значение рантайма)
WEMM_VIDEO_VRAM_MB=7200           # бюджет на GPU-хосте (измеренный пик 7 171)
WEMM_VIDEO_HEALTH_TTL_S=60        # сколько доверять ответу о доступности
VIDEO_UNDERSTAND_MODE=auto        # auto | hybrid | wemm | off (auto: WeMM, только если карта держит обе модели)
VIDEO_WEMM_MIN_VRAM_MB=24576      # ниже этого размера карты auto берёт кадры + транскрипт Whisper
VIDEO_FRAMES_COUNT=8              # сколько кадров читает гибридный путь, по одному на сцену
VIDEO_UPLOAD_TARGET_MB=25         # клип тяжелее этого пережимается при загрузке
VIDEO_UPLOAD_MAX_WIDTH=768        # ... и клип шире этого тоже (совпадает с потолком кадров 768 px)
VIDEO_UPLOAD_MAX_SECONDS=1800     # более длинный клип хранится обрезанным до этой длины
VIDEO_TRANSCRIPT_MAX_SECONDS=900  # звук, отдаваемый Whisper (длинный фильм режется тут)
MAX_CHUNKED_UPLOAD_MB=2048        # клип, присылаемый частями по 8 МБ, может быть таким большим
```
Контейнер занимает около 7 ГБ RSS в пике (один восьмисекундный блок рендера), в compose ограничен
2 ядрами и 8 ГБ. В NVIDIA-стеке он собирается с CUDA, и задача выгружает модель чата перед
вызовом; установки только на CPU и на AMD/Intel оставляют CPU-образ. Перед распознаванием
очистка не выполняется: измерено, что расшифровку она не улучшает. Подробнее —
[VOICE-ru.md](VOICE-ru.md).

Лимиты на стороне контейнеров: `WAN_CLI_TIMEOUT` (1800 с на GPU, 7200 с на CPU),
`WAN_OFFLOAD_BELOW_VRAM_MB` (12000 — ниже этого порога энкодер umt5 стримится из RAM),
`SD_CLI_TIMEOUT` (генерация изображений).

**Настройки повторных попыток подключения к сервисам:**
```bash
SERVICE_RETRY_ATTEMPTS=5
SERVICE_RETRY_DELAY=2
```

**Безопасность сессий:**
```bash
# Set to true ONLY when deployed behind reverse proxy (nginx) with HTTPS enabled
HTTPS_ENABLED=false
# Session lifetime is fixed at 8 hours in code (app/config.py) — no env override.
```

**Глубокий анализ (RLM):**
```bash
RLM_ENABLED=true                # Enable the deep-analysis toggle
RLM_ACTOR_MODEL=reasoning       # Model used for the actor loop
RLM_MAX_STEPS=18                # Hard ceiling for the actor loop; per-host allowance is hardware-derived (24 GB+→18, 16 GB→12, 12 GB→10, 8 GB→8, CPU/<8 GB→6)
RLM_TASK_TIMEOUT=0              # Wall-clock deadline (seconds): 0 = auto from step budget (CPU ~3x), -1 disables
RLM_CODE_TIMEOUT=15             # Per python-snippet timeout in the sandbox (seconds)
RLM_OBS_TRUNC=4000              # Max chars of one tool observation fed back to the model
RLM_SUB_MAX_TOKENS=1024         # Max tokens of an llm() sub-model call
RLM_WEB_MAX_FETCHES=5           # Hard ceiling for web_fetch callbacks per analysis
RLM_MAX_CORPUS_CHARS=50000000   # Corpus size cap — aborts oversized analyses before they load (OOM guard)
```

**Веб-поиск и обход сайтов:**
```bash
SEARXNG_URL=http://flai-searxng:8080
SEARXNG_TIMEOUT=10
SEARXNG_MAX_RESULTS=7
SEARXNG_MAX_RESULTS_CHARS=5000
RAG_MAX_RESULTS_CHARS=5000
RAG_CHUNK_SIZE=500             # Символов на фрагмент
RAG_CHUNK_OVERLAP=50           # Перекрытие соседних фрагментов
RAG_CHUNK_STRATEGY=fixed       # fixed | recursive | structured
RAG_TOP_K=80                   # Потолок для релевантной половины; реальное число выводится из окна
RAG_CONTEXT_PERCENT=0          # 0 = автоматически: доля документов выводится из корпуса и окна
RAG_HYBRID_ENABLED=true        # Сливать плотный и полнотекстовый поиск через RRF (по умолчанию включено)
RAG_HYBRID_CANDIDATES=30       # Кандидатов от каждого поисковика до слияния
RAG_RRF_K=60                   # Константа RRF
RAG_RERANK_ENABLED=false       # Реранкинг верхних кандидатов кросс-энкодером (CPU, без VRAM)
RAG_RERANK_CANDIDATES=10       # Сколько верхних кандидатов переупорядочивает реранкер
RAG_RERANK_TIMEOUT=10          # Секунды до отказа от реранкинга с сохранением исходного порядка

# Граф знаний (см. docs/GRAPH-ru.md)
GRAPH_RAG_ENABLED=false        # Использовать граф в поиске; выключено по замерам, см. документ
GRAPH_AUTO_EXTRACT=auto        # auto = извлечение на хосте с GPU, выключено на хосте только с CPU; on | off
GRAPH_EXTRACT_MODEL=multimodal # Модель, выполняющая извлечение
GRAPH_HOPS=2                   # Глубина обхода от семени
GRAPH_MAX_SEEDS=8              # Семян на вопрос
GRAPH_MAX_EDGES=12             # Связей на вопрос
GRAPH_SHARE=0.15               # Потолок графовых фрагментов как доля бюджета доказательств (0 — нет)
GRAPH_SECTION_TOKENS=600       # Лимит токенов блока связей в промпте
GRAPH_MAX_NODES=1000           # Узлов, которые рисует вид
GRAPH_DOC_SIMILARITY=0.75      # Порог косинуса для связи в слое документов
GRAPH_DOC_NEIGHBOURS=8         # Соседей на документ в слое документов
TAVILY_ENABLED=true               # Необязательные личные ключи Tavily; без ключа используется локальный SearXNG
TAVILY_API_URL=https://api.tavily.com
TAVILY_TIMEOUT=20
TAVILY_USAGE_TIMEOUT=8
TAVILY_MAX_RESULTS=7
TAVILY_SEARCH_DEPTH=basic
TAVILY_ADMIN_CACHE_TTL=300     # Сколько секунд переиспользуется успешный ответ о квоте (вкладка «Пользователи» и попап профиля)
TAVILY_NEGATIVE_CACHE_TTL=60   # Сколько секунд помнится недоступность эндпоинта квоты перед повторной попыткой
CRAWL_ENABLED=false               # Sidecar Crawl4AI; включается флагом --with-crawler или этим параметром
CRAWL4AI_API_TOKEN=flai-crawler-token  # Токен compose; веб-приложение получает его как CRAWL_API_TOKEN
CRAWLER_URL=http://flai-crawler:11235
CRAWL_MAX_PAGES=50
CRAWL_MAX_DEPTH=3
CRAWL_TIMEOUT_S=300
CRAWL_PAGE_TIMEOUT_S=30
CRAWL_MAX_PAGE_CHARS=50000
CRAWL_MAX_TOTAL_CHARS=1000000
CRAWL_CONCURRENCY=2
CRAWLER_IDLE_TIMEOUT_S=1800        # останавливать контейнер после стольких секунд простоя (0 — никогда)
NET_TOOLS_ENABLED=false                  # Сайдкар сетевой диагностики; включается флагом --with-net-tools
NETDIAG_URL=http://flai-netdiag:8099
NETDIAG_API_TOKEN=your_netdiag_token_here  # Общий с контейнером; сами инструменты выдаются пользователю в Админ -> Пользователи
```

**Фоновые задачи:**
```bash
TASKS_ENABLED=1                 # Executor kill switch (0 stops picking up new tasks; running steps finish or abort on cancel flags)
TASK_QUIET_PERIOD_S=15          # Sliding quiet window: a task step is preempted when any chat request arrives after this many quiet seconds
TASK_TOTAL_BUDGET_S=86400       # Pure execution budget per task (seconds); on expiry the task finishes with a final summary
TASK_STEP_MAX_ATTEMPTS=3        # Попыток на шаг с учётом корректирующих проверок, затем шаг помечается failed
TASK_MAX_REVISIONS=8            # Принятых перезаписей плана на задачу; затем план окончателен
TASK_MAX_STEPS=40               # Жёсткий предел длины плана
TASK_REPLAN_EVERY_N=3           # Обычных успешных медиашагов между проверками плана (провалы/ответы проверяются всегда)
TASK_STEP_MAX_REPAIRS=3         # Редактирований после попыток генерации (локальные дефекты); затем остаётся лучший кандидат
TASK_CONTINUITY_ENABLED=1       # Лист визуальной непрерывности перед первым из 2+ генерируемых изображений (0 — выкл.)
TASK_CONTINUITY_MAX_CHARS=2000  # Бюджет листа в символах (стиль + облик объектов)
TASK_STEP_REDO_MAX=1            # Plan-review re-opens of a failed step (a verbatim repeated goal); 0 disables
TASK_POLL_INTERVAL_S=1          # Executor gate/cancel-flag polling interval
TASK_SUBTASK_POLL_CYCLES=10     # Cycles a task holds at one subtask before the liveness check
TASK_SUBTASK_ALIVE_UNKNOWN_MAX=3 # Cycles a failed liveness probe may hold a step before it is failed anyway
TASK_VRAM_WAIT_S=600            # How long one direct step waits for a busy GPU before it gives up
```

**Роутер:**
```bash
# Профиль глубины: сколько вызовов модели может потратить одна задача (min | norm | max).
# norm повторяет исторические бюджеты. Любой ключ TASK_* ниже всё равно важнее профиля.
DEPTH_LEVEL=norm
DEPTH_VERIFY=each            # каждый шаг | final (только последний) | off

# Внешние MCP-серверы (см. вкладку MCP в админ-панели).
MCP_ENABLED=0                # 1 = предлагать модели инструменты настроенных серверов
MCP_SERVERS=                 # JSON-массив: [{"name": "rooms", "url": "https://host/mcp", "token": "...", "allow": ["tool"], "user_scoped": false}]
MCP_TIMEOUT_S=10             # Таймаут одного запроса к MCP

ROUTER_CONTEXT_MESSAGES=6    # Recent chat messages fed to the router for context-aware classification
ROUTER_CONTEXT_MSG_CHARS=240 # Max chars of one message in the router's session-context digest
KERNEL_ENABLED=0             # 1 — одно JSON-решение (намерение, фраза, источники, инструменты) вместо классификации по маркерам
KERNEL_CONSTRAINED=1         # Просить у сервера ответ в виде JSON-объекта; 0 — только для бэкенда, отвергающего response_format
KERNEL_STRICT_SCHEMA=0       # Передавать ядру его JSON-схему вместо JSON-режима: интент вне списка физически не может быть выдан. На сид-наборе замерено нейтрально, поэтому по умолчанию выключено
WHISPER_GPU=false           # Whisper на GPU: запускайте --profile with-whisper-gpu (TTS — с --profile with-tts-*); модель занимает WHISPER_VRAM_MB видеопамяти
WHISPER_API_TIMEOUT=600     # Клиентский таймаут одной транскрипции (секунды)
WHISPER_VRAM_MB=3000        # Бюджет VRAM для CUDA-контекста ASR-контейнера
WHISPER_IDLE_TIMEOUT_S=1800 # останавливать контейнер после стольких секунд простоя (0 — никогда; первый запрос перезагружает модель)
CPU_REASONING_TTL=60          # Только CPU: секунды простоя до выгрузки модели рассуждений из RAM (не используется, если она помещается рядом с чат-моделью)
CPU_RAM_RESERVE_MB=4096       # Сколько RAM оставлять ОС, решая, помещаются ли обе модели
MEMORY_EXTRACT_QUIET_S=45    # Извлечение в память прерывается любым запросом чата/API и ждёт столько секунд тишины
SLM_AUTO_EXTRACT=auto        # 'auto' — извлекать в простое на любой платформе (GPU и CPU); 'off' — отключить
SLM_MIN_RECALL_SCORE=0.5     # Факты не из профиля ниже этого порога recall не внедряются
SLM_ADAPTIVE_RECALL=0        # экспериментальный адаптивный порог (0 = фиксированный SLM_MIN_RECALL_SCORE, по умолчанию)
SLM_ADAPTIVE_FLOOR=0.40      # absolute minimum score for a semantic recall
SLM_ADAPTIVE_RATIO=0.75      # keep facts within this share of the best candidate
SLM_ADAPTIVE_CONTRAST=0.05   # best candidate must beat the background median by this
SLM_ADAPTIVE_MAX_FACTS=3     # cap on non-profile facts injected per message
ROUTER_SLM_FACTS=2           # Long-term-memory facts added to the router context
```

**Очередь Redis:**
```bash
REDIS_RESULT_TTL=3600
QUEUE_MAX_WAIT_TIME=300
GPU_BUDGET_MINUTES_PER_DAY=0    # daily GPU minutes per account, media and isolation (0 disables)
```

**Отладка:**
```bash
DEBUG_API_ENABLED=false   # Set to 'true' only for development/testing
```

**Лимиты веб-чата и входа:**
```bash
WEB_SEND_RATE_LIMIT=30 per minute;600 per hour  # Бюджет сообщений веб-чата на логин (или IP)
LOGIN_RATE_LIMIT=5 per minute;30 per hour       # Бюджет POST /login на логин (или IP)
```
Оба лимита редактируются в **Админ-панель → Настройки → API**; сохранённое значение панели перекрывает значение по умолчанию из `.env`.

**Публичный API (/v1):**
```bash
API_RATE_LIMIT=120 per minute;5000 per hour  # Per-key-owner request budget for chat, embeddings, audio, media, files, RLM, sessions, tasks
API_MAX_CONCURRENT_WAITS=64                 # Max synchronous waiters before 429 with Retry-After
API_CORS_ORIGINS=                           # Comma-separated exact origins allowed to call /v1 from browser (empty = closed)
API_SYNC_MAX_WAIT=600                       # Seconds a sync/streaming request waits for its task (default 600)
```

**Хаб Моделей:**
```bash
MODEL_HUB_MAX_FILE_GB=40              # Max single GGUF file size to allow (GB)
MODEL_HUB_FREE_MARGIN_GB=4            # Required free disk margin for downloads (GB)
MODEL_HUB_SEARCH_LIMIT=20             # Max results per Hugging Face search
MODEL_HUB_TIMEOUT_S=3600              # Download timeout (seconds)
HUGGINGFACE_TOKEN=                    # Optional: for private/gated repos
```

## Переопределение из админ-панели

Почти любую переменную из списка выше можно задать в **Админ-панель → Настройки** — тогда она хранится
в базе. Приоритет: **база > `.env` > значение по умолчанию**. Значение, сохранённое в панели, важнее
переменной окружения; кнопка ↺ рядом с полем удаляет переопределение и возвращает значение из `.env`.

- Сохранённое значение применяется сразу, без перезапуска.
- Параметры сгруппированы (Поиск и обход, Документы и RAG, Задачи, Генерация музыки, Модели и контекст, Генерация медиа,
  Глубокий анализ, Голос, Память и история, API, Камеры, Служебное, Отладка), поиск фильтрует по
  названию и env-ключу.
- **У MCP своя вкладка**, а не группа в общем списке: там переключатель, таймаут запроса и таблица
  серверов (имя, URL, токен, разрешённые инструменты) с кнопкой **Проверить** на каждой строке, которая
  перечисляет инструменты сервера. Сохранённый токен в страницу не возвращается — пустое поле означает
  «оставить как есть». Три ключа сохраняются через тот же endpoint настроек, поэтому приоритет у них
  такой же (`база > .env > по умолчанию`), а изменения MCP применяются сразу.
- Параметры политики VRAM/RAM тоже в панели (`VRAM_CO_RESIDENCY`, `VRAM_HEADROOM_MB`, `VRAM_FIT_PERCENT`, `RAM_RESERVE_MB`,
  `CPU_RAM_RESERVE_MB`, `CPU_REASONING_TTL`, `LTX_VIDEO_VRAM_MB`) — как и бюджеты CPU-видео
  (`LTX_VIDEO_CPU_TIME_BUDGET_S`, `WAN_VIDEO_CPU_TIME_BUDGET_S`). Их читают через `app.config`, поэтому
  сохранённое значение доходит до кода, который им пользуется.
- Профиль глубины (`DEPTH_LEVEL`, `DEPTH_VERIFY`) — в группе «Задачи»; он читается при старте, поэтому
  в панели так и написано: «применяется после перезапуска».
- Секреты (`QDRANT_API_KEY`, `HUGGINGFACE_TOKEN`, `CRAWL_API_TOKEN`) никогда не возвращаются в браузер:
  показывается только маска, а пустое поле означает «не менять».
- Каждое изменение пишется в `settings_audit` (кто, когда, было → стало; секреты скрыты) и чистится
  через 45 дней. Обе таблицы входят в полную резервную копию.
- `SECRET_KEY`, `DATABASE_URL`, `REDIS_URL`, пути к папкам, `HTTPS_ENABLED`, `FLAI_PLATFORM` и
  отладочные `DEBUG_JS` / `DEBUG_TRANSLATIONS` остаются только в `.env`: они нужны до подключения к базе
  или определяют поведение процесса. Это же относится к `MODELS_DIR`, `LTX_MODELS_DIR`,
  `LLAMA_SWAP_CONFIG_DIR`, `LLAMA_SWAP_CONFIG_FILE`, `LLAMA_SWAP_START_PORT`, `LOG_LEVEL`, `LOG_FORMAT`,
  лимитам памяти контейнеров (`LTX_VIDEO_RAM_LIMIT_MB`, `WAN_VIDEO_RAM_LIMIT_MB`) и
  `WAN_OFFLOAD_BELOW_VRAM_MB` (его читает контейнер sd, а не веб-приложение).
  `tests/test_settings_coverage.py` падает, если параметр читается из окружения, но не указан ни в
  панели, ни в этом bootstrap-наборе.

## Скрипт развёртывания и сохранённые переопределения

`deploy.sh` (и его русский близнец `deploy-ru.sh`) по-прежнему правит `.env`: флаги
`--with-search`, `--with-crawler`, `--with-slm` (включён по умолчанию; `--without-slm` отключает) и выбор голосового движка комментируют или
раскомментируют `SEARXNG_URL`, `CRAWL_ENABLED`, `MEMORY_EMBED_URL`, `KOKORO_URL` и `PIPER_URL`.
`--with-crawler` также добавляет `CRAWL_ENABLED=true` и общий `CRAWL4AI_API_TOKEN`, если
в старом `.env` этих ключей не было. На существующем `.env` `--strict-stack` делает
обратное дополняющему поведению по умолчанию: необязательные сервисы, которые это
развёртывание не запрашивает, выключаются, а не сохраняются. Без `--strict-stack`
обновление также восстанавливает прежние профили необязательных сервисов из
`.flai-deploy-state` и активных ключей `.env`, поэтому запуск без флагов не
останавливает Docling, интерпретатор кода, музыку, стемы, трассировку SVG, понимание
видео и другие настроенные сайдкары.

Эти пять ключей редактируются в админ-панели, а база важнее `.env`, поэтому скрипт сначала
спрашивает базу (контейнер `flai-postgres`, таблица `settings`):

- ключ без сохранённого переопределения записывается в `.env` как раньше;
- ключ, сохранённый в панели, не трогается, а скрипт предупреждает, что им владеет панель —
  менять его нужно в **Админ-панель → Настройки**, а не в `.env`.

На свежей установке базы ещё нет, поэтому флаги работают ровно как прежде.
На существующей установке мажорное обновление PostgreSQL (например, 18 → 19) мигрирует
автоматически до пересборки стека: скрипт снимает дамп базы, архивирует старый том, заменяет
его чистым, запускает новый PostgreSQL и восстанавливает дамп. Обе копии остаются в `backups/`
(`pre-pg-migration_<timestamp>.sql` и `postgres_data_pg<major>_<timestamp>.tar.gz`); понижение
версии или остановленная база с ожидающими данными останавливают обновление с понятной ошибкой.
Bootstrap-ключи (`SECRET_KEY`, `DATABASE_URL`, `UPLOAD_FOLDER`, `DOCUMENTS_FOLDER`,
`BRANDING_FOLDER`, `WEB_PUSH_VAPID_FILE`, `HTTPS_ENABLED`, `FLAI_PLATFORM`, `DEBUG_JS`, `DEBUG_TRANSLATIONS`) в базе не
хранятся, а `REDIS_URL` передаёт Docker Compose.

Чтобы вернуть ключ в `.env`, нажмите ↺ рядом с его полем.

## Доступ по домену и HTTPS (reverse proxy)

По умолчанию веб-интерфейс доступен по адресу `http://<server-ip>:5000` — веб-сервис публикует порт `5000` (`"5000:5000"` в `docker-compose.gpu.yml` / `docker-compose.cpu.yml`), и Gunicorn слушает `0.0.0.0:5000`.

Чтобы разместить ПЛИИ под собственным доменом, поставьте перед ним reverse proxy (nginx, Caddy, Traefik). Приложение доверяет прокси-заголовкам (`ProxyFix`: `X-Forwarded-Proto`, `X-Forwarded-Host`, `X-Forwarded-For`), поэтому редиректы и `url_for` автоматически подхватят ваш домен и схему HTTPS.

**Шаг 1.** (опционально) Закройте прямой доступ к порту 5000: в `docker-compose.gpu.yml` / `docker-compose.cpu.yml` замените `"5000:5000"` на `"127.0.0.1:5000:5000"` и перезапустите командой `docker compose -f docker-compose.gpu.yml up -d flai-web`.

**Шаг 2.** В `.env`:
```bash
# Set to 'true' ONLY behind an HTTPS reverse proxy (nginx) — enables the Secure flag for session cookies
HTTPS_ENABLED=true
```

**Шаг 3.** Пример конфигурации nginx (`/etc/nginx/sites-available/flai`):
```nginx
server {
    listen 80;
    server_name flai.example.com;

    # Must be >= MAX_CONTENT_LENGTH_MB from .env (default 256 MB)
    client_max_body_size 300m;

    location / {
        proxy_pass http://127.0.0.1:5000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;      # required for SSE response streaming
        proxy_read_timeout 900s;  # >= gunicorn timeout (900s)
    }
}
```
```bash
sudo ln -s /etc/nginx/sites-available/flai /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
# HTTPS:
sudo certbot --nginx -d flai.example.com
```

**Шаг 4.** Либо то же самое на **Caddy** (`Caddyfile`) — сертификаты выпускаются автоматически:
```
flai.example.com {
    reverse_proxy 127.0.0.1:5000
}
```

Теперь вы можете открыть `https://flai.example.com`.

## Конфигурация Docker

**Настройки Gunicorn (gunicorn_config.py):**

Конфигурация загружается из `gunicorn_config.py`, а не из аргументов командной строки.

| Параметр | Значение | Причина |
|---------|-------|--------|
| workers | 1 | Единственный воркер gunicorn — устраняет гонку за `_gpu_lock` (`threading.Lock` действует только внутри процесса) |
| worker_class | gevent | Асинхронный воркер, оптимизированный для I/O и параллельных соединений |
| timeout | 900s | Запас для длительных операций (редактирование изображений до 15 минут) |
| graceful_timeout | 30s | Плавное завершение воркеров |
| keepalive | 5s | Переиспользование соединений для проверок здоровья |

## Профили Docker Compose

```bash
# Start all services (multimodal + images + voice + RAG + video + long-term memory + web search)
docker compose -f docker-compose.gpu.yml --profile with-image-gen --profile with-voice-piper --profile with-rag --profile with-video --profile with-slm --profile with-search --profile with-music up -d

# Chat + voice only (Piper backend; use with-voice-kokoro for Kokoro)
docker compose -f docker-compose.gpu.yml --profile with-voice-piper up -d

# Video generation
docker compose -f docker-compose.gpu.yml --profile with-video up -d

# Сайдкар эмбеддингов долговременной памяти (хранилище в PostgreSQL включено всегда)
docker compose -f docker-compose.gpu.yml --profile with-slm up -d

# Сетевая диагностика (dig, whois, ping, mtr, nmap, iperf3); затем выдайте инструменты пользователю
docker compose -f docker-compose.gpu.yml --profile with-net-tools up -d

# Chat only (no images, no voice, no video)
docker compose -f docker-compose.gpu.yml up -d

# Stop all services
docker compose -f docker-compose.gpu.yml down --remove-orphans

# View logs
docker compose -f docker-compose.gpu.yml logs -f web
```

---
