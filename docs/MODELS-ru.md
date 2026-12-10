# Модели: загрузка и настройка

## Загрузка GGUF-моделей

Стартовая конфигурация поставляется без файлов моделей. Разместите их в каталоге моделей перед первым запуском.

### LLM-модели (мультимодальная, рассуждения, эмбеддинг)

```bash
mkdir -p services/llamacpp/models

# Multimodal model (chat/router/vision, always resident) — must be in subdirectory with mmproj
mkdir -p services/llamacpp/models/Qwen3VL-8B-Instruct-Q4_K_M
wget -O services/llamacpp/models/Qwen3VL-8B-Instruct-Q4_K_M/Qwen3VL-8B-Instruct-Q4_K_M.gguf \
  "https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct-GGUF/resolve/main/Qwen3VL-8B-Instruct-Q4_K_M.gguf"
wget -O services/llamacpp/models/Qwen3VL-8B-Instruct-Q4_K_M/mmproj-F16.gguf \
  "https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct-GGUF/resolve/main/mmproj-Qwen3VL-8B-Instruct-F16.gguf"

# Универсальная модель по умолчанию для 16 ГБ (обе части + проектор)
mkdir -p services/llamacpp/models/Qwen4-35B-A3B-UD-IQ2_XS
for f in Qwen4-35B-A3B-UD-IQ2_XS-00001-of-00002.gguf Qwen4-35B-A3B-UD-IQ2_XS-00002-of-00002.gguf; do
  wget -O "services/llamacpp/models/Qwen4-35B-A3B-UD-IQ2_XS/$f" \
    "https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/resolve/main/UD-IQ2_XS/$f"
done
wget -O services/llamacpp/models/Qwen4-35B-A3B-UD-IQ2_XS/mmproj-Qwen4-35B-A3B-UD-IQ2_XS-F16.gguf \
  "https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/resolve/main/mmproj-F16.gguf"

# Embedding model (RAG)
wget -O services/llamacpp/models/bge-m3-Q8_0.gguf \
  "https://huggingface.co/gpustack/bge-m3-GGUF/resolve/main/bge-m3-Q8_0.gguf"
```

### Модели генерации изображений (Z_image_turbo)

```bash
mkdir -p services/sd_cpp/models/{diffusion_models,vae,text_encoders}

# Diffusion model
wget -O services/sd_cpp/models/diffusion_models/z_image_turbo-Q8_0.gguf \
  "https://huggingface.co/leejet/Z-Image-Turbo-GGUF/resolve/main/z_image_turbo-Q8_0.gguf"

# VAE
wget -O services/sd_cpp/models/vae/ae.safetensors \
  "https://huggingface.co/Comfy-Org/z_image_turbo/resolve/main/split_files/vae/ae.safetensors"

# LLM text encoder (for SD, separate copy with Q4_K_M quantization)
wget -O services/sd_cpp/models/text_encoders/Qwen3-4B-Instruct-2507-Q4_K_M.gguf \
  "https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF/resolve/main/Qwen3-4B-Instruct-2507-Q4_K_M.gguf"
```

### Модели редактирования изображений (Flux.2 Klein 4B)

```bash
# Diffusion model for editing
wget -O services/sd_cpp/models/diffusion_models/flux-2-klein-4b-Q8_0.gguf \
  "https://huggingface.co/leejet/FLUX.2-klein-4B-GGUF/resolve/main/flux-2-klein-4b-Q8_0.gguf"

# VAE for editing
wget -O services/sd_cpp/models/vae/flux2_ae.safetensors \
  "https://huggingface.co/Comfy-Org/flux2-dev/resolve/main/split_files/vae/flux2-vae.safetensors"
```

> **Примечание**: Начиная с v10.0 отдельной чат-модели нет. Единственная копия Qwen3-4B в проекте — текстовый кодировщик SD (`Qwen3-4B-Instruct-2507-Q4_K_M.gguf` в `services/sd_cpp/models/text_encoders/`), необходимый stable-diffusion.cpp для генерации и редактирования изображений.

> ⚠️ **Важно**: Мультимодальные модели **обязательно** должны размещаться в поддиректории с именем модели, а файл `mmproj-*.gguf` — внутри неё. Роутер llama.cpp автоматически обнаружит и загрузит проектор.

### Модели генерации видео

Доступны два бэкенда; `VIDEO_BACKEND` выбирает один, а deploy-скрипт
(`--with-video` / `--with-video-wan`) скачивает соответствующие файлы.

**LTX-Video 2B (по умолчанию, `--with-video`):**

```bash
# Create models directory
mkdir -p services/ltx_video/models

# Diffusion transformer + VAE checkpoint
wget -O services/ltx_video/models/ltxv-2b-0.9.8-distilled.safetensors \
  "https://huggingface.co/Lightricks/LTX-Video/resolve/main/ltxv-2b-0.9.8-distilled.safetensors"

# T5 text encoder (run the download script)
bash services/ltx_video/download-t5-encoder.sh
```

**Wan 2.2 TI2V 5B Turbo (вариант качества, `--with-video-wan`):** файлы лежат в каталогах
моделей stable-diffusion.cpp, рядом с моделями изображений:

```bash
SD=services/sd_cpp/models
mkdir -p "$SD/diffusion_models" "$SD/vae" "$SD/text_encoders"

wget -O "$SD/diffusion_models/wan2.2-ti2v-5b-turbo-Q4_K_M.gguf" \
  "https://huggingface.co/hum-ma/Wan2.2-TI2V-5B-Turbo-GGUF/resolve/main/Wan2_2-TI2V-5B-Turbo-Q4_K_M.gguf"

wget -O "$SD/vae/Wan2.2_VAE.safetensors" \
  "https://huggingface.co/QuantStack/Wan2.2-TI2V-5B-GGUF/resolve/main/VAE/Wan2.2_VAE.safetensors"

wget -O "$SD/text_encoders/umt5-xxl-encoder-Q8_0.gguf" \
  "https://huggingface.co/city96/umt5-xxl-encoder-gguf/resolve/main/umt5-xxl-encoder-Q8_0.gguf"
```

## Режимы работы и модель для каждого тарифа

В FLAI два режима работы, и режим определяет, сколько LLM-записей держит llama-swap:

- **Одномодельный (по умолчанию там, где помещается)** — одна универсальная модель отвечает за чат,
  зрение, роутинг и рассуждения. Свопа нет, поэтому ответ не ждёт перезагрузки 11.7 ГБ.
- **Двухмодельный** — историческая пара: малая мультимодальная модель для роутера и зрения и большая
  рассуждающая, загружаемая по требованию.

Переключатель находится в **Админка → Модели → Универсальная модель**: выберите модель, чтобы войти
в одномодельный режим, или «Две модели (мультимодальная + рассуждающая)», чтобы выйти. Больше ничего
менять не нужно — ни флага развёртывания, ни второго compose-файла, ни перезапуска. В списке только модели, которые и рассуждают, и имеют рядом проектор зрения (`mmproj`).
Проектор — это и есть мультимодальность в llama.cpp, а фаза размышления в chat-шаблоне отличает
рассуждающую модель от чат-модели: замерено на Qwen3-VL-8B — проектор есть, фазы размышления нет,
поэтому она не предлагается.

Свежая установка выбирает режим по своему железу, а `deploy.sh` скачивает ровно эту модель и проектор:

| Железо | Режим | Модель | Файл проектора | Замерено |
|---|---|---|---|---|
| 24+ ГБ VRAM | один | Qwen3.6-35B-A3B-UD-Q4_K_M | `mmproj-Qwen3.6-35B-A3B-UD-Q4_K_M-F16.gguf` | ~21 ГБ весов |
| 16 ГБ VRAM | один | Qwen3.6-35B-A3B-UD-Q2_K_XL | `mmproj-Qwen3.6-35B-A3B-UD-Q2_K_XL-F16.gguf` | 11,7 ГБ весов на карте, 65 535 токенов, 117 т/с |
| 12 ГБ VRAM | один | gemma-4-26B-A4B-it-UD-Q2_K_XL | `mmproj-gemma-4-26B-A4B-it-UD-Q2_K_XL-F16.gguf` | 11 124 МиБ при ctx 4k, 108–120 t/s |
| 8 ГБ VRAM | пара | Qwen3VL-4B + Qwen3.6-35B-A3B Q2 | — | 72.6 t/s (малая) / 31 t/s (единая) |
| CPU, 16+ ГБ RAM | один | Qwen3.6-35B-A3B-UD-Q2_K_XL | `mmproj-Qwen3.6-35B-A3B-UD-Q2_K_XL-F16.gguf` | 17.6 t/s, 11.3 ГБ RAM |
| CPU, меньше 16 ГБ RAM | пара | Qwen3VL-4B + gpt-oss-20b-mxfp4 | — | 15.4 t/s (рассуждающая) |

С v13.8 сид уровня 16 ГБ — Qwen3.6 Q2_K_XL: трансформер на 11,7 ГБ остаётся на карте, а окно
достигает 65 535 токенов. Qwen4 IQ2_XS остаётся доступным выбором — замерено 122 т/с со встроенной
MTP-головой, — но его таблица n-gram на 11,5 ГБ живёт в RAM, и посадка на 16 ГБ ограничивает окно
примерно 32K.

Имя файла проектора должно содержать имя самой модели — `mmproj-<модель>-F16.gguf` — либо он должен
лежать один в подкаталоге модели как `<модель>/mmproj-F16.gguf`. Проектор в общем плоском каталоге
сопоставляется только по имени: иначе кодер одной модели молча привязался бы к другой.

**Model Hub скачивает проектор вместе с моделью.** Мультимодальный GGUF-репозиторий хранит кодер зрения отдельным файлом; хаб берёт лучший доступный (F16, затем BF16) и сохраняет его как `mmproj-<модель>-F16.gguf`, поэтому проекторы нескольких моделей могут лежать в одном каталоге. У модели, скачанной до этого правила, проектора нет, и в списке универсальных она не появится, пока файл не положат рядом.

Панель предлагает и альтернативы: Qwen3-VL 8B/32B, Qwen3.8-27B, gemma-4. Замеренная скорость на карте
16 ГБ: Qwen3.6-35B-A3B 105–119 t/s, gemma-4-26B-A4B 108–120 t/s, Qwen3.8-27B (плотная) 32 t/s.
На CPU плотная 27B падает до 2.8 t/s и непригодна.

Флаг `--two-models` сохраняет пару при свежей установке даже там, где одна модель поместилась бы.
Обновлённая установка остаётся в том режиме, в котором была: строка universal создаётся пустой.

## Модели, лицензии и размеры


### LLM-модели (llama.cpp)

| Модель | Назначение | Лицензия | Примерный размер |
|--------|-----------|---------|--------------|
| **`Qwen3.6-35B-A3B-UD-Q2_K_XL.gguf`** | Рассуждения (все уровни) | [Лицензия Qwen](https://huggingface.co/unsloth/Qwen3.6-35B-A3B-GGUF) | ~12 ГБ |
| **`Qwen3VL-8B-Instruct-Q4_K_M`** | Мультимодальность — чат/роутер/vision | [Лицензия Qwen](https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct-GGUF) | ~5,5 ГБ + `mmproj` ~1,1 ГБ |
| **`bge-reranker-v2-m3-Q4_K_M.gguf`** | Реранкер (опционально, CPU) | [Лицензия MIT](https://huggingface.co/BAAI/bge-reranker-v2-m3) | ~0,42 ГБ |
| **`bge-m3-Q8_0`** | Эмбеддинги (RAG) | [Лицензия MIT](https://huggingface.co/gpustack/bge-m3-GGUF) | ~0,6 ГБ |


### Qwen4 и его таблица Engram

У Qwen4-35B-A3B есть **поуровневая таблица n-грамм** (`per_layer_token_embd.weight`,
128 × 160 003 584 значений) — это второй GGUF-файл модели, 11,5 ГБ в IQ4_NL, то есть
почти столько же, сколько веса трансформера. Это таблица эмбеддингов, а не слои, и её
место — в RAM: основной файл остаётся на карте, на CPU уходит только таблица.

```bash
llama-server -m Qwen4-35B-A3B-UD-IQ2_XS-00001-of-00002.gguf \
    -ngl 999 -fa on --jinja -c 24576 -ctk q4_0 -ctv q4_0 \
    -ot per_layer_token_embd=CPU
```

Измерено на RTX 5060 Ti 16 ГБ: **13 123 МБ VRAM** (трансформер) и 11,5 ГБ таблицы в RAM,
**1 935 т/с промпта и 122,0 т/с генерации** — последняя цифра требует встроенной MTP-головы Qwen4, которую llama.cpp включает флагом `--spec-type draft-mtp` и которая не даёт заметного прироста VRAM. Без этого переопределения оба файла конкурируют
за карту, и llama.cpp выносит на CPU слои трансформера — это более медленный вариант. Поэтому, выбрав Qwen4 на уровне 16 ГБ, закладывайте **24 ГБ системной RAM**: карта держит трансформер, а таблица живёт рядом с ОС и остальными сервисами.

`--ple <table.gguf>` грузит таблицу из любого пути и позволяет менять её точность
независимо от кванта (BF16 без потерь, Q8_0, Q5_1, IQ4_NL); второй файл кванта тогда
может отсутствовать. Нужна сборка llama.cpp с поддержкой Qwen4: `qwen4exp` есть уже в
b12407, но токенизатора там нет, поэтому требуется b12973 или новее. `--lazy-mode`
читает таблицу по требованию — путь для выгрузки на SSD.

Реранкер необязателен: ~0,42 ГБ на диске, резидентный CPU-llama-server держит около **0,9 ГБ RAM**
(измеренный RSS). В видеопамять он не выгружается и слот GPU-очереди не занимает.

**Выбор модели реранкера.** Это такой же модуль, как остальные: Админ-панель → «Модели» → «Реранкер»
показывает GGUF-файлы с типом `reranker` (тип определяется по имени и архитектуре самой модели, поэтому
переименованный файл всё равно попадает в карточку), выводит метаданные из заголовка GGUF и сохраняет
выбор вместе с `RAG_RERANK_ENABLED` / `RAG_RERANK_CANDIDATES` / `RAG_RERANK_TIMEOUT`. Файл попадает в
группу `cpu_only` llama-swap под неизменным именем `reranker`; это должен быть кросс-энкодер, собранный
с `--reranking`. Если файл не выбран, используется прежний путь
`/models/bge-reranker-v2-m3-Q4_K_M.gguf`, поэтому существующая установка продолжает работать.

### Модели генерации изображений (stable-diffusion.cpp)

| Модель | Назначение | Лицензия | Примерный размер |
|--------|-----------|---------|--------------|
| **Z-Image-Turbo** (`z_image_turbo-Q8_0`) | Генерация изображений | [Apache 2.0](https://huggingface.co/leejet/Z-Image-Turbo-GGUF) | ~6,5 ГБ |
| **`ae.safetensors`** (VAE) | Вариационный автоэнкодер для Z-Image | [Apache 2.0](https://huggingface.co/Comfy-Org/z_image_turbo) | ~0,3 ГБ |
| **`Qwen3-4B-Instruct-2507-Q4_K_M.gguf`** | Текстовый кодировщик для Z-Image | [Лицензия Qwen](https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF) | ~2 ГБ |

### Модели редактирования изображений (stable-diffusion.cpp)

| Модель | Назначение | Лицензия | Примерный размер |
|--------|------------|----------|-----------------|
| **Flux.2 Klein 4B** (`flux-2-klein-4b-Q8_0`) | Редактирование изображений (смена цветов, удаление объектов, стилизация) | [Apache 2.0](https://huggingface.co/leejet/FLUX.2-klein-4B-GGUF) | ~5 ГБ |
| **`flux2_ae.safetensors`** | VAE для редактирования Flux.2 | [Лицензия Flux](https://huggingface.co/Comfy-Org/flux2-dev) | ~0,3 ГБ |

### Модели генерации видео

| Модель | Назначение | Лицензия | Примерный размер |
|--------|-----------|---------|--------------|
| **`ltxv-2b-0.9.8-distilled.safetensors`** | Диффузионный трансформер LTX-Video 2B + VAE | [Лицензия LTX-Video](https://huggingface.co/Lightricks/LTX-Video) | ~5,9 ГБ |
| **PixArt T5-XXL** (`text_encoder`) | Текстовый кодировщик T5 для LTX-Video | [Лицензия PixArt](https://huggingface.co/PixArt-alpha/PixArt-XL-2-1024-MS) | ~18 ГБ (диск, float32) |
| **wan2.2-ti2v-5b-turbo-Q4_K_M.gguf** | Диффузионный трансформер Wan 2.2 TI2V 5B Turbo | [Apache-2.0](https://huggingface.co/hum-ma/Wan2.2-TI2V-5B-Turbo-GGUF) | ~3,4 ГБ |
| **Wan2.2_VAE.safetensors** | VAE Wan 2.2 | [Apache-2.0](https://huggingface.co/QuantStack/Wan2.2-TI2V-5B-GGUF) | ~1,4 ГБ |
| **umt5-xxl-encoder-Q8_0.gguf** | Текстовый кодировщик Wan | [Apache-2.0](https://huggingface.co/city96/umt5-xxl-encoder-gguf) | ~6 ГБ |

### Модели долговременной памяти

| Модель | Назначение | Лицензия | Примерный размер |
|--------|------------|----------|-----------------|
| **`nomic-embed-text-v1.5`** | Эмбеддинги текста для SLM | [Apache 2.0](https://huggingface.co/nomic-ai/nomic-embed-text-v1.5) | ~500 МБ |

### Морфологический анализ

| Пакет | Назначение | Лицензия |
|-------|-----------|---------|
| **`pymorphy3`** | Морфологический анализ русского языка для распознавания названий комнат камер (генерация падежных форм) | [Лицензия MIT](https://github.com/kmike/pymorphy3) |

### Голосовые модели

| Модель | Назначение | Лицензия | Примерный размер |
|--------|------------|----------|-----------------|
| **`en_US-ryan-medium`** | Английский TTS (мужской) | [BSD-3-Clause (Piper)](https://huggingface.co/rhasspy/piper-voices) | ~63 МБ |
| **`en_US-ljspeech-medium`** | Английский TTS (женский) | [BSD-3-Clause (Piper)](https://huggingface.co/rhasspy/piper-voices) | ~63 МБ |
| **`ru_RU-dmitri-medium`** | Русский TTS (мужской) | [BSD-3-Clause (Piper)](https://huggingface.co/rhasspy/piper-voices) | ~63 МБ |
| **`ru_RU-irina-medium`** | Русский TTS (женский) | [BSD-3-Clause (Piper)](https://huggingface.co/rhasspy/piper-voices) | ~63 МБ |
| **`Whisper medium`** | Распознавание речи | [MIT (OpenAI)](https://github.com/openai/whisper) | ~1,5 ГБ |

### Общий размер загружаемых данных (приблизительно)

| Конфигурация | Примерный объём |
|--------------|-----------------|
| Минимальный (`Qwen3VL-4B` + `Qwen3.6-35B-A3B` + `bge-m3`, уровень 8 ГБ) | ~16 ГБ |
| Только CPU (`Qwen3VL-4B` + `gpt-oss-20b-mxfp4` + `bge-m3`) | ~15 ГБ |
| Полный LLM-стек (`Qwen3VL-8B` + `Qwen3.6-35B-A3B` + `bge-m3`) | ~20 ГБ |
| + Генерация изображений | ~29 ГБ |
| + Редактирование изображений | ~32 ГБ |
| + Голос (TTS + Whisper) | ~35 ГБ |
| + Генерация видео (LTX-Video + T5-кодировщик) | ~59 ГБ *(T5-кодировщик ~18 ГБ на диске в float32)* |
| Генерация видео переключена на Wan 2.2 5B | ~41 ГБ *(без 18 ГБ T5-кодировщика; Wan добавляет ~11 ГБ)* |
| + Долговременная память (модель эмбеддингов SLM) | ~59,5 ГБ *(SLM добавляет ~500 МБ)* |

> **Примечание**: После загрузки моделей ПЛИИ работает полностью офлайн. Внешние скрипты и модули не загружаются во время работы.

---

### Unlimited-SVG (необязательный трассировщик изображений)

`baidu/Unlimited-SVG` (MIT) перерисовывает растровое изображение в редактируемый SVG,
сохраняя текст элементами `<text>`. FLAI запускает GGUF-сборку llama.cpp в необязательном
CPU-сайдкаре `with-svg-trace`:

| Файл | Размер |
|---|---|
| `Unlimited-SVG-Q8_0.gguf` | 3,13 ГБ |
| `mmproj-Unlimited-SVG-F16.gguf` | 0,83 ГБ |

```bash
mkdir -p services/llamacpp/models/unlimited-svg
huggingface-cli download markldn/Unlimited-SVG-GGUF Unlimited-SVG-Q8_0.gguf \
  --local-dir services/llamacpp/models/unlimited-svg
huggingface-cli download markldn/Unlimited-SVG-GGUF mmproj-Unlimited-SVG-F16.gguf \
  --local-dir services/llamacpp/models/unlimited-svg
```

Каталог git-ignored. `./deploy.sh --with-svg-trace` поднимает сайдкар и пишет
`SVG_TRACE_URL`; инструмент предлагается только пока отвечает его `/health`. Подробности →
[SVG_TRACE-ru.md](SVG_TRACE-ru.md).

### WeMM-Video (необязательное понимание видео)

`tencent/WeMM-Video-2B-GGUF` (Apache-2.0) смотрит клип и отвечает текстом. FLAI
запускает её в необязательном сайдкаре `with-video-understand`:

| Файл | Размер |
|---|---|
| `language.gguf` | 2,4 ГБ |
| `audio.gguf` | 2,0 ГБ |
| `mmproj.gguf` | 0,64 ГБ |

```bash
mkdir -p services/llamacpp/models/wemm
hf download tencent/WeMM-Video-2B-GGUF --local-dir services/llamacpp/models/wemm
```

Каталог git-ignored. `./deploy-ru.sh --with-video-understand [--download-models]`
поднимает сайдкар и пишет `WEMM_VIDEO_URL`. Подробности →
[VIDEO_UNDERSTANDING-ru.md](VIDEO_UNDERSTANDING-ru.md).

## Настройка моделей в админ-панели

### Структура GGUF-моделей

llama.cpp работает в **режиме роутера** (`--models-dir`), динамически загружая модели из общего каталога:

```
services/llamacpp/models/
├── Qwen3.6-35B-A3B-UD-Q2_K_XL.gguf             # Reasoning (all tiers)
├── bge-m3-Q8_0.gguf                            # Embedding
├── Qwen3VL-8B-Instruct-Q4_K_M/                 # Multimodal (subdirectory!) — chat/router/vision
│   ├── Qwen3VL-8B-Instruct-Q4_K_M.gguf
│   └── mmproj-F16.gguf                         # Vision projector
```

> ⚠️ **Мультимодальные модели требуют поддиректорию** с файлом проектора `mmproj-*.gguf` внутри. Сервер моделей автоматически обнаруживает и загружает его.

### Настройка моделей в админ-панели

1. Войдите как администратор и перейдите в `/admin` → вкладка **Модели**
2. Для каждого модуля (Мультимодальность, Рассуждения, Эмбеддинг):
   - Выберите GGUF-модель из выпадающего списка, настройте параметры, нажмите **Сохранить**

> 💡 **Смена модели эмбеддинга запускает автоматическую переиндексацию** всех документов.

### Скачивание, удаление и оффлайн-режим файлов моделей (Model Hub)

- **Скачивание:** вкладка **Hub** ищет модели на Hugging Face, показывает для каждого файла оценку занимаемой памяти GPU/RAM и скачивает с прогрессом, докачкой и проверкой `sha256`. Прогресс находится в постоянной области активных загрузок вне результатов поиска, сохраняется при смене запроса и восстанавливается после перезагрузки той же вкладки. Показываемый общий размер округляется вверх до целых МБ с разделителями разрядов. Успешное скачивание создаёт маркер `.hubmeta`, в котором записаны служебные файлы модели (`mmproj`, `MTP`/draft-голова, текстовый кодировщик).
- **Модели и служебные файлы:** каждая многокомпонентная модель показывает суммарный размер всех своих шардов. Хвостовые шарды, `imatrix`, `MTP`/draft-головы и `FastMTP` — это служебные файлы, а не самостоятельные варианты модели. Для поддерживаемых `noMTP`-моделей с draft-головами `Q4_0` и `Q8_0` выбирается один вариант; по умолчанию выбран `Q8_0`.
- **Удаление:** у скачанных моделей появляется бейдж **✓ Загружена** с кнопкой **Удалить** — и во вкладке Hub, и в панели **«Загруженные модели»** во вкладке «Модели». Модель, скачанная через Hub, удаляется **вместе со своими служебными файлами**; модель, выбранная основной для какого-либо модуля, удалить нельзя.
- **Оффлайн:** когда Hugging Face недоступен, вкладка Hub показывает предупреждение и подсказывает ручной путь: положить файлы `.gguf` в `/models`, затем нажать **«Обновить список моделей»** во вкладке «Модели».
- ⚠️ **Файлы, размещённые вручную:** у `.gguf`, скопированного в `/models` вручную, **нет** маркера `.hubmeta`, поэтому его удаление убирает **только сам файл** — служебные файлы (например, `mmproj-*.gguf`, MTP-голова, текстовый кодировщик) не отслеживаются, и их нужно удалить вручную.

### Параметры моделей

| Параметр | Мультимодальность | Рассуждения | Эмбеддинг |
|----------|-------------------|-------------|-----------|
| Длина контекста | 32768 (авто-подбор: 24576 на 16 ГБ, 16384 на 8 ГБ, 8192 CPU) | 32768 на 24+ ГБ, 24576 на 16 ГБ / 16384 на 8 ГБ / 8192 CPU (авто-подбор) | 512 |
| Температура | 0.7 | 0.7 | – |
| Top P | 0.9 | 0.9 | – |
| Штраф за повтор | 1.1 | 1.15 | – |
| Таймаут (с) | 120 | 120 | 120 |

> **Примечание:** Классификация роутера всегда использует `temperature=0.1` (захардкожено) для детерминированной маршрутизации запросов, независимо от настроек админ-панели.

> **⚠️ Предупреждение — Штраф за повтор:** не задавайте слишком большое значение «Штраф за повтор» в админ-панели. Значения по умолчанию (1.1 / 1.15) намеренно консервативны; значения вроде 1.6 серьёзно деградируют модели рассуждений — проверено A/B-тестом на одном и том же промпте: 1.6 давал сожжённый контекст (59K символов убежавшего рассуждения + обрезанный ответ), пустой ответ и ответ не на том языке (4/4 неудачных генерации), тогда как 1.15 давал 4/4 чистых полных ответа. Симптомы завышенного штрафа: модель тратит весь контекст на `reasoning_content` и не отвечает, обрывается сразу после вводного предложения или уходит от запрошенного языка. Редкие повторы при длинной кодогенерации лучше закрывает встроенный детектор зацикливания (на стороне сервера), а не повышение этого параметра.

### Руководство по выбору моделей

| Компонент | По умолчанию | Рекомендуемая альтернатива | Примечания |
|-----------|-------------|---------------------------|------------|
| **Чат/роутер/vision** | `Qwen3VL-8B` `Q4_K_M` (~5,5 ГБ) | `Qwen3VL-4B` `Q4_K_M` (~2,5 ГБ, GPU 8 ГБ и режим только CPU) | Единая мультимодальная модель для всех трёх ролей; всегда в VRAM. Требует поддиректорию с `mmproj-*.gguf` |
| **Рассуждения** | `Qwen3.6-35B-A3B` `Q2_K_XL` (~12 ГБ) | `gpt-oss-20b-mxfp4` (~11,3 ГБ, по умолчанию в режиме только CPU) | MoE: ~3B активных параметров, ~106 т/с. Режим GPU: `Qwen3.6-35B` на всех уровнях (на 8 ГБ частичный вынос на CPU). Режим только CPU: нативный MXFP4, дружелюбен к процессору |
| **Эмбеддинг** | `bge-m3` `Q8_0` (~0,6 ГБ) | — | Единая модель для всех уровней |

> **Окна контекста:** значения по умолчанию авто-подбираются при развёртывании (`app/database.py:_autofit_context`) — 32768 для мультимодальной (24576 на 16 ГБ) и 32768/24576 для рассуждений на уровнях 24/16 ГБ (при текущей квантизации оба полностью помещаются в VRAM), 16384 на 8 ГБ, 8192 в режиме только CPU. Админ-панель следит за границами (512 … максимум архитектуры из GGUF) и — также при изменении только контекста — проверяет каждое сохранение на соответствие бюджету RAM/VRAM, отклоняя значения, которые не помещаются, затем планирует фоновую пробную загрузку (dry-load) новой конфигурации и автоматически откатывает изменение (восстанавливая `context_length`), если бэкенд не смог её загрузить.

> **Совет: для задач с большим контекстом и программирования используйте контекстное окно не менее 64K (рекомендуется 128K и выше).** Значения по умолчанию выше — выбор под занимаемую память, а не предел для работы: поднимите окно в Админке → Модели, когда задача этого требует, и позвольте проверке посадки решить, удержит ли это карта. На карте 16 ГБ 64K — впритык, а 128K требует выгрузки; от 24 ГБ VRAM 128K комфортно.

> **Совет: для программирования и сложных задач используйте квантизацию моделей не хуже Q2_K_XL (рекомендуется Q4_K_M и выше).** Окно можно увеличить в панели в любой момент, а квантизацию в рантайме не вернуть.

---
