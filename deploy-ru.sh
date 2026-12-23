#!/usr/bin/env bash
# FLAI v14.3 — Скрипт развёртывания на одном сервере

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# ── Цвета ──
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
info()  { echo -e "${GREEN}[INFO]${NC} $1"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $1"; }
error() { echo -e "${RED}[ERROR]${NC} $1"; exit 1; }

# ── Проверка зависимостей ──
check_prereqs() {
    info "Проверка зависимостей..."
    command -v docker &>/dev/null     || error "Docker не установлен. Установите Docker."
    command -v docker compose &>/dev/null || error "Плагин Docker Compose не установлен."
    command -v git &>/dev/null        || error "Git не установлен."
    if ! command -v nvidia-smi &>/dev/null; then
        warn "Видеокарта NVIDIA не обнаружена — ускорение на GPU будет недоступно."
    fi

    # Проверка доступа к Docker Daemon (если прав нет — подсказываем как исправить)
    if ! docker info >/dev/null 2>&1; then
        warn "Нет доступа к Docker Daemon."
        warn "Добавьте пользователя в группу docker и перезайдите:"
        warn "  sudo usermod -aG docker '$USER'"
        warn "  newgrp docker"
        warn "  (или запустите скрипт с sudo)"
    elif docker info 2>/dev/null | grep -q "Runtimes.*nvidia"; then
        info "NVIDIA Docker runtime обнаружен."
    elif command -v nvidia-smi &>/dev/null; then
        warn "nvidia-smi найден, но nvidia-container-runtime не обнаружен в Docker."
    fi
    info "Зависимости проверены."
}

# ── Настройка окружения ──
setup_env() {
    if [[ -f .env ]]; then
        warn ".env уже существует — пропускаем настройку."
        ENV_EXISTED=true
        return
    fi
    info "Создаю .env из .env.example..."
    cp .env.example .env
    SECRET=$(python3 -c "import secrets; print(secrets.token_hex(32))" 2>/dev/null || openssl rand -hex 32)
    sed -i "s|^SECRET_KEY=.*|SECRET_KEY=$SECRET|" .env
    QDRANT_KEY=$(python3 -c "import secrets; print(secrets.token_hex(32))" 2>/dev/null || openssl rand -hex 32)
    sed -i "s|^QDRANT_API_KEY=.*|QDRANT_API_KEY=$QDRANT_KEY|" .env
    info ".env создан. Отредактируйте его для настройки моделей, URL и параметров."
}

# ── Директории данных ──
setup_dirs() {
    info "Создаю директории данных..."
    mkdir -p data/uploads data/documents data/db_backups data/branding data/docling
    chown -R 1000:1000 data 2>/dev/null || warn "Не удалось изменить владельца data/ — выполните с sudo."
}

# ── Проверка .env ──
validate_env() {
    if [[ ! -f .env ]]; then
        warn ".env не найден — сначала запустите deploy.sh."
        return
    fi
    local errors=0 key
    # Эти ключи не переезжают в админ-панель: они нужны приложению до подключения
    # к базе или указывают на смонтированный том. REDIS_URL сюда не входит —
    # его передаёт веб-сервису Docker Compose.
    for key in SECRET_KEY DATABASE_URL UPLOAD_FOLDER DOCUMENTS_FOLDER; do
        grep -qP "^${key}=\S+" .env 2>/dev/null || { warn "$key не задан в .env"; errors=1; }
    done
    grep -qP '^BRANDING_FOLDER=\S+' .env 2>/dev/null \
        || info "BRANDING_FOLDER не задан в .env — используется значение по умолчанию data/branding."
    for key in HTTPS_ENABLED FLAI_PLATFORM DEBUG_JS DEBUG_TRANSLATIONS; do
        grep -q "^${key}=" .env 2>/dev/null || warn "$key отсутствует в .env — применится встроенное значение."
    done
    if [[ "$errors" -ge 1 ]]; then
        warn "Отредактируйте .env перед продолжением."
    fi
}

# ── Переопределения из админ-панели и флаги .env ──
# Значение, сохранённое в Админ-панель → Настройки, лежит в базе и важнее .env,
# поэтому правка такого ключа здесь ничего не изменит, а скрипт сообщил бы, что
# функция включена. Каждый переключатель сначала спрашивает базу.
settings_override_exists() {
    local key="$1" pg_user pg_db count
    command -v docker &>/dev/null || return 1
    docker ps --format '{{.Names}}' 2>/dev/null | grep -qx 'flai-postgres' || return 1
    pg_user=$(sed -n 's/^POSTGRES_USER=\(.*\)/\1/p' .env 2>/dev/null | head -1)
    pg_db=$(sed -n 's/^POSTGRES_DB=\(.*\)/\1/p' .env 2>/dev/null | head -1)
    count=$(docker exec -T flai-postgres psql -U "${pg_user:-flai}" -d "${pg_db:-flai}" -tAc \
        "SELECT count(*) FROM settings WHERE key = '$key'" 2>/dev/null | tr -d '[:space:]')
    [[ "$count" =~ ^[0-9]+$ ]] && (( count > 0 ))
}

warn_env_override() {
    warn "$1 задан в Админ-панель → Настройки и перекрывает .env — меняйте там, а не в .env."
}

# Включить ключ: раскомментировать строку в .env, при необходимости заменив значение.
enable_env_key() {
    local key="$1" message="${2:-}" value="${3:-}"
    if settings_override_exists "$key"; then
        warn_env_override "$key"
        return 0
    fi
    grep -qE "^${key}=" .env 2>/dev/null && return 0
    grep -qE "^# ?${key}=" .env 2>/dev/null || return 0
    info "$message"
    if [[ -n "$value" ]]; then
        sed -Ei "s|^#? ?${key}=.*|${key}=${value}|" .env
    else
        sed -Ei "s|^#? ?${key}=|${key}=|" .env
    fi
}

# Добавляет ключ, если его нет в .env: enable_env_key() умеет только
# раскомментировать существующую строку, поэтому старый .env молча игнорировал
# флаг, добавленный позже (CRAWL_ENABLED на CPU-хосте, измерено 2026-12-07).
ensure_env_key() {
    local key="$1" value="$2"
    grep -qE "^${key}=" .env 2>/dev/null && return 0
    if grep -qE "^# ?${key}=" .env 2>/dev/null; then
        sed -Ei "s|^#? ?${key}=.*|${key}=${value}|" .env
    else
        printf '\n%s=%s\n' "$key" "$value" >> .env
    fi
}

# Отключить ключ: закомментировать активную строку, сохранив значение.
set_env_key_value() {
    # Безусловный сеттер: в отличие от enable_env_key() перезаписывает
    # существующее значение — это нужно для переключения VIDEO_BACKEND.
    local key="$1" value="$2"
    if settings_override_exists "$key"; then
        warn_env_override "$key"
        return 0
    fi
    if grep -qE "^${key}=" .env 2>/dev/null; then
        sed -Ei "s|^${key}=.*|${key}=${value}|" .env
    elif grep -qE "^# ?${key}=" .env 2>/dev/null; then
        sed -Ei "s|^#? ?${key}=.*|${key}=${value}|" .env
    else
        printf '\n%s=%s\n' "$key" "$value" >> .env
    fi
}

# Существующий .env аддитивен, если не передан --strict-stack: выключение
# сервиса — решение о конфигурации, а не побочный эффект обновления без флагов.
KEEP_ENV_KEYS=false

ensure_sidecar_token() {
    # Необязательный сайдкар закрывается без токена; генерируем его, чтобы
    # контейнер работал без второго ручного шага, сохраняя явное значение.
    local key="$1"
    if settings_override_exists "$key"; then
        warn_env_override "$key"
        return 0
    fi
    if grep -qE "^${key}=.+" .env 2>/dev/null; then
        return 0
    fi
    local token
    token=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))' 2>/dev/null \
        || openssl rand -hex 24 2>/dev/null || date +%s%N)
    if grep -qE "^#? ?${key}=" .env 2>/dev/null; then
        sed -Ei "s|^#? ?${key}=.*|${key}=${token}|" .env
    else
        printf '\n%s=%s\n' "$key" "$token" >> .env
    fi
    info "Сгенерирован ${key} в .env"
}

disable_env_key() {
    local key="$1" message="${2:-}"
    if [[ "$KEEP_ENV_KEYS" == "true" ]]; then
        grep -qE "^${key}=" .env 2>/dev/null || return 0
        info "Оставляю ${key}: существующий .env не перезаписываю (--strict-stack выключит неиспользуемые сервисы)."
        return 0
    fi
    if settings_override_exists "$key"; then
        warn_env_override "$key"
        return 0
    fi
    grep -qE "^${key}=" .env 2>/dev/null || return 0
    info "$message"
    sed -Ei "s|^${key}=|# ${key}=|" .env
}

# Ключи необязательных сервисов очищаются только при явной пересборке стека;
# обновление без исходных флагов должно сохранять выбор в существующем .env.
set_optional_env_key() {
    local key="$1" value="$2"
    if [[ "$KEEP_ENV_KEYS" == "true" && "$STRICT_STACK" != "true" ]]; then
        grep -qE "^#? ?${key}=" .env 2>/dev/null || return 0
        info "Оставляю ${key}: существующий .env не перезаписываю (передайте --strict-stack, чтобы отключить неиспользуемые сервисы)."
        return 0
    fi
    set_env_key_value "$key" "$value"
}

# ── Включение/отключение опций в .env ──
enable_env_features() {
    if [[ "$ENV_EXISTED" == "true" && "$STRICT_STACK" != "true" ]]; then
        KEEP_ENV_KEYS=true
        warn "Существующий .env: необязательные сервисы остаются как есть. Повторите команду установки, чтобы сохранить тот же стек."
    fi
    if [[ "$WITH_SEARCH" == "true" ]]; then
        enable_env_key SEARXNG_URL "Включаю веб-поиск (SearXNG) в .env..."
    else
        disable_env_key SEARXNG_URL "Отключаю веб-поиск (SearXNG) в .env..."
    fi
    if [[ "$WITH_CRAWLER" == "true" ]]; then
        info "Включаю глубокий обход веба (Crawl4AI) в .env..."
        set_env_key_value CRAWL_ENABLED true
        ensure_env_key CRAWL4AI_API_TOKEN flai-crawler-token
    else
        disable_env_key CRAWL_ENABLED "Отключаю глубокий обход веба (Crawl4AI) в .env..."
    fi
    if [[ "$WITH_NET_TOOLS" == "true" ]]; then
        enable_env_key NET_TOOLS_ENABLED "Включаю сетевую диагностику (netdiag) в .env..." true
            # The sidecar fails closed on an empty token: a generated one is what
            # makes the container usable without a second manual step.
            if ! grep -qE '^NETDIAG_API_TOKEN=.+' .env 2>/dev/null; then
                local netdiag_token
                netdiag_token=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))' 2>/dev/null \
                    || openssl rand -hex 24 2>/dev/null || date +%s%N)
                if grep -qE '^#? ?NETDIAG_API_TOKEN=' .env 2>/dev/null; then
                    sed -Ei "s|^#? ?NETDIAG_API_TOKEN=.*|NETDIAG_API_TOKEN=${netdiag_token}|" .env
                else
                    printf '\nNETDIAG_API_TOKEN=%s\n' "$netdiag_token" >> .env
                fi
                info "Сгенерирован NETDIAG_API_TOKEN в .env"
            fi
    else
        disable_env_key NET_TOOLS_ENABLED "Отключаю сетевую диагностику (netdiag) в .env..."
    fi
    if [[ "$WITH_SLM" == "true" ]]; then
        if [[ "$ENV_EXISTED" != "true" || "$STRICT_STACK" == "true" || "$SLM_FLAG_SET" == "true" ]]; then
            ensure_env_key MEMORY_EMBED_URL "http://flai-memory-embed:8767"
            info "Включаю сайдкар эмбеддингов памяти в .env..."
        else
            info "Сохраняю настройку сайдкара эмбеддингов: существующий .env не перезаписываю (укажите --with-slm или --without-slm явно)."
        fi
    else
        local slm_keep_saved="$KEEP_ENV_KEYS"
        KEEP_ENV_KEYS=false
        disable_env_key MEMORY_EMBED_URL "Отключаю сайдкар эмбеддингов памяти в .env..."
        KEEP_ENV_KEYS="$slm_keep_saved"
    fi
    if [[ "$VOICE_BACKEND" == "kokoro" ]]; then
        enable_env_key KOKORO_URL "Включаю TTS (Kokoro) в .env..."
        local voice_keep_saved="$KEEP_ENV_KEYS"
        KEEP_ENV_KEYS=false
        disable_env_key PIPER_URL "Отключаю TTS (Piper) в .env..."
        KEEP_ENV_KEYS="$voice_keep_saved"
    elif [[ "$VOICE_BACKEND" == "piper" ]]; then
        enable_env_key PIPER_URL "Включаю TTS (Piper) в .env..."
        local voice_keep_saved="$KEEP_ENV_KEYS"
        KEEP_ENV_KEYS=false
        disable_env_key KOKORO_URL "Отключаю TTS (Kokoro) в .env..."
        KEEP_ENV_KEYS="$voice_keep_saved"
    else
        disable_env_key KOKORO_URL "Отключаю TTS (Kokoro) в .env..."
        disable_env_key PIPER_URL "Отключаю TTS (Piper) в .env..."
    fi
    if [[ "$WITH_MUSIC" == "true" ]]; then
        set_env_key_value MUSIC_URL http://flai-music:8001
        info "Генерация музыки включена (ACE-Step 1.5, flai-music)"
    else
        set_optional_env_key MUSIC_URL ""
    fi
    # Очистка речи идёт с любым голосовым профилем: если установка умеет
    # распознавать, она умеет и чистить. Пустое значение — запасной вариант.
    set_env_key_value VOICE_ISOLATION_URL http://flai-voice-isolator:8002
    info "Очистка речи включена (Inworld Voice Isolator, flai-voice-isolator)"
    if [[ "$WITH_STEMS" == "true" ]]; then
        set_env_key_value STEM_SEPARATION_URL http://flai-stem-separator:8003
        info "Разделение дорожек включено (Demucs htdemucs, flai-stem-separator)"
    else
        set_optional_env_key STEM_SEPARATION_URL ""
    fi
    if [[ "$WITH_SVG_TRACE" == "true" ]]; then
        set_env_key_value SVG_TRACE_URL http://flai-svg-trace:8010
        info "Перевод изображений в SVG включён (Unlimited-SVG, flai-svg-trace)"
    else
        set_optional_env_key SVG_TRACE_URL ""
    fi
    if [[ "$WITH_DOCLING" == "true" ]]; then
        set_env_key_value DOCLING_ENABLED true
        set_env_key_value DOCLING_URL http://flai-docling:8030
        ensure_sidecar_token DOCLING_API_TOKEN
        info "Разбор документов Docling включён (flai-docling)"
    else
        set_optional_env_key DOCLING_ENABLED false
        set_optional_env_key DOCLING_URL ""
    fi
    if [[ "$WITH_CODE_INTERPRETER" == "true" ]]; then
        set_env_key_value CODE_INTERPRETER_ENABLED true
        set_env_key_value CODE_INTERPRETER_URL http://flai-code-interpreter:8031
        ensure_sidecar_token CODE_INTERPRETER_API_TOKEN
        info "Интерпретатор кода включён (flai-code-interpreter)"
    else
        set_optional_env_key CODE_INTERPRETER_ENABLED false
        set_optional_env_key CODE_INTERPRETER_URL ""
    fi
    if [[ "$WITH_VIDEO_UNDERSTAND" == "true" ]]; then
        set_env_key_value WEMM_VIDEO_URL http://flai-wemm:8020
        info "Понимание видео включено (WeMM-Video 2B, flai-wemm)"
    else
        set_optional_env_key WEMM_VIDEO_URL ""
    fi
    if [[ "$WITH_VIDEO" == "true" ]]; then
        if [[ "$VIDEO_BACKEND" == "wan" ]]; then
            set_env_key_value VIDEO_BACKEND wan
            info "Видеобэкенд: Wan 2.2 TI2V 5B (качество, клипы 5 с)"
        else
            set_env_key_value VIDEO_BACKEND ltx
            info "Видеобэкенд: LTX-Video 2B (скорость, клипы до 10 с)"
        fi
    fi
}

# ── Генерация минимального конфига llama-swap ──
generate_llama_swap_config() {
    local CONFIG_DIR="llama-swap-config"
    mkdir -p "$CONFIG_DIR"

    if [[ -f "$CONFIG_DIR/llama-swap.yaml" ]]; then
        return
    fi

    info "Генерирую минимальный конфиг llama-swap..."

    # v11.2: мультимодальная модель — единственная чат-модель (роутер + чат + vision).
    # Всегда загружена (ttl=0). Отдельной чат-модели больше нет.
    # v11.4: в CPU-режиме — лёгкая мультимодальная (Qwen3VL-4B) с контекстом 8192.
    # v11.4.1: llama-swap >= v243 требует `models` в виде map (modelMacroConfig);
    # старый list-формат валил llama-swap на старте с ошибкой
    # "cannot unmarshal !!seq into map[string]config.modelMacroConfig".
    local MULTIMODAL_MODEL="Qwen3VL-8B-Instruct-Q4_K_M"
    local CONTEXT_SIZE=16384
    if [[ "$COMPOSE_FILE" == "docker-compose.cpu.yml" ]]; then
        MULTIMODAL_MODEL="Qwen3VL-4B-Instruct-Q4_K_M"
        CONTEXT_SIZE=8192
    fi

    cat > "$CONFIG_DIR/llama-swap.yaml" << YAML
# Автосгенерировано deploy.sh — перезаписывается веб-приложением при старте
logLevel: info
startPort: 10001

models:
  multimodal:
    cmd: "llama-server --port \${PORT} -m /models/${MULTIMODAL_MODEL}/${MULTIMODAL_MODEL}.gguf --host 0.0.0.0 --ctx-size ${CONTEXT_SIZE} --reasoning_format none --jinja"
    ttl: 0
YAML
}

# ── Вспомогательная функция скачивания моделей ──
HF_DOWNLOAD() {
    local repo="$1" file="$2" dest="$3"
    local url="https://huggingface.co/$repo/resolve/main/$file"
    info "Скачиваю $file из HuggingFace..."
    local dir="$(dirname "$dest")"
    mkdir -p "$dir"
    
    # Retry download up to 3 times
    for attempt in 1 2 3; do
        curl -L --progress-bar -o "$dest" "$url"
        
        # Check if file is valid (more than 1KB)
        local size=$(stat -c%s "$dest" 2>/dev/null || echo "0")
        if [[ "$size" -gt 1024 ]]; then
            info "Успешно скачано: $file ($size bytes)"
            return 0
        else
            warn "Попытка $attempt не удалась, повторяю..."
            rm -f "$dest"
            sleep 2
        fi
    done
    error "Не удалось скачать $file после 3 попыток"
}

# ── Модели llama.cpp ──
# Скачиваются только модели по умолчанию для ЭТОГО оборудования (режим auto).
# Пара скачивается лишь там, где она и есть умолчание (GPU 8 ГБ, CPU с RAM ниже
# 15 ГБ), либо когда явно задан --two-models. Запасные модели не качаются.
download_qwen36_universal() {
    local model="$1" MODEL_DIR="$2" with_projector="${3:-true}"
    if [[ ! -f "$MODEL_DIR/$model.gguf" ]]; then
        info "Скачиваю $model.gguf (чат, зрение и рассуждения в одной модели)..."
        HF_DOWNLOAD "unsloth/Qwen3.6-35B-A3B-GGUF" "$model.gguf" "$MODEL_DIR/$model.gguf"
    else
        warn "$model.gguf уже есть — пропускаю."
    fi
    if [[ "$with_projector" != "true" ]]; then
        return 0
    fi
    if [[ ! -f "$MODEL_DIR/mmproj-$model-F16.gguf" ]]; then
        info "Скачиваю визуальный проектор для $model..."
        HF_DOWNLOAD "unsloth/Qwen3.6-35B-A3B-GGUF" "mmproj-F16.gguf" "$MODEL_DIR/mmproj-$model-F16.gguf"
    else
        warn "mmproj-$model-F16.gguf уже есть — пропускаю."
    fi
}

# Отказать до скачивания, если хост не выдержит развёртывание: уровни из README
# были только текстом, и ENOSPC посреди 15-ГБ модели оставлял обрезанный файл.
# Предупреждения не фатальны; нехватка диска — фатальна, скачивание всё равно
# не удастся, а ошибка будет непонятной.
check_resources() {
    local cores ram_gb disk_gb need_gb vram_mb=0
    cores=$(nproc 2>/dev/null || echo 1)
    ram_gb=$(awk '/MemTotal/{printf "%.0f", $2/1048576}' /proc/meminfo 2>/dev/null || echo 0)
    disk_gb=$(df -Pk . 2>/dev/null | awk 'NR==2{printf "%.0f", $4/1048576}')
    if command -v nvidia-smi &>/dev/null; then
        vram_mb=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d ' ')
    fi

    need_gb=40
    [[ "$WITH_IMAGE_GEN" == "true" ]] && need_gb=$((need_gb + 35))
    [[ "$WITH_VIDEO" == "true" ]] && need_gb=$((need_gb + 30))
    [[ "$WITH_MUSIC" == "true" ]] && need_gb=$((need_gb + 35))
    [[ "$WITH_SLM" == "true" ]] && need_gb=$((need_gb + 2))
    [[ "$WITH_CRAWLER" == "true" ]] && need_gb=$((need_gb + 5))

    info "Ресурсы: ${cores} ядер CPU, ${ram_gb} ГБ RAM, ${disk_gb} ГБ свободно на диске, ${vram_mb} МБ VRAM; нужно ~${need_gb} ГБ диска."
    if [[ "${disk_gb:-0}" -lt "$need_gb" ]]; then
        if [[ "$SKIP_DISK_CHECK" == "true" ]]; then
            warn "Проверка диска пропущена по запросу: ${disk_gb} ГБ свободно, ~${need_gb} ГБ оценка для полной установки. Обновление качает только недостающее, но ENOSPC всё равно остановит сборку."
        else
            error "Мало свободного диска: ${disk_gb} ГБ, нужно ~${need_gb} ГБ для этого стека (модели + образы Docker). Освободите место, уберите профиль --with-* или передайте --skip-disk-check, если остальное уже установлено."
            exit 1
        fi
    fi
    if [[ "${cores:-1}" -lt 4 ]]; then
        warn "Всего ${cores} ядер CPU: README просит 4+ (рекомендуется 6+). OCR, видео на CPU и Whisper будут медленными."
    fi
    if [[ "${ram_gb:-0}" -lt 16 ]]; then
        warn "Всего ${ram_gb} ГБ RAM: минимум по README — 16 ГБ; пара и медиа-профили будут уходить в swap."
    fi
    if [[ "${vram_mb:-0}" -gt 0 && "${vram_mb:-0}" -lt 8000 ]]; then
        warn "Всего ${vram_mb} МБ VRAM: минимум по README — 8 ГБ; паре по умолчанию нужно примерно столько."
    fi
    if [[ "${vram_mb:-0}" -ge 15000 && "${ram_gb:-0}" -lt 30 ]]; then
        warn "GPU-уровень с ${ram_gb} ГБ RAM: Qwen4 требует 32 ГБ под таблицу n-gram, поэтому будет использован уровень Qwen3.6."
    fi
}

download_qwen4_gsq_universal() {
    local MODEL_DIR="$1"
    local MODEL="Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS"
    local REPO="ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF"
    local DIR="$MODEL_DIR/$MODEL"
    mkdir -p "$DIR"
    if [[ ! -f "$DIR/$MODEL-00001-of-00002.gguf" ]]; then
        info "Скачиваю $MODEL (3,25 bpw, ~15 ГБ)..."
        HF_DOWNLOAD "$REPO" "$MODEL-00001-of-00002.gguf" "$DIR/$MODEL-00001-of-00002.gguf"
    else
        warn "$MODEL-00001-of-00002.gguf уже есть — пропускаю."
    fi
    if [[ ! -f "$DIR/mmproj-$MODEL-F16.gguf" ]]; then
        info "Скачиваю визуальный проектор для $MODEL..."
        HF_DOWNLOAD "$REPO" "mmproj-Qwen4-35B-A3B-BF16.gguf" "$DIR/mmproj-$MODEL-F16.gguf"
    else
        warn "mmproj-$MODEL-F16.gguf уже есть — пропускаю."
    fi
    if [[ ! -f "$DIR/$MODEL-00002-of-00002.gguf" ]]; then
        # Второй шард — таблица n-грамм (Engram), одинаковая во всех сборках
        # Qwen4: берём её из репозитория Unsloth. llama.cpp находит её по имени
        # -00002-of-00002 рядом с первым шардом.
        info "Скачиваю таблицу n-грамм Qwen4 (~11 ГБ)..."
        HF_DOWNLOAD "unsloth/Qwen4-35B-A3B-GGUF" \
            "UD-IQ2_XS/Qwen4-35B-A3B-UD-IQ2_XS-00002-of-00002.gguf" \
            "$DIR/$MODEL-00002-of-00002.gguf"
    else
        warn "$MODEL-00002-of-00002.gguf уже есть — пропускаю."
    fi
}

download_qwen3vl() {
    local model="$1" repo="$2" MODEL_DIR="$3"
    if [[ ! -f "$MODEL_DIR/$model/$model.gguf" ]]; then
        info "Скачиваю $model (мультимодальная)..."
        mkdir -p "$MODEL_DIR/$model"
        HF_DOWNLOAD "$repo" "$model.gguf" "$MODEL_DIR/$model/$model.gguf"
        # The projector drops the quant suffix: Qwen3VL-4B-Instruct-F16, not ...-Q4_K_M-F16.
        HF_DOWNLOAD "$repo" "mmproj-${model%-Q4_K_M}-F16.gguf" "$MODEL_DIR/$model/mmproj-F16.gguf"
    else
        warn "$model уже есть — пропускаю."
    fi
}

download_llamacpp_models() {
    info "Скачиваю модели llama.cpp (auto: только умолчания для этого оборудования)..."
    local MODEL_DIR="services/llamacpp/models"
    local VRAM_MB=0 RAM_MB=0 REASONING="" MULTIMODAL=""

    if command -v nvidia-smi &>/dev/null; then
        VRAM_MB=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d ' ')
    fi
    RAM_MB=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo 2>/dev/null || echo 0)

    if [[ "$COMPOSE_FILE" == "docker-compose.cpu.yml" ]]; then
        # CPU: универсальная Q2, если хватает RAM; иначе — лёгкая пара.
        if (( RAM_MB >= 15000 )); then
            download_qwen36_universal "Qwen3.6-35B-A3B-UD-Q2_K_XL" "$MODEL_DIR"
        else
            info "RAM ${RAM_MB}MB: по умолчанию — лёгкая пара."
            download_qwen3vl "Qwen3VL-4B-Instruct-Q4_K_M" "Qwen/Qwen3-VL-4B-Instruct-GGUF" "$MODEL_DIR"
            if [[ ! -f "$MODEL_DIR/gpt-oss-20b-mxfp4.gguf" ]]; then
                info "Скачиваю gpt-oss-20b-mxfp4.gguf (рассуждения)..."
                HF_DOWNLOAD "ggml-org/gpt-oss-20b-GGUF" "gpt-oss-20b-mxfp4.gguf" "$MODEL_DIR/gpt-oss-20b-mxfp4.gguf"
            else
                warn "gpt-oss-20b-mxfp4.gguf уже есть — пропускаю."
            fi
        fi
    elif [[ "$TWO_MODELS" == "true" ]]; then
        # Пользователь явно выбрал пару: качаем именно её.
        info "Режим двух моделей: скачиваю пару мультимодальная + рассуждающая."
        if (( VRAM_MB >= 12000 )); then
            MULTIMODAL="Qwen3VL-8B-Instruct-Q4_K_M"
            download_qwen3vl "$MULTIMODAL" "Qwen/Qwen3-VL-8B-Instruct-GGUF" "$MODEL_DIR"
        else
            MULTIMODAL="Qwen3VL-4B-Instruct-Q4_K_M"
            download_qwen3vl "$MULTIMODAL" "Qwen/Qwen3-VL-4B-Instruct-GGUF" "$MODEL_DIR"
        fi
        if (( VRAM_MB >= 24000 )); then
            REASONING="Qwen3.6-35B-A3B-UD-Q4_K_M"
        elif (( VRAM_MB >= 15000 )); then
            REASONING="Qwen3.6-35B-A3B-UD-IQ3_XXS"
        else
            REASONING="Qwen3.6-35B-A3B-UD-Q2_K_XL"
        fi
        download_qwen36_universal "$REASONING" "$MODEL_DIR" "false"
    elif (( VRAM_MB >= 15000 && RAM_MB >= 30000 )); then
        # Qwen4 — умолчание проекта там, где его таблица 10,7 ГиБ влезает в RAM.
        download_qwen4_gsq_universal "$MODEL_DIR"
    elif (( VRAM_MB >= 24000 )); then
        download_qwen36_universal "Qwen3.6-35B-A3B-UD-Q4_K_M" "$MODEL_DIR"
    elif (( VRAM_MB >= 15000 )); then
        download_qwen36_universal "Qwen3.6-35B-A3B-UD-IQ3_XXS" "$MODEL_DIR"
    elif (( VRAM_MB >= 11000 )); then
        download_qwen36_universal "Qwen3.6-35B-A3B-UD-Q2_K_XL" "$MODEL_DIR"
    else
        # 8 ГБ (или нечитаемая карта): по умолчанию — пара.
        info "VRAM ${VRAM_MB}MB: по умолчанию — лёгкая пара."
        download_qwen3vl "Qwen3VL-4B-Instruct-Q4_K_M" "Qwen/Qwen3-VL-4B-Instruct-GGUF" "$MODEL_DIR"
        download_qwen36_universal "Qwen3.6-35B-A3B-UD-Q2_K_XL" "$MODEL_DIR" "false"
    fi

    # Модель эмбеддингов — подходит всем уровням.
    if [[ ! -f "$MODEL_DIR/bge-m3-Q8_0.gguf" ]]; then
        info "Скачиваю bge-m3-Q8_0.gguf (эмбеддинги)..."
        HF_DOWNLOAD "gpustack/bge-m3-GGUF" "bge-m3-Q8_0.gguf" "$MODEL_DIR/bge-m3-Q8_0.gguf"
    else
        warn "bge-m3-Q8_0.gguf уже есть — пропускаю."
    fi

    # CPU-кросс-энкодер для переранжирования RAG (маленький, без GPU).
    if [[ ! -f "$MODEL_DIR/bge-reranker-v2-m3-Q4_K_M.gguf" ]]; then
        info "Скачиваю bge-reranker-v2-m3-Q4_K_M.gguf (CPU-реранкер, ~0.4 ГБ)..."
        HF_DOWNLOAD "gpustack/bge-reranker-v2-m3-GGUF" "bge-reranker-v2-m3-Q4_K_M.gguf" "$MODEL_DIR/bge-reranker-v2-m3-Q4_K_M.gguf"
    else
        warn "bge-reranker-v2-m3-Q4_K_M.gguf уже есть — пропускаю."
    fi
}


# ── Модели Stable Diffusion ──
download_sd_cpp_models() {
    info "Скачиваю модели stable-diffusion.cpp..."
    local DIFF_DIR="services/sd_cpp/models/diffusion_models"
    local VAE_DIR="services/sd_cpp/models/vae"
    local TXT_DIR="services/sd_cpp/models/text_encoders"

    # Z-Image Turbo (генерация изображений)
    if [[ ! -f "$DIFF_DIR/z_image_turbo-Q8_0.gguf" ]]; then
        info "Скачиваю z_image_turbo-Q8_0.gguf..."
        HF_DOWNLOAD "leejet/Z-Image-Turbo-GGUF" \
            "z_image_turbo-Q8_0.gguf" "${DIFF_DIR}/z_image_turbo-Q8_0.gguf"
    else
        warn "z_image_turbo-Q8_0.gguf уже есть — пропускаю."
    fi

    # Flux.2 Klein 4B (редактирование изображений)
    if [[ ! -f "$DIFF_DIR/flux-2-klein-4b-Q8_0.gguf" ]]; then
        info "Скачиваю flux-2-klein-4b-Q8_0.gguf (редактирование)..."
        HF_DOWNLOAD "leejet/FLUX.2-klein-4B-GGUF" \
            "flux-2-klein-4b-Q8_0.gguf" "${DIFF_DIR}/flux-2-klein-4b-Q8_0.gguf"
    else
        warn "flux-2-klein-4b-Q8_0.gguf уже есть — пропускаю."
    fi

    # VAE (для генерации)
    if [[ ! -f "$VAE_DIR/ae.safetensors" ]]; then
        info "Скачиваю ae.safetensors (VAE для генерации)..."
        HF_DOWNLOAD "Comfy-Org/z_image_turbo" \
            "split_files/vae/ae.safetensors" "${VAE_DIR}/ae.safetensors"
    else
        warn "ae.safetensors уже есть — пропускаю."
    fi

    # VAE (для редактирования)
    if [[ ! -f "$VAE_DIR/flux2_ae.safetensors" ]]; then
        info "Скачиваю flux2_ae.safetensors (VAE для редактирования)..."
        HF_DOWNLOAD "Comfy-Org/flux2-dev" \
            "split_files/vae/flux2-vae.safetensors" \
            "${VAE_DIR}/flux2_ae.safetensors"
    else
        warn "flux2_ae.safetensors уже есть — пропускаю."
    fi

    # Кодировщик текста (Qwen3-4B используется как текстовый кодировщик для SD; НЕ чат-модель в v11.2)
    if [[ ! -f "$TXT_DIR/Qwen3-4B-Instruct-2507-Q4_K_M.gguf" ]]; then
        info "Скачиваю Qwen3-4B-Instruct-2507-Q4_K_M.gguf (кодировщик текста)..."
        HF_DOWNLOAD "unsloth/Qwen3-4B-Instruct-2507-GGUF" \
            "Qwen3-4B-Instruct-2507-Q4_K_M.gguf" \
            "${TXT_DIR}/Qwen3-4B-Instruct-2507-Q4_K_M.gguf"
    else
        warn "Qwen3-4B-Instruct-2507-Q4_K_M.gguf уже есть — пропускаю."
    fi
}

# ── Модели LTX-Video ──
download_ltx_video_models() {
    info "Скачиваю модели LTX-Video..."
    local VIDEO_DIR="services/ltx_video/models"

    if [[ ! -f "$VIDEO_DIR/ltxv-2b-0.9.8-distilled.safetensors" ]]; then
        info "Скачиваю ltxv-2b-0.9.8-distilled.safetensors..."
        HF_DOWNLOAD "Lightricks/LTX-Video" \
            "ltxv-2b-0.9.8-distilled.safetensors" \
            "$VIDEO_DIR/ltxv-2b-0.9.8-distilled.safetensors"
    else
        warn "ltxv-2b-0.9.8-distilled.safetensors уже есть — пропускаю."
    fi

    if [[ ! -f "$VIDEO_DIR/t5_encoder/text_encoder/model-00002-of-00002.safetensors" ]]; then
        info "Скачиваю T5 text encoder (PixArt T5-XXL, ~18 ГБ на диске)…"
        if LANG=ru bash "$SCRIPT_DIR/services/ltx_video/download-t5-encoder.sh"; then
            info "T5 text encoder успешно скачан."
        else
            warn "Не удалось скачать T5 text encoder — видео останется без него."
        fi
    else
        warn "T5 text encoder уже есть — пропускаю."
    fi
}

# ── Модели TTS (синтез речи) ──
download_wemm_models() {
    local dir="$SCRIPT_DIR/services/llamacpp/models/wemm"
    if [[ -f "$dir/language.gguf" && -f "$dir/audio.gguf" && -f "$dir/mmproj.gguf" ]]; then
        info "WeMM-Video models already present."
        return 0
    fi
    mkdir -p "$dir"
    local tool=""
    if command -v hf >/dev/null 2>&1; then
        tool="hf"
    elif command -v huggingface-cli >/dev/null 2>&1; then
        tool="huggingface-cli"
    fi
    if [[ -z "$tool" ]]; then
        warn "hf/huggingface-cli not found: download tencent/WeMM-Video-2B-GGUF into $dir manually."
        return 0
    fi
    info "Downloading WeMM-Video 2B (~5 GB)..."
    "$tool" download tencent/WeMM-Video-2B-GGUF --local-dir "$dir" \
        || warn "WeMM-Video download failed; the sidecar will report model_missing."
}

download_tts_models() {
    if [[ "$VOICE_BACKEND" == "kokoro" ]]; then
        download_kokoro_models
    elif [[ "$VOICE_BACKEND" == "piper" ]]; then
        download_piper_models
    else
        info "Бэкенд TTS не выбран — пропускаю скачивание моделей TTS."
    fi
}

download_wan_video_models() {
    info "Скачиваю модели Wan 2.2 TI2V 5B (Apache-2.0)..."
    local SD_DIR="services/sd_cpp/models"

    # Turbo GGUF: 4 шага денойза при CFG 1.0. Обычный Wan 2.2 5B требует ~20
    # шагов и в разы медленнее на том же клипе.
    if [[ ! -f "$SD_DIR/diffusion_models/wan2.2-ti2v-5b-turbo-Q4_K_M.gguf" ]]; then
        info "Скачиваю Wan2_2-TI2V-5B-Turbo-Q4_K_M.gguf (~3,4 ГБ)..."
        HF_DOWNLOAD "hum-ma/Wan2.2-TI2V-5B-Turbo-GGUF" \
            "Wan2_2-TI2V-5B-Turbo-Q4_K_M.gguf" \
            "$SD_DIR/diffusion_models/wan2.2-ti2v-5b-turbo-Q4_K_M.gguf"
    else
        warn "wan2.2-ti2v-5b-turbo-Q4_K_M.gguf уже есть — пропускаю."
    fi

    if [[ ! -f "$SD_DIR/vae/Wan2.2_VAE.safetensors" ]]; then
        info "Скачиваю Wan2.2_VAE.safetensors (~1,4 ГБ)..."
        HF_DOWNLOAD "QuantStack/Wan2.2-TI2V-5B-GGUF" \
            "VAE/Wan2.2_VAE.safetensors" \
            "$SD_DIR/vae/Wan2.2_VAE.safetensors"
    else
        warn "Wan2.2_VAE.safetensors уже есть — пропускаю."
    fi

    # umt5-xxl — текстовый энкодер Wan; он живёт на GPU, если карта не меньше
    # 12 ГБ, иначе обёртка стримит его из RAM.
    if [[ ! -f "$SD_DIR/text_encoders/umt5-xxl-encoder-Q8_0.gguf" ]]; then
        info "Скачиваю umt5-xxl-encoder-Q8_0.gguf (~6 ГБ)..."
        HF_DOWNLOAD "city96/umt5-xxl-encoder-gguf" \
            "umt5-xxl-encoder-Q8_0.gguf" \
            "$SD_DIR/text_encoders/umt5-xxl-encoder-Q8_0.gguf"
    else
        warn "umt5-xxl-encoder-Q8_0.gguf уже есть — пропускаю."
    fi
}

download_kokoro_models() {
    local KOKORO_DIR="services/kokoro"

    info "Скачиваю модели Kokoro-82M TTS..."
    if [[ -d "$KOKORO_DIR/models" && -f "$KOKORO_DIR/models/kokoro-ru-v2-base.pth" ]]; then
        info "Модели Kokoro уже скачаны."
    else
        mkdir -p "$KOKORO_DIR/models" "$KOKORO_DIR/voices" "$KOKORO_DIR/espeak-data"
        bash "$KOKORO_DIR/download-model.sh"
    fi
}

download_piper_models() {
    info "Скачиваю модели Piper TTS..."
    local PIPER_DIR="services/piper/piper_models"
    mkdir -p "$PIPER_DIR"
    # Английский (мужской)
    if [[ ! -f "$PIPER_DIR/en_US-ryan-medium.onnx" ]]; then
        info "Скачиваю en_US-ryan-medium.onnx..."
        HF_DOWNLOAD "rhasspy/piper-voices" \
            "en/en_US/ryan/medium/en_US-ryan-medium.onnx" \
            "$PIPER_DIR/en_US-ryan-medium.onnx"
        HF_DOWNLOAD "rhasspy/piper-voices" \
            "en/en_US/ryan/medium/en_US-ryan-medium.onnx.json" \
            "$PIPER_DIR/en_US-ryan-medium.onnx.json"
    fi
    # Английский (женский)
    if [[ ! -f "$PIPER_DIR/en_US-ljspeech-medium.onnx" ]]; then
        info "Скачиваю en_US-ljspeech-medium.onnx..."
        HF_DOWNLOAD "rhasspy/piper-voices" \
            "en/en_US/ljspeech/medium/en_US-ljspeech-medium.onnx" \
            "$PIPER_DIR/en_US-ljspeech-medium.onnx"
        HF_DOWNLOAD "rhasspy/piper-voices" \
            "en/en_US/ljspeech/medium/en_US-ljspeech-medium.onnx.json" \
            "$PIPER_DIR/en_US-ljspeech-medium.onnx.json"
    fi
    # Русский (мужской)
    if [[ ! -f "$PIPER_DIR/ru_RU-dmitri-medium.onnx" ]]; then
        info "Скачиваю ru_RU-dmitri-medium.onnx..."
        HF_DOWNLOAD "rhasspy/piper-voices" \
            "ru/ru_RU/dmitri/medium/ru_RU-dmitri-medium.onnx" \
            "$PIPER_DIR/ru_RU-dmitri-medium.onnx"
        HF_DOWNLOAD "rhasspy/piper-voices" \
            "ru/ru_RU/dmitri/medium/ru_RU-dmitri-medium.onnx.json" \
            "$PIPER_DIR/ru_RU-dmitri-medium.onnx.json"
    fi
    # Русский (женский)
    if [[ ! -f "$PIPER_DIR/ru_RU-irina-medium.onnx" ]]; then
        info "Скачиваю ru_RU-irina-medium.onnx..."
        HF_DOWNLOAD "rhasspy/piper-voices" \
            "ru/ru_RU/irina/medium/ru_RU-irina-medium.onnx" \
            "$PIPER_DIR/ru_RU-irina-medium.onnx"
        HF_DOWNLOAD "rhasspy/piper-voices" \
            "ru/ru_RU/irina/medium/ru_RU-irina-medium.onnx.json" \
            "$PIPER_DIR/ru_RU-irina-medium.onnx.json"
    fi
}

# ── Модели Whisper ASR ──
# Контейнер flai-whisper монтирует ./data/hf-cache/hub как /root/.cache/whisper,
# поэтому модель кладём именно туда (cache_dir=/cache/hub), и берём ту, что
# указана в docker-compose.gpu.yml (ASR_MODEL=large-v3-turbo), а не medium:
# прежний medium не попадал в смонтированный каталог и не использовался.
WHISPER_REPO="mobiuslabsgmbh/faster-whisper-large-v3-turbo"
WHISPER_CACHE_NAME="models--mobiuslabsgmbh--faster-whisper-large-v3-turbo"

download_whisper_models() {
    info "Скачиваю модель Whisper ASR (${WHISPER_REPO})..."
    local CACHE_DIR="data/hf-cache"
    mkdir -p "$CACHE_DIR/hub"

    # Проверка: если модель уже скачана — пропускаем.
    # compgen, а не [[ -f ...*... ]]: внутри [[ ]] шаблон не раскрывается, поэтому
    # прежняя проверка была ложной всегда и модель «скачивалась» каждый деплой.
    # Смотрим hub/ (то, что видит контейнер) и корень кэша (старые установки).
    if compgen -G "$CACHE_DIR/hub/$WHISPER_CACHE_NAME/snapshots/*/model.bin" >/dev/null \
        || compgen -G "$CACHE_DIR/$WHISPER_CACHE_NAME/snapshots/*/model.bin" >/dev/null; then
        info "Модель Whisper уже скачана."
        return 0
    fi

    # Скачивание в Docker-контейнере (без установки на хост)
    info "Скачиваю ~1.5 ГБ — это может занять несколько минут..."
    docker run --rm \
        -v "$(pwd)/$CACHE_DIR:/cache" \
        python:3.13-slim \
        bash -c "
pip install -q --disable-pip-version-check --root-user-action=ignore huggingface_hub && python3 -c '
from huggingface_hub import snapshot_download
import sys
try:
    path = snapshot_download(
        \"${WHISPER_REPO}\",
        cache_dir=\"/cache/hub\",
        ignore_patterns=[\"*.h5\", \"*.ot\", \"*.msgpack\"]
    )
    print(f\"OK: скачано в {path}\")
except Exception as e:
    print(f\"Ошибка: {e}\")
    sys.exit(1)
'
" && info "Модель Whisper успешно скачана." || warn "Не удалось скачать модель Whisper. ASR будет недоступен."
}

# ── Определение CUDA и выбор совместимых образов ──
detect_cuda() {
    CUDA_VERSION_SD=""
    UBUNTU_VERSION_SD=""
    # Зафиксированная версия llama-swap (v284): плавающие теги :cuda/:cuda13
    # переезжают с каждым релизом апстрима, и крупные изменения формата
    # (например, макро-движок v243) ломают развёртывание. Обновляем осознанно.
    LLAMA_SWAP_IMAGE="ghcr.io/mostlygeek/llama-swap:v284-cuda-b13499"
    LLAMA_SWAP_DISABLE_REQUIRE=0
    LTX_DISABLE_REQUIRE=0
    SD_DISABLE_REQUIRE=0
    GPU_SUPPORTED=1

    if ! command -v nvidia-smi &>/dev/null; then
        return 0
    fi

    local cuda_full cuda_major cuda_minor
    cuda_full=$(nvidia-smi 2>/dev/null | grep -oP 'CUDA Version: \K[0-9.]+' | head -1 || true)
    if [[ -z "$cuda_full" ]]; then
        return 0
    fi
    cuda_major="${cuda_full%%.*}"
    cuda_minor="${cuda_full#*.}"
    cuda_minor="${cuda_minor%%.*}"

    if [[ "$cuda_major" -ge 13 ]]; then
        CUDA_VERSION_SD="13.0.1"; UBUNTU_VERSION_SD="24.04"
        LLAMA_SWAP_IMAGE="ghcr.io/mostlygeek/llama-swap:v284-cuda13-b13499"
        info "CUDA драйвер ${cuda_full}: использую CUDA 13 образы (штатное развертывание)."
    elif [[ "$cuda_major" -eq 12 && "$cuda_minor" -ge 8 ]]; then
        CUDA_VERSION_SD="12.8.1"; UBUNTU_VERSION_SD="24.04"
        info "CUDA драйвер ${cuda_full}: использую CUDA 12.8 образы (штатное развертывание)."
    elif [[ "$cuda_major" -eq 12 && "$cuda_minor" -ge 6 ]]; then
        CUDA_VERSION_SD="12.6.3"; UBUNTU_VERSION_SD="24.04"
        LLAMA_SWAP_DISABLE_REQUIRE=1
        info "CUDA драйвер ${cuda_full}: нештатное развертывание (драйвер ниже CUDA 12.8)."
        warn "Требования NVIDIA к образам будут отключены (NVIDIA_DISABLE_REQUIRE=1); благодаря совместимости minor-версий CUDA 12.x встроенные библиотеки работают на этом драйвере."
    elif [[ "$cuda_major" -eq 12 && "$cuda_minor" -ge 4 ]]; then
        CUDA_VERSION_SD="12.4.1"; UBUNTU_VERSION_SD="22.04"
        LLAMA_SWAP_DISABLE_REQUIRE=1
        info "CUDA драйвер ${cuda_full}: нештатное развертывание (драйвер ниже CUDA 12.8)."
        warn "Требования NVIDIA к образам будут отключены (NVIDIA_DISABLE_REQUIRE=1); благодаря совместимости minor-версий CUDA 12.x встроенные библиотеки работают на этом драйвере."
    elif [[ "$cuda_major" -eq 12 && "$cuda_minor" -ge 2 ]]; then
        CUDA_VERSION_SD="12.2.2"; UBUNTU_VERSION_SD="22.04"
        LLAMA_SWAP_DISABLE_REQUIRE=1
        LTX_DISABLE_REQUIRE=1
        SD_DISABLE_REQUIRE=1
        info "CUDA драйвер ${cuda_full}: минимальный поддерживаемый драйвер (CUDA 12.2), нештатное развертывание."
        warn "Требования NVIDIA к образам будут отключены (NVIDIA_DISABLE_REQUIRE=1) для llama-swap, LTX-Video и sd.cpp."
        warn "Проверено пользователями на RTX 3090 + CUDA 12.2: весь стек (чат, рассуждения, генерация изображений и видео) работает благодаря совместимости minor-версий CUDA 12.x."
    else
        GPU_SUPPORTED=0
        warn "Драйвер CUDA ${cuda_full} ниже минимальной поддерживаемой версии (CUDA 12.2)."
        warn "FLAI переключится в режим только CPU. Для ускорения на GPU обновите драйвер NVIDIA минимум до CUDA 12.2 (драйвер 525.60.13+):"
        warn "  https://www.nvidia.com/Download/index.aspx"
    fi

    export CUDA_VERSION_SD UBUNTU_VERSION_SD LLAMA_SWAP_IMAGE \
           LLAMA_SWAP_DISABLE_REQUIRE LTX_DISABLE_REQUIRE SD_DISABLE_REQUIRE GPU_SUPPORTED
}

profile_once() {
    case " $PROFILES " in
        *" --profile $1 "*) ;;
        *) PROFILES="$PROFILES --profile $1" ;;
    esac
}

env_key_active() {
    grep -qE "^${1}=.+" .env 2>/dev/null
}

env_key_true() {
    grep -qE "^${1}=(true|1|yes|TRUE|YES)$" .env 2>/dev/null
}

# ── Определение стека (COMPOSE_FILE, PROFILES) ──
resolve_stack() {
    PROFILES=""
    [[ "$WITH_IMAGE_GEN" == "true" ]] && PROFILES="$PROFILES --profile with-image-gen"
    [[ "$VOICE_BACKEND" == "piper" ]]  && PROFILES="$PROFILES --profile with-voice-piper"
    [[ "$VOICE_BACKEND" == "kokoro" ]] && PROFILES="$PROFILES --profile with-voice-kokoro"
    [[ "$WITH_RAG" == "true" ]]    && PROFILES="$PROFILES --profile with-rag"
    if [[ "$WITH_VIDEO" == "true" ]]; then
        if [[ "$VIDEO_BACKEND" == "wan" ]]; then
            PROFILES="$PROFILES --profile with-video-wan"
        else
            PROFILES="$PROFILES --profile with-video"
        fi
    fi
    [[ "$WITH_SLM" == "true" ]]    && PROFILES="$PROFILES --profile with-slm"
    [[ "$WITH_SEARCH" == "true" ]] && PROFILES="$PROFILES --profile with-search"
    [[ "$WITH_CRAWLER" == "true" ]] && PROFILES="$PROFILES --profile with-crawler"
    [[ "$WITH_NET_TOOLS" == "true" ]] && PROFILES="$PROFILES --profile with-net-tools"
    [[ "$WITH_MUSIC" == "true" ]] && PROFILES="$PROFILES --profile with-music"
    [[ "$WITH_STEMS" == "true" ]] && PROFILES="$PROFILES --profile with-stems"
    [[ "$WITH_SVG_TRACE" == "true" ]] && PROFILES="$PROFILES --profile with-svg-trace"
    [[ "$WITH_DOCLING" == "true" ]] && PROFILES="$PROFILES --profile with-docling"
    [[ "$WITH_CODE_INTERPRETER" == "true" ]] && PROFILES="$PROFILES --profile with-code-interpreter"
    [[ "$WITH_VIDEO_UNDERSTAND" == "true" ]] && PROFILES="$PROFILES --profile with-video-understand"

    # Платформа: --platform/--gpu-*, иначе FLAI_PLATFORM из окружения, иначе автоопределение.
    local platform="${FLAI_PLATFORM:-auto}"
    if [[ "$platform" == "auto" ]]; then
        if command -v nvidia-smi &>/dev/null; then
            platform="nvidia"
        elif [[ -d /sys/module/amdgpu ]] || command -v rocm-smi &>/dev/null; then
            platform="amd"
        elif command -v vulkaninfo &>/dev/null; then
            platform="intel"
        else
            platform="cpu"
        fi
    fi

    case "$platform" in
        cpu)
            COMPOSE_FILE="docker-compose.cpu.yml"
            info "Платформа: CPU — используется CPU compose файл (GPU не требуется)."
            ;;
        nvidia)
            COMPOSE_FILE="docker-compose.gpu.yml"
            detect_cuda
            if [[ "${GPU_SUPPORTED:-1}" != "1" ]]; then
                COMPOSE_FILE="docker-compose.cpu.yml"
                platform="cpu"
                info "GPU присутствует, но драйвер CUDA ниже 12.2 — переключение в режим CPU."
            else
                info "Платформа: NVIDIA (CUDA) — используется GPU compose файл."
            fi
            ;;
        amd|intel)
            COMPOSE_FILE="docker-compose.gpu-${platform}.yml"
            warn "Платформа ${platform} (Vulkan) — ЭКСПЕРИМЕНТАЛЬНО: на реальном оборудовании не проверялась."
            warn "На ${platform} генерация изображений, видео и распознавание речи работают на CPU."
            ;;
        *)
            error "Неизвестная платформа '${platform}'. Допустимо: auto, nvidia, amd, intel, cpu."
            exit 1
            ;;
    esac

    if [[ "$ENV_EXISTED" == "true" && "$STRICT_STACK" != "true" ]]; then
        # An additive update keeps the services the existing .env runs. Restore
        # their profiles from the last deployment record, then supplement from
        # active .env keys (covers installs made before the state file existed).
        if [[ -f "$DEPLOY_STATE_FILE" ]]; then
            local saved_profiles saved_tokens token
            saved_profiles=$(state_value PROFILES || true)
            read -r -a saved_tokens <<< "$saved_profiles"
            for token in "${saved_tokens[@]}"; do
                case "$token" in
                    with-slm) env_key_active MEMORY_EMBED_URL && profile_once "$token" ;;
                    with-search) env_key_active SEARXNG_URL && profile_once "$token" ;;
                    with-crawler) env_key_true CRAWL_ENABLED && profile_once "$token" ;;
                    with-net-tools) env_key_true NET_TOOLS_ENABLED && profile_once "$token" ;;
                    with-voice-piper) env_key_active PIPER_URL && profile_once "$token" ;;
                    with-voice-kokoro) env_key_active KOKORO_URL && profile_once "$token" ;;
                    with-music) env_key_active MUSIC_URL && profile_once "$token" ;;
                    with-stems) env_key_active STEM_SEPARATION_URL && profile_once "$token" ;;
                    with-svg-trace) env_key_active SVG_TRACE_URL && profile_once "$token" ;;
                    with-docling) env_key_true DOCLING_ENABLED && env_key_active DOCLING_URL && profile_once "$token" ;;
                    with-code-interpreter) env_key_true CODE_INTERPRETER_ENABLED && env_key_active CODE_INTERPRETER_URL && profile_once "$token" ;;
                    with-video-understand) env_key_active WEMM_VIDEO_URL && profile_once "$token" ;;
                    with-video|with-video-wan)
                        if [[ "${VIDEO_FLAG_EXPLICIT:-false}" != "true" ]]; then profile_once "$token"; fi ;;
                    with-image-gen|with-rag) profile_once "$token" ;;
                esac
            done
        fi
        if [[ "${VIDEO_FLAG_EXPLICIT:-false}" != "true" && "$VIDEO_BACKEND" == "wan" ]]; then
            env_key_active WAN_VIDEO_URL && profile_once with-video-wan
        fi
        env_key_active SEARXNG_URL && profile_once with-search
        env_key_true CRAWL_ENABLED && profile_once with-crawler
        env_key_true NET_TOOLS_ENABLED && profile_once with-net-tools
        env_key_active MEMORY_EMBED_URL && profile_once with-slm
        env_key_active PIPER_URL && profile_once with-voice-piper
        env_key_active KOKORO_URL && profile_once with-voice-kokoro
        env_key_active MUSIC_URL && profile_once with-music
        env_key_active STEM_SEPARATION_URL && profile_once with-stems
        env_key_active SVG_TRACE_URL && profile_once with-svg-trace
        env_key_true DOCLING_ENABLED && env_key_active DOCLING_URL && profile_once with-docling
        env_key_true CODE_INTERPRETER_ENABLED && env_key_active CODE_INTERPRETER_URL && profile_once with-code-interpreter
        env_key_active WEMM_VIDEO_URL && profile_once with-video-understand
        if command -v docker >/dev/null 2>&1; then
            local running_containers
            running_containers=$(docker ps --format '{{.Names}}' 2>/dev/null || true)
            grep -qx 'flai-qdrant' <<< "$running_containers" && profile_once with-rag
            grep -qx 'flai-sd' <<< "$running_containers" && profile_once with-image-gen
            grep -qx 'flai-ltxvideo' <<< "$running_containers" && [[ "${VIDEO_FLAG_EXPLICIT:-false}" != "true" ]] && profile_once with-video
        fi
    fi

    # Выбор платформы пишем в .env: внутри контейнера нет ни rocm-smi, ни
    # vulkaninfo, поэтому приложение доверяет значению, а пробы остаются
    # запасным путём для запуска на голом железе.
    set_env_key_value FLAI_PLATFORM "$platform"
    FLAI_PLATFORM="$platform"

    if [[ "$VIDEO_BACKEND" == "wan" && ( "$COMPOSE_FILE" == *cpu.yml || "$COMPOSE_FILE" == *amd.yml || "$COMPOSE_FILE" == *intel.yml ) ]]; then
        error "Wan 2.2 требует GPU: 5-секундный клип 480p на CPU идёт ~90 минут и не влезает в RAM контейнера."
        error "На CPU используйте --with-video (LTX-Video) или WAN_VIDEO_ALLOW_CPU=1 в .env, чтобы попробовать всё равно."
        exit 1
    fi

    if [[ "$WITH_MUSIC" == "true" && "$COMPOSE_FILE" == *cpu.yml ]]; then
        local ram_gb disk_gb
        ram_gb=$(awk '/MemTotal/{printf "%.0f", $2/1048576}' /proc/meminfo 2>/dev/null || echo "0")
        disk_gb=$(df -Pk /home 2>/dev/null | awk 'NR==2{printf "%.0f", $4/1048576}')
        if [[ "${ram_gb:-0}" -lt 30 || "${disk_gb:-0}" -lt 25 ]]; then
            warn "Музыка на CPU: RAM ${ram_gb} ГБ, свободно ${disk_gb} ГБ — ниже рекомендуемых 30 ГиБ и 25 ГБ."
            warn "Песня занимает ~15 ГБ RAM и идёт 4–5 минут: возможны swap и очень долгие ответы."
            warn "Образ 11,8 ГБ и веса 11 ГБ могут не поместиться на диск."
        else
            warn "Музыка на CPU: RAM ${ram_gb} ГБ и ${disk_gb} ГБ свободного диска — достаточно."
        fi
        warn "Не запускайте генерацию видео и музыки одновременно: ~17 ГБ + ~15 ГБ RAM."
    fi
}

# ── Подсказки по запуску (показываются ДО сборки) ──
show_start_hints() {
    echo ""
    echo "============================================"
    info "Подсказки по запуску:"
    echo "============================================"
    echo "  Веб-интерфейс: http://localhost:5000"
    echo "  Здоровье:      http://localhost:5000/health"
    echo ""
    echo "  Настройки:     значения из Админ-панель → Настройки хранятся в базе"
    echo "                и перекрывают .env; флаги выше по-прежнему правят .env."
    echo ""
    echo "  Как начать:"
    echo "  1. Откройте интерфейс в браузере: http://localhost:5000 (в сети — http://<IP-сервера>:5000)"
    echo "  2. Установите пароль администратора:"
    echo "       docker exec flai-web flask admin-password ВашНадёжныйПароль"
    echo "  3. Войдите как admin на странице входа"
    echo ""
    echo "  Полезные команды:"
    echo "  Запуск:     docker compose -f $COMPOSE_FILE$PROFILES up -d"
    echo "  Логи:       docker compose -f $COMPOSE_FILE logs -f"
    echo "  Остановка:  ./deploy-ru.sh --down   (и сайдкар камеры)"
    echo "============================================"
}

# ── Остановка всего стека ──
# `docker compose down` покрывает только один compose-проект, поэтому сайдкар камеры
# (свой проект в services/room-snapshot-api) и всё запущенное вручную переживают его.
# Эта пара функций останавливает и то, и другое и сообщает, что осталось.
resolve_compose_file_for_down() {
    local platform="${FLAI_PLATFORM:-}"
    if [[ -z "$platform" ]]; then
        platform=$(grep -E '^FLAI_PLATFORM=' .env 2>/dev/null | tail -1 | cut -d= -f2- | tr -d '"'"'"' ')
    fi
    if [[ -z "$platform" ]]; then
        if command -v nvidia-smi &>/dev/null; then
            platform="nvidia"
        elif [[ -d /sys/module/amdgpu ]] || command -v rocm-smi &>/dev/null; then
            platform="amd"
        elif command -v vulkaninfo &>/dev/null; then
            platform="intel"
        else
            platform="cpu"
        fi
    fi
    case "$platform" in
        cpu)   COMPOSE_FILE="docker-compose.cpu.yml" ;;
        amd)   COMPOSE_FILE="docker-compose.gpu-amd.yml" ;;
        intel) COMPOSE_FILE="docker-compose.gpu-intel.yml" ;;
        *)     COMPOSE_FILE="docker-compose.gpu.yml" ;;
    esac
}

stop_stack() {
    info "Остановка стека FLAI ($COMPOSE_FILE)..."
    docker compose -f "$COMPOSE_FILE" --profile "*" down --remove-orphans 2>/dev/null \
        || warn "Основной стек остановился не полностью — проверьте 'docker ps'."

    local cam_file="services/room-snapshot-api/docker-compose-local.yml"
    if [[ -f "$cam_file" ]] && [[ -n "$(docker compose -f "$cam_file" ps -q 2>/dev/null)" ]]; then
        info "Остановка сайдкара камеры (это отдельный compose-проект)..."
        docker compose -f "$cam_file" down --remove-orphans 2>/dev/null || true
    fi

    local left
    left=$(docker ps -a --format '{{.Names}}' | grep -E '^flai-' || true)
    if [[ -n "$left" ]]; then
        warn "Эти контейнеры flai-* не принадлежат ни одному проекту, запущенному отсюда, и оставлены как есть:"
        echo "$left" | sed 's/^/    /'
        warn "Остановить один: docker stop <имя>"
    else
        info "FLAI остановлен — ни одного контейнера flai-* не осталось."
    fi
}

# ── Сборка и запуск ──
pull_prebuilt_images() {
    local registry="$1"
    info "Загружаю готовые образы из $registry (тег $IMAGE_TAG)..."
    FLAI_IMAGE_REGISTRY="$registry" FLAI_IMAGE_TAG="$IMAGE_TAG" \
        docker compose -f "$COMPOSE_FILE" $PROFILES pull
}

build_and_launch() {
    # Определяем уровень VRAM (только в режиме GPU)
    local VRAM_MB=0
    if [[ "$COMPOSE_FILE" == "docker-compose.gpu.yml" ]] && command -v nvidia-smi &>/dev/null; then
        VRAM_MB=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d ' ')
        if [[ "$VRAM_MB" -ge 16000 ]]; then
            info "VRAM: ${VRAM_MB}MB (уровень: 16GB+) — полная производительность; модель по умолчанию выбирается по VRAM и RAM"
        elif [[ "$VRAM_MB" -ge 12000 ]]; then
            info "VRAM: ${VRAM_MB}MB (уровень: 12GB) — хорошая посадка; модель по умолчанию выбирается по VRAM и RAM"
        elif [[ "$VRAM_MB" -ge 8000 ]]; then
            info "VRAM: ${VRAM_MB}MB (уровень: 8GB) — тесно; пара по умолчанию работает с частичным CPU offload"
        else
            warn "VRAM: ${VRAM_MB}MB — менее 8GB минимума. Производительность будет сильно ограничена."
        fi
    elif [[ "$COMPOSE_FILE" == "docker-compose.cpu.yml" ]]; then
        info "Режим только CPU — производительность зависит от ядер CPU и объёма RAM."
    fi

    # Удаляем старые контейнеры во избежание конфликтов
    info "Останавливаю старые контейнеры (если есть)..."
    docker compose -f "$COMPOSE_FILE" --profile "*" down --remove-orphans 2>/dev/null || true

    export FLAI_IMAGE_TAG="$IMAGE_TAG"
    export FLAI_IMAGE_REGISTRY="$IMAGE_REGISTRY"
    if [[ "$FORCE_BUILD" != "true" ]]; then
        if pull_prebuilt_images "$IMAGE_REGISTRY"; then
            info "Готовые образы загружены (тег $IMAGE_TAG)."
        else
            warn "Готовые образы недоступны в $IMAGE_REGISTRY — пробую зеркало $IMAGE_MIRROR..."
            if pull_prebuilt_images "$IMAGE_MIRROR"; then
                export FLAI_IMAGE_REGISTRY="$IMAGE_MIRROR"
                info "Готовые образы загружены из зеркала (тег $IMAGE_TAG)."
            else
                warn "Готовые образы недоступны в обоих registry — собираю локально."
                FORCE_BUILD=true
            fi
        fi
    fi
    if [[ "$FORCE_BUILD" == "true" ]]; then
        info "Собираю Docker-образы локально..."
        docker compose -f "$COMPOSE_FILE" $PROFILES build
    fi

    # Компилируем .mo ДО первого старта: bind-mount ./translations скрывает .mo,
    # вшитые в образ, поэтому свежий клон не имеет скомпилированных каталогов и
    # UI (футер, подписи, переключение языка) рендерится без переводов.
    # Flask-Babel читает каталоги при старте, поэтому компиляция после старта
    # потребовала бы перезапуска web — делаем заранее.
    info "Компилирую переводы (.mo)..."
    if command -v pybabel &>/dev/null; then
        pybabel compile -d translations --use-fuzzy 2>&1 | tail -1 || true
    else
        info "pybabel не найден на хосте — скомпилирую в веб-контейнере."
    fi

    info "Запускаю сервисы..."
    docker compose -f "$COMPOSE_FILE" $PROFILES up -d

    info "Ожидаю запуск сервисов..."
    sleep 10

    # Fallback: если pybabel на хосте не было — компилируем в контейнере
    # (запись идёт через bind-mount). Каталоги .mo теперь хранятся в git,
    # поэтому при первом клоне они уже есть; этот шаг обновляет их,
    # если .po на хосте изменились. Цикл повторов защищает от окна
    # после `up -d`, когда контейнер ещё не готов.
    if ! command -v pybabel &>/dev/null; then
        local compiled=0
        local err=""
        for _attempt in 1 2 3 4 5; do
            err=$(docker exec flai-web pybabel compile -d /app/translations 2>&1) && compiled=1 && break
            info "Контейнер ещё не готов, повтор через 3 сек..."
            sleep 3
        done
        if [[ "$compiled" == "1" ]]; then
            info "Переводы скомпилированы в контейнере — перезапускаю flai-web..."
            docker restart flai-web
            sleep 10
        else
            warn "Не удалось скомпилировать переводы в контейнере:"
            warn "  $err"
            warn "Интерфейс может остаться на английском — запустите: pybabel compile -d translations"
        fi
    fi

    # Проверка: каталоги .mo должны существовать И быть валидными. pybabel
    # пишет .mo на месте, поэтому прерванная компиляция оставляет файл нулевой
    # длины — и тогда КАЖДАЯ страница на этом языке отвечает 500 (gettext падает
    # на разборе файла). Найденный пустой/битый каталог пересобираем.
    local mo_broken=0
    for LOC in en ru; do
        local mo="translations/$LOC/LC_MESSAGES/messages.mo"
        local magic=""
        [[ -f "$mo" ]] && magic=$(head -c 4 "$mo" 2>/dev/null | od -An -tx1 | tr -d ' \n')
        if [[ "$magic" != "de120495" ]]; then
            mo_broken=1
            warn "Каталог $LOC повреждён или отсутствует (${mo}) — пересобираю."
        fi
    done
    if [[ "$mo_broken" == "1" ]]; then
        pybabel compile -d translations 2>&1 | tail -2 || true
        for LOC in en ru; do
            local mo="translations/$LOC/LC_MESSAGES/messages.mo"
            local magic=""
            [[ -f "$mo" ]] && magic=$(head -c 4 "$mo" 2>/dev/null | od -An -tx1 | tr -d ' \n')
            if [[ "$magic" != "de120495" ]]; then
                error "Не удалось собрать translations/$LOC/LC_MESSAGES/messages.mo — интерфейс на этом языке будет отдавать 500. Запустите: pybabel compile -d translations"
            fi
        done
    fi

    local STATUS
    STATUS=$(curl -s http://localhost:5000/health 2>/dev/null | python3 -c "import sys,json; print(json.load(sys.stdin).get('status','unknown'))" 2>/dev/null || echo "недоступен")
    if [[ "$STATUS" == "ok" ]]; then
        info "FLAI v14.3 запущен! Откройте http://localhost:5000 в браузере."
    else
        warn "Проверка здоровья: $STATUS — проверьте 'docker compose logs' для деталей."
    fi
}

# ── Тесты ──
run_tests() {
    info "Запускаю тесты..."
    pip install -e ".[test]" -q --disable-pip-version-check --root-user-action=ignore 2>/dev/null || pip install -r requirements.txt -q --disable-pip-version-check --root-user-action=ignore 2>/dev/null
    pytest --tb=short -q 2>&1 || warn "Некоторые тесты не прошли — проверьте вывод выше."
}

# ── Справка ──
usage() {
    cat <<'USAGE'
FLAI v14.3 — Скрипт развёртывания

Использование: ./deploy-ru.sh [ОПЦИИ]

Опции:
  --with-voice        Развернуть Whisper ASR + TTS (бэкенд Piper, выбор по умолчанию)
  --with-voice-piper  Развернуть Whisper ASR + Piper TTS (то же, что --with-voice)
  --with-voice-kokoro Развернуть Whisper ASR + Kokoro TTS (лучше качество, ~6 ГБ RAM)
                      (взаимоисключающ с --with-voice-piper)
  --with-rag          Развернуть Qdrant для RAG (поиск по документам)
  --with-image-gen    Развернуть stable-diffusion.cpp для генерации/редактирования
                      (по умолчанию: отключено, используйте этот флаг для включения)
  --with-video        Развернуть LTX-Video (быстрый бэкенд, клипы до 10 с)
  --with-video-wan    Развернуть Wan 2.2 TI2V 5B (качественный бэкенд, клипы 5 с)
                      (взаимоисключающе с --with-video; требуется GPU)
  --with-net-tools    Развернуть контейнер сетевой диагностики (dig, whois, ping,
                      mtr, nmap, iperf3); инструменты выдаются пользователю в панели
  --with-search       Развернуть SearXNG для веб-поиска (по умолчанию: выключено)
  --with-crawler      Развернуть Crawl4AI для глубокого чтения сайтов (по умолчанию: выключено)
  --with-music        Развернуть генерацию музыки ACE-Step 1.5 (песни по тексту)
                      (контейнер flai-music; ~11 ГБ весов при первом запуске)
  --with-stems        Развернуть разделение дорожек Demucs (вокал / аккомпанемент)
  --with-svg-trace    Развернуть перевод изображений в SVG (Unlimited-SVG, CPU-сайдкар)
  --with-docling      Развернуть сайдкар Docling (структурный разбор PDF/DOCX)
  --with-code-interpreter  Развернуть песочницу run_python (pandas/matplotlib/openpyxl)
  --with-video-understand  Развернуть понимание видео (WeMM-Video 2B, GPU-сайдкар)
  --with-slm          Развернуть лёгкий CPU-сайдкар эмбеддингов
                      для семантической долговременной памяти (по умолчанию: включён)
  --without-slm       Не разворачивать сайдкар эмбеддингов (только лексический recall)
  --cpu               Принудительный режим только CPU (GPU не требуется)
  --gpu-nvidia        Платформа NVIDIA/CUDA (по умолчанию, если найден nvidia-smi)
  --gpu-amd           Платформа AMD (Vulkan) — ЭКСПЕРИМЕНТАЛЬНО, не проверялась
  --gpu-intel         Платформа Intel (Vulkan) — ЭКСПЕРИМЕНТАЛЬНО, не проверялась
  --platform=ИМЯ      То же одной опцией: auto|nvidia|amd|intel|cpu
  --build             Собрать образы всех сервисов локально вместо загрузки
                      готовых (по умолчанию — загрузка из GHCR с зеркалом
                      Docker Hub как запасным вариантом)

Переключение между GPU и CPU происходит мгновенно (без пересборки): образы
тегируются по бэкенду (flai-sd_cpp:cuda/cpu, flai-ltxvideo:cuda/cpu) и
сосуществуют локально. Просто повторно запустите ./deploy-ru.sh (GPU) или
./deploy-ru.sh --cpu (CPU) для переключения.
  --models=auto       Скачать только модели по умолчанию для ЭТОГО оборудования
  --models=none       Не скачивать модели; выбрать их в Admin -> Model Hub
                      (также принимается как --no-models)
  --download-models   Синоним --models=auto
  --run-tests         Запустить тесты после развёртывания
  --down              Остановить стек и выйти (основной compose-проект и сайдкар
                      камеры); сообщает о контейнерах flai-*, запущенных не отсюда
  --rollback          Вернуть предыдущий тег образов после обязательной резервной
                      копии базы; база молча не откатывается
  --two-models        Оставить две модели (мультимодальная + рассуждающая) вместо
                      одной универсальной, даже там, где одна помещается
  --skip-disk-check   Продолжить несмотря на оценку диска. Оценка считает полную
                      установку; при обновлении большая часть уже на диске, поэтому
                      остаток может поместиться там, где полная цифра — нет.
                      Свободное место и оценка всё равно печатаются.
  --strict-stack      При существующем .env выключить необязательные сервисы, которых
                      нет в этом запуске (по умолчанию они остаются включёнными, чтобы
                      обновление без исходных флагов не отключало функции)
  --help, -h          Показать эту справку

Размеры скачиваемых моделей (примерно):
  llama.cpp (auto скачивает ОДИН набор по умолчанию):
    24+ ГБ VRAM, 32+ ГБ RAM  Qwen4-35B GSQ-RCO IQ3_XXS + mmproj  ~15 ГБ + ~11 ГБ таблица + ~1 ГБ
    16 ГБ VRAM, 32+ ГБ RAM   Qwen4-35B GSQ-RCO IQ3_XXS + mmproj  ~15 ГБ + ~11 ГБ таблица + ~1 ГБ
    24+ ГБ VRAM, <32 ГБ RAM  Qwen3.6-35B UD-Q4_K_M + mmproj       ~21 ГБ + 0,9 ГБ
    16 ГБ VRAM, <32 ГБ RAM   Qwen3.6-35B UD-IQ3_XXS + mmproj      ~13 ГБ + 0,9 ГБ
    12 ГБ VRAM               Qwen3.6-35B UD-Q2_K_XL + mmproj      ~12 ГБ + 0,9 ГБ
    8 ГБ VRAM                Qwen3VL-4B + Qwen3.6 Q2 + проекторы  ~2,5 + 12 + 1,5 ГБ
    CPU >=15 ГБ RAM          Qwen3.6-35B UD-Q2_K_XL + mmproj      ~12 ГБ + 0,9 ГБ
    CPU <15 ГБ RAM           Qwen3VL-4B + gpt-oss-20b             ~2,5 + 12 ГБ
    bge-m3 Q8_0 (эмбеддинги)                               ~1,5 ГБ
    bge-reranker-v2-m3 Q4_K_M                              ~0,4 ГБ
  Генерация изображений (Z-Image Turbo) ~6,5 ГБ
  Редактирование (Flux.2 Klein 4B)    ~5 ГБ
  Видео (LTX-Video 2B)                ~5,9 ГБ
  Видео (Wan 2.2 TI2V 5B)             ~3,4 ГБ (Q4_K_M GGUF)
  Wan VAE + энкодер umt5-xxl          ~1,4 ГБ + ~6 ГБ
  T5 text encoder (PixArt T5-XXL)     ~18 ГБ (на диске, float32)
  TTS (Piper)                         ~0,2 ГБ
  TTS (Kokoro)                        ~1 ГБ
  Модель эмбеддингов памяти (ONNX)    ~0,2 ГБ (предзагружается при сборке)
USAGE
}

# ── Разбор аргументов ──
VOICE_PIPER=false
VOICE_KOKORO=false
WITH_RAG=false
WITH_IMAGE_GEN=false
WITH_VIDEO=false
WITH_MUSIC=false
WITH_STEMS=false
WITH_SVG_TRACE=false
WITH_DOCLING=false
WITH_CODE_INTERPRETER=false
WITH_VIDEO_UNDERSTAND=false
WITH_SLM=true
SLM_FLAG_SET=false
WITH_SEARCH=false
WITH_CRAWLER=false
WITH_NET_TOOLS=false
DOWNLOAD_MODELS=false
MODELS_MODE="ask"
RUN_TESTS=false
DOWN=false
ROLLBACK=false
TWO_MODELS=false
STRICT_STACK=false
VIDEO_FLAG_EXPLICIT=false
SKIP_DISK_CHECK=false
ENV_EXISTED=false
FLAI_PLATFORM="${FLAI_PLATFORM:-}"
PROFILES=""
FORCE_BUILD=false
IMAGE_REGISTRY="${FLAI_IMAGE_REGISTRY:-ghcr.io/barval}"
IMAGE_MIRROR="${FLAI_IMAGE_MIRROR:-docker.io/barval}"
DEFAULT_IMAGE_VERSION=$(sed -n 's/^APP_VERSION = "\([0-9.]*\)".*/\1/p' app/config.py 2>/dev/null | head -1 || true)
IMAGE_TAG="${FLAI_IMAGE_TAG:-${DEFAULT_IMAGE_VERSION:-14.3}}"

for arg in "$@"; do
    case "$arg" in
        --with-voice|--with-voice-piper) VOICE_PIPER=true ;;
        --with-voice-kokoro)             VOICE_KOKORO=true ;;
        --with-rag)                      WITH_RAG=true ;;
        --with-image-gen)                WITH_IMAGE_GEN=true ;;
        --with-video)                    WITH_VIDEO=true; VIDEO_USE_LTX=true; VIDEO_FLAG_EXPLICIT=true ;;
        --with-video-wan)                WITH_VIDEO=true; VIDEO_USE_WAN=true; VIDEO_FLAG_EXPLICIT=true ;;
        --with-music)                    WITH_MUSIC=true ;;
        --with-stems)                    WITH_STEMS=true ;;
        --with-svg-trace)                WITH_SVG_TRACE=true ;;
        --with-docling)                  WITH_DOCLING=true ;;
        --with-code-interpreter)         WITH_CODE_INTERPRETER=true ;;
        --with-video-understand)         WITH_VIDEO_UNDERSTAND=true ;;
        --with-slm)                      WITH_SLM=true; SLM_FLAG_SET=true ;;
        --without-slm)                   WITH_SLM=false; SLM_FLAG_SET=true ;;
        --with-search)                   WITH_SEARCH=true ;;
        --with-crawler)                  WITH_CRAWLER=true ;;
        --with-net-tools)                 WITH_NET_TOOLS=true ;;
        --cpu)                           FLAI_PLATFORM=cpu ;;
        --gpu-nvidia)                    FLAI_PLATFORM=nvidia ;;
        --gpu-amd)                       FLAI_PLATFORM=amd ;;
        --gpu-intel)                     FLAI_PLATFORM=intel ;;
        --platform=*)                    FLAI_PLATFORM="${arg#*=}" ;;
        --download-models)               MODELS_MODE=auto ;;
        --models=auto)                   MODELS_MODE=auto ;;
        --models=none|--no-models)       MODELS_MODE=none ;;
        --run-tests)                     RUN_TESTS=true ;;
        --down)                          DOWN=true ;;
        --rollback)                      ROLLBACK=true ;;
        --two-models)                    TWO_MODELS=true ;;
        --strict-stack)                  STRICT_STACK=true ;;
        --skip-disk-check)               SKIP_DISK_CHECK=true ;;
        --build)                          FORCE_BUILD=true ;;
        --help|-h)                       usage; exit 0 ;;
    esac
done

if [[ "$VOICE_PIPER" == "true" && "$VOICE_KOKORO" == "true" ]]; then
    error "--with-voice-piper и --with-voice-kokoro взаимоисключающие — выберите один бэкенд TTS."
    exit 1
fi

if [[ "${VIDEO_USE_WAN:-false}" == "true" && "${VIDEO_USE_LTX:-false}" == "true" ]]; then
    error "--with-video и --with-video-wan взаимоисключающие — выберите один видеобэкенд."
    exit 1
fi

VIDEO_BACKEND="ltx"
[[ "${VIDEO_USE_WAN:-false}" == "true" ]] && VIDEO_BACKEND="wan"

VOICE_BACKEND=""
[[ "$VOICE_PIPER" == "true" ]] && VOICE_BACKEND="piper"
[[ "$VOICE_KOKORO" == "true" ]] && VOICE_BACKEND="kokoro"

# ── Основной запуск ──
DEPLOY_STATE_FILE=".flai-deploy-state"

state_value() {
    local key="$1" file="${2:-$DEPLOY_STATE_FILE}"
    [[ -f "$file" ]] || return 1
    sed -n "s/^${key}=//p" "$file" | head -1
}

capture_previous_image_tag() {
    local running_image running_tag=""
    running_image=$(docker inspect --format '{{.Config.Image}}' flai-web 2>/dev/null || true)
    if [[ -n "$running_image" ]]; then
        running_tag="${running_image##*:}"
    fi
    if [[ -z "$running_tag" ]]; then
        running_tag=$(state_value IMAGE_TAG || true)
    fi
    if [[ -n "$running_tag" && "$running_tag" == "$IMAGE_TAG" ]]; then
        running_tag=""
    fi
    PREVIOUS_IMAGE_TAG="$running_tag"
}

save_deploy_state() {
    {
        printf 'PREVIOUS_IMAGE_TAG=%s\n' "${PREVIOUS_IMAGE_TAG:-}"
        printf 'IMAGE_TAG=%s\n' "$IMAGE_TAG"
        printf 'COMPOSE_FILE=%s\n' "$COMPOSE_FILE"
        printf 'PROFILES=%s\n' "$PROFILES"
    } > "$DEPLOY_STATE_FILE"
    if [[ -f .env ]]; then
        set_env_key_value FLAI_IMAGE_TAG "$IMAGE_TAG"
    fi
}

run_rollback() {
    local prev compose_file profiles current_tag pg_user pg_db dump
    if [[ ! -f "$DEPLOY_STATE_FILE" ]]; then
        error "Файл $DEPLOY_STATE_FILE не найден — сначала выполните развёртывание."
        exit 1
    fi
    prev=$(state_value PREVIOUS_IMAGE_TAG || true)
    compose_file=$(state_value COMPOSE_FILE || true)
    profiles=$(state_value PROFILES || true)
    current_tag=$(state_value IMAGE_TAG || true)
    if [[ -z "$prev" || "$prev" == "$current_tag" ]]; then
        error "В $DEPLOY_STATE_FILE не записан предыдущий тег образов."
        exit 1
    fi
    if [[ -z "$compose_file" || ! -f "$compose_file" ]]; then
        error "Откат невозможен: записанный compose-файл '$compose_file' отсутствует."
        exit 1
    fi
    mkdir -p backups
    pg_user=$(sed -n 's/^POSTGRES_USER=//p' .env 2>/dev/null | head -1)
    pg_db=$(sed -n 's/^POSTGRES_DB=//p' .env 2>/dev/null | head -1)
    pg_user="${pg_user:-flai}"
    pg_db="${pg_db:-flai}"
    if ! docker ps --format '{{.Names}}' 2>/dev/null | grep -qx 'flai-postgres'; then
        error "Безопасный откат невозможен: flai-postgres не запущен, обязательную резервную копию базы сделать нельзя."
        exit 1
    fi
    dump="backups/pre-rollback_$(date +%Y-%m-%d_%H-%M-%S).sql"
    info "Делаю резервную копию базы перед откатом: $dump"
    if ! docker exec flai-postgres pg_dump -U "$pg_user" -d "$pg_db" > "$dump"; then
        rm -f "$dump"
        error "Резервная копия базы перед откатом не удалась — откат отменён."
        exit 1
    fi
    if [[ ! -s "$dump" ]]; then
        error "Резервная копия базы пуста — откат отменён."
        exit 1
    fi
    warn "Откатываю образы ${current_tag:-unknown} -> $prev. База НЕ откатывается; если новая схема не читается старым кодом, явно восстановите копию выше."
    export FLAI_IMAGE_TAG="$prev"
    export FLAI_IMAGE_REGISTRY="${FLAI_IMAGE_REGISTRY:-ghcr.io/barval}"
    if ! docker compose -f "$compose_file" $profiles up -d; then
        error "Откат не смог запустить предыдущий тег — резервная копия: $dump."
        exit 1
    fi
    if [[ -f .env ]]; then
        set_env_key_value FLAI_IMAGE_TAG "$prev"
    fi
    {
        printf 'PREVIOUS_IMAGE_TAG=%s\n' "$current_tag"
        printf 'IMAGE_TAG=%s\n' "$prev"
        printf 'COMPOSE_FILE=%s\n' "$compose_file"
        printf 'PROFILES=%s\n' "$profiles"
    } > "$DEPLOY_STATE_FILE"
    info "Откат завершён: FLAI запущен на теге $prev (копия: $dump)."
}

# ── Мажорная миграция PostgreSQL ──
# Мажорный образ PostgreSQL (например, 18 -> 19) не запускается на прежнем
# каталоге данных. Снимаем дамп старой базы, архивируем старый том, запускаем
# новый образ на чистом томе и восстанавливаем дамп до старта стека.
postgres_volume_name() {
    local project
    project=$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' flai-postgres 2>/dev/null || true)
    if [[ -z "$project" || "$project" == "<no value>" ]]; then
        project=$(basename "$SCRIPT_DIR")
    fi
    printf '%s_postgres_data\n' "$project"
}

detect_postgres_image_major() {
    local major=""
    major=$(docker compose -f "$COMPOSE_FILE" config 2>/dev/null \
        | sed -n 's/^[[:space:]]*image:[[:space:]]*postgres:\([0-9][0-9]*\).*/\1/p' | head -1)
    if [[ -z "$major" ]]; then
        major=$(grep -hEo 'postgres:[0-9]+' "$COMPOSE_FILE" docker-compose.gpu.base.yml docker-compose.cpu.yml 2>/dev/null \
            | head -1 | cut -d: -f2)
    fi
    printf '%s\n' "$major"
}

detect_existing_postgres_major() {
    local volume="$1" helper_image="$2" versions major=""
    versions=$(docker run --rm --entrypoint sh -v "${volume}:/var/lib/postgresql:ro" "$helper_image" -c \
        'for f in /var/lib/postgresql/*/docker/PG_VERSION /var/lib/postgresql/data/PG_VERSION /var/lib/postgresql/PG_VERSION; do [ -f "$f" ] && printf "%s %s\n" "$f" "$(cat "$f")"; done' 2>/dev/null || true)
    [[ -n "$versions" ]] || return 1
    major=$(printf '%s\n' "$versions" | awk '{print $2}' | sort -n | tail -1)
    printf '%s\n' "$major"
}

migrate_postgres_major_if_needed() {
    local volume target_major old_major helper_image pg_user pg_db ts dump backup status attempt
    volume=$(postgres_volume_name)
    docker volume inspect "$volume" >/dev/null 2>&1 || return 0
    target_major=$(detect_postgres_image_major)
    [[ "$target_major" =~ ^[0-9]+$ ]] || return 0
    helper_image=$(docker inspect --format '{{.Config.Image}}' flai-postgres 2>/dev/null || true)
    if [[ -z "$helper_image" || "$helper_image" == "<no value>" ]]; then
        helper_image="postgres:${target_major}-alpine"
    fi
    old_major=$(detect_existing_postgres_major "$volume" "$helper_image" || true)
    [[ -n "$old_major" ]] || return 0
    [[ "$old_major" == "$target_major" ]] && return 0
    if (( old_major > target_major )); then
        error "Том PostgreSQL $volume содержит версию $old_major новее настроенной $target_major — понижение версии не поддерживается."
    fi
    info "Обнаружено мажорное обновление PostgreSQL: $old_major -> $target_major."
    pg_user=$(sed -n 's/^POSTGRES_USER=//p' .env 2>/dev/null | head -1)
    pg_db=$(sed -n 's/^POSTGRES_DB=//p' .env 2>/dev/null | head -1)
    pg_user="${pg_user:-flai}"
    pg_db="${pg_db:-flai}"
    if ! docker ps --format '{{.Names}}' 2>/dev/null | grep -qx 'flai-postgres'; then
        error "Данные PostgreSQL $old_major требуют миграции на $target_major, но flai-postgres не запущен. Запустите текущий стек, чтобы снять резервную копию, и повторите ./deploy-ru.sh."
    fi
    mkdir -p backups
    ts=$(date +%Y-%m-%d_%H-%M-%S)
    dump="backups/pre-pg-migration_${ts}.sql"
    backup="backups/postgres_data_pg${old_major}_${ts}.tar.gz"
    info "Снимаю резервную копию базы PostgreSQL $old_major в $dump..."
    if ! docker exec flai-postgres pg_dump -U "$pg_user" -d "$pg_db" > "$dump"; then
        rm -f "$dump"
        error "Резервное копирование PostgreSQL не удалось — прерываю до изменения тома."
    fi
    if [[ ! -s "$dump" ]]; then
        rm -f "$dump"
        error "Резервная копия PostgreSQL пуста — прерываю до изменения тома."
    fi
    info "Архивирую том PostgreSQL $old_major в $backup..."
    if ! docker run --rm --entrypoint tar -v "${volume}:/var/lib/postgresql:ro" "$helper_image" \
        czf - -C /var/lib/postgresql . > "$backup"; then
        rm -f "$backup"
        error "Не удалось архивировать старый том PostgreSQL — прерываю до остановки базы."
    fi
    if [[ ! -s "$backup" ]]; then
        rm -f "$backup"
        error "Архив старого тома PostgreSQL пуст — прерываю до остановки базы."
    fi
    info "Останавливаю web и PostgreSQL для замены тома данных..."
    docker stop flai-web flai-postgres >/dev/null 2>&1 || true
    docker rm flai-postgres >/dev/null 2>&1 || true
    docker volume rm "$volume" >/dev/null
    info "Запускаю чистый PostgreSQL $target_major и восстанавливаю дамп..."
    docker compose -f "$COMPOSE_FILE" up -d postgres
    status=""
    for attempt in $(seq 1 60); do
        status=$(docker inspect -f '{{.State.Health.Status}}' flai-postgres 2>/dev/null || true)
        [[ "$status" == "healthy" ]] && break
        sleep 2
    done
    if [[ "$status" != "healthy" ]]; then
        error "PostgreSQL $target_major не стал healthy — дамп в $dump, архив старого тома в $backup."
    fi
    if ! docker exec -i flai-postgres psql -v ON_ERROR_STOP=1 -U "$pg_user" -d "$pg_db" < "$dump" >/dev/null; then
        error "Не удалось восстановить дамп PostgreSQL — дамп в $dump, архив старого тома в $backup."
    fi
    info "PostgreSQL мигрировал на $target_major (дамп: $dump, старый том: $backup)."
}

resolve_models_mode() {
    if [[ "$MODELS_MODE" == "ask" ]]; then
        if [[ -t 0 ]]; then
            echo ""
            echo "Скачать модели по умолчанию для этого оборудования?"
            echo "  auto: только умолчания этого уровня (12-23 ГБ). Позже можно в Admin -> Model Hub."
            read -r -p "Скачивать модели? [Y/n] " answer
            case "$answer" in
                [nN]*) MODELS_MODE="none" ;;
                *)     MODELS_MODE="auto" ;;
            esac
        else
            MODELS_MODE="none"
        fi
    fi
    if [[ "$MODELS_MODE" == "auto" ]]; then
        DOWNLOAD_MODELS=true
        info "Модели: auto (только умолчания для этого оборудования)."
    else
        DOWNLOAD_MODELS=false
        info "Модели не скачиваются. Выберите их позже в Admin -> Model Hub."
    fi
}

main() {
    echo "============================================"
    echo "  FLAI v14.3 — Скрипт развёртывания"
    echo "============================================"
    echo ""

    check_prereqs

    if [[ "$DOWN" == "true" ]]; then
        resolve_compose_file_for_down
        stop_stack
        exit 0
    fi

    if [[ "$ROLLBACK" == "true" ]]; then
        run_rollback
        exit 0
    fi

    setup_dirs
    setup_env
    validate_env
    enable_env_features
    resolve_stack
    capture_previous_image_tag
    resolve_models_mode
    check_resources
    generate_llama_swap_config

    show_start_hints

    if [[ "$DOWNLOAD_MODELS" == "true" ]]; then
        download_llamacpp_models
        download_sd_cpp_models
        download_tts_models
        if [[ "$WITH_VIDEO_UNDERSTAND" == "true" ]]; then
            download_wemm_models
        fi
        if [[ "$WITH_VIDEO" == "true" ]]; then
            if [[ "$VIDEO_BACKEND" == "wan" ]]; then
                download_wan_video_models
            else
                download_ltx_video_models
            fi
        fi
        [[ "$VOICE_BACKEND" != "" ]] && download_whisper_models
    fi

    migrate_postgres_major_if_needed
    if build_and_launch; then
        save_deploy_state
    else
        warn "Сборка/запуск прерваны. Проверьте вывод выше и подсказки."
    fi

    if [[ "$RUN_TESTS" == "true" ]]; then
        run_tests
    fi

    echo ""
    echo "============================================"
    info "Развёртывание завершено!"
    echo "============================================"
    echo "  Веб-интерфейс: http://localhost:5000"
    echo "  Здоровье:      http://localhost:5000/health"
    echo ""
    echo "  Как начать:"
    echo "  1. Откройте интерфейс в браузере: http://localhost:5000 (в сети — http://<IP-сервера>:5000)"
    echo "  2. Установите свой пароль администратора:"
    echo "       docker exec flai-web flask admin-password ВашНадёжныйПароль"
    echo "  3. Войдите как admin на странице входа"
    echo ""
    echo "  Полезные команды:"
    echo "  Запуск:     docker compose -f $COMPOSE_FILE$PROFILES up -d"
    echo "  Логи:       docker compose -f $COMPOSE_FILE logs -f"
    echo "  Остановка:  ./deploy-ru.sh --down   (и сайдкар камеры)"
    echo "============================================"
}

main "$@"