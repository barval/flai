#!/usr/bin/env bash
# FLAI v14.3 — Single-Server Deployment Script

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# ── Colors ──
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
info()  { echo -e "${GREEN}[INFO]${NC} $1"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $1"; }
error() { echo -e "${RED}[ERROR]${NC} $1"; exit 1; }

# ── Prerequisites ──
check_prereqs() {
    info "Checking prerequisites..."
    command -v docker &>/dev/null     || error "Docker is not installed. Install Docker first."
    command -v docker compose &>/dev/null || error "Docker Compose plugin is not installed."
    command -v git &>/dev/null        || error "Git is not installed."
    if ! command -v nvidia-smi &>/dev/null; then
        warn "No NVIDIA GPU detected — GPU acceleration will not be available."
    fi
    if ! docker info >/dev/null 2>&1; then
        warn "No access to the Docker daemon."
        warn "If the user is not in the 'docker' group, add him:"
        warn "  sudo usermod -aG docker $USER && newgrp docker"
        warn "Then re-run this script."
    elif docker info 2>/dev/null | grep -q "Runtimes.*nvidia"; then
        info "NVIDIA Docker runtime detected."
    elif command -v nvidia-smi &>/dev/null; then
        warn "nvidia-smi found, but nvidia-container-runtime not detected in Docker."
    fi
    info "Prerequisites OK."
}

# ── Configuration ──
setup_env() {
    if [[ -f .env ]]; then
        warn ".env already exists — skipping configuration."
        ENV_EXISTED=true
        return
    fi
    info "Creating .env from .env.example..."
    cp .env.example .env
    SECRET=$(python3 -c "import secrets; print(secrets.token_hex(32))" 2>/dev/null || openssl rand -hex 32)
    sed -i "s|^SECRET_KEY=.*|SECRET_KEY=$SECRET|" .env
    QDRANT_KEY=$(python3 -c "import secrets; print(secrets.token_hex(32))" 2>/dev/null || openssl rand -hex 32)
    sed -i "s|^QDRANT_API_KEY=.*|QDRANT_API_KEY=$QDRANT_KEY|" .env
    info ".env created. Edit it to set models, URLs, and preferences."
}

# ── Data directories ──
setup_dirs() {
    info "Creating data directories..."
    mkdir -p data/uploads data/documents data/db_backups data/branding data/docling
    chown -R 1000:1000 data 2>/dev/null || warn "Could not chown data/ — run with sudo if needed."
}

# ── Validate .env ──
validate_env() {
    if [[ ! -f .env ]]; then
        warn ".env not found — run deploy.sh to create it first."
        return
    fi
    local errors=0 key
    # These keys never move to the admin panel: the app needs them before the
    # database is reachable, or they point at a mounted volume. REDIS_URL is
    # left out on purpose — Docker Compose supplies it to the web service.
    for key in SECRET_KEY DATABASE_URL UPLOAD_FOLDER DOCUMENTS_FOLDER; do
        grep -qP "^${key}=\S+" .env 2>/dev/null || { warn "$key is not set in .env"; errors=1; }
    done
    grep -qP '^BRANDING_FOLDER=\S+' .env 2>/dev/null \
        || info "BRANDING_FOLDER is not set in .env — the default data/branding is used."
    for key in HTTPS_ENABLED FLAI_PLATFORM DEBUG_JS DEBUG_TRANSLATIONS; do
        grep -q "^${key}=" .env 2>/dev/null || warn "$key is missing from .env — the built-in default applies."
    done
    if [[ "$errors" -ge 1 ]]; then
        warn "Edit .env with your settings before proceeding."
    fi
}

# ── Settings overrides and .env feature toggles ──
# A value saved in Admin Panel → Settings lives in the database and wins over
# .env, so editing such a key here changes nothing while the script would claim
# the feature was enabled. Every toggle therefore asks the database first.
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
    warn "$1 is set in Admin Panel → Settings and overrides .env — change it there, not in .env."
}

# Enable a key: uncomment its .env line, optionally replacing the value.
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

# Append a key that is absent from .env: enable_env_key() only uncomments an
# existing line, so an older .env silently ignored a flag added later
# (CRAWL_ENABLED on a CPU host, measured 2026-12-07).
ensure_env_key() {
    local key="$1" value="$2"
    grep -qE "^${key}=" .env 2>/dev/null && return 0
    if grep -qE "^# ?${key}=" .env 2>/dev/null; then
        sed -Ei "s|^#? ?${key}=.*|${key}=${value}|" .env
    else
        printf '\n%s=%s\n' "$key" "$value" >> .env
    fi
}

# Disable a key: comment out its active line, keeping the value.
set_env_key_value() {
    # Unconditional setter: unlike enable_env_key() it overwrites an existing
    # value, which is what a backend switch (VIDEO_BACKEND) needs.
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

# An existing .env is additive unless --strict-stack: disabling a service is a
# decision about the user's stack, not a side effect of an update without flags.
KEEP_ENV_KEYS=false

ensure_sidecar_token() {
    # An optional sidecar fails closed on an empty token; generate one so it is
    # usable without a second manual step while keeping an explicit value.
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
    info "Generated ${key} in .env"
}

disable_env_key() {
    local key="$1" message="${2:-}"
    if [[ "$KEEP_ENV_KEYS" == "true" ]]; then
        grep -qE "^${key}=" .env 2>/dev/null || return 0
        info "Keeping ${key}: an existing .env is not rewritten (pass --strict-stack to switch unused services off)."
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

# Optional service keys are cleared only when the stack is explicitly rebuilt;
# an update without the original flags must keep the existing .env choices.
set_optional_env_key() {
    local key="$1" value="$2"
    if [[ "$KEEP_ENV_KEYS" == "true" && "$STRICT_STACK" != "true" ]]; then
        grep -qE "^#? ?${key}=" .env 2>/dev/null || return 0
        info "Keeping ${key}: an existing .env is not rewritten (pass --strict-stack to switch unused services off)."
        return 0
    fi
    set_env_key_value "$key" "$value"
}

# ── Enable features in .env ──
enable_env_features() {
    if [[ "$ENV_EXISTED" == "true" && "$STRICT_STACK" != "true" ]]; then
        KEEP_ENV_KEYS=true
        warn "Existing .env: optional services stay as they are. Repeat the install command to keep the same stack."
    fi
    if [[ "$WITH_SEARCH" == "true" ]]; then
        enable_env_key SEARXNG_URL "Enabling web search (SearXNG) in .env..."
    else
        disable_env_key SEARXNG_URL "Disabling web search (SearXNG) in .env..."
    fi
    if [[ "$WITH_CRAWLER" == "true" ]]; then
        info "Enabling deep web crawl (Crawl4AI) in .env..."
        set_env_key_value CRAWL_ENABLED true
        ensure_env_key CRAWL4AI_API_TOKEN flai-crawler-token
    else
        disable_env_key CRAWL_ENABLED "Disabling deep web crawl (Crawl4AI) in .env..."
    fi
    if [[ "$WITH_NET_TOOLS" == "true" ]]; then
        enable_env_key NET_TOOLS_ENABLED "Enabling network diagnostics (netdiag) in .env..." true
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
                info "Generated NETDIAG_API_TOKEN in .env"
            fi
    else
        disable_env_key NET_TOOLS_ENABLED "Disabling network diagnostics (netdiag) in .env..."
    fi
    if [[ "$WITH_SLM" == "true" ]]; then
        if [[ "$ENV_EXISTED" != "true" || "$STRICT_STACK" == "true" || "$SLM_FLAG_SET" == "true" ]]; then
            ensure_env_key MEMORY_EMBED_URL "http://flai-memory-embed:8767"
            info "Enabling memory embedding sidecar in .env..."
        else
            info "Keeping memory embedding sidecar setting: an existing .env is not rewritten (pass --with-slm or --without-slm explicitly)."
        fi
    else
        # Explicit --without-slm must win over the additive-update guard.
        local slm_keep_saved="$KEEP_ENV_KEYS"
        KEEP_ENV_KEYS=false
        disable_env_key MEMORY_EMBED_URL "Disabling memory embedding sidecar in .env..."
        KEEP_ENV_KEYS="$slm_keep_saved"
    fi
    if [[ "$VOICE_BACKEND" == "kokoro" ]]; then
        enable_env_key KOKORO_URL "Enabling TTS (Kokoro) in .env..."
        local voice_keep_saved="$KEEP_ENV_KEYS"
        KEEP_ENV_KEYS=false
        disable_env_key PIPER_URL "Disabling TTS (Piper) in .env..."
        KEEP_ENV_KEYS="$voice_keep_saved"
    elif [[ "$VOICE_BACKEND" == "piper" ]]; then
        enable_env_key PIPER_URL "Enabling TTS (Piper) in .env..."
        local voice_keep_saved="$KEEP_ENV_KEYS"
        KEEP_ENV_KEYS=false
        disable_env_key KOKORO_URL "Disabling TTS (Kokoro) in .env..."
        KEEP_ENV_KEYS="$voice_keep_saved"
    else
        disable_env_key KOKORO_URL "Disabling TTS (Kokoro) in .env..."
        disable_env_key PIPER_URL "Disabling TTS (Piper) in .env..."
    fi
    if [[ "$WITH_MUSIC" == "true" ]]; then
        set_env_key_value MUSIC_URL http://flai-music:8001
        info "Music generation enabled (ACE-Step 1.5, flai-music)"
    else
        set_optional_env_key MUSIC_URL ""
    fi
    # Every voice profile starts the isolator, so an install that can transcribe
    # can also clean. An empty value is the fallback for a stack without it.
    set_env_key_value VOICE_ISOLATION_URL http://flai-voice-isolator:8002
    info "Voice isolation enabled (Inworld Voice Isolator, flai-voice-isolator)"
    if [[ "$WITH_STEMS" == "true" ]]; then
        set_env_key_value STEM_SEPARATION_URL http://flai-stem-separator:8003
        info "Stem separation enabled (Demucs htdemucs, flai-stem-separator)"
    else
        set_optional_env_key STEM_SEPARATION_URL ""
    fi
    if [[ "$WITH_SVG_TRACE" == "true" ]]; then
        set_env_key_value SVG_TRACE_URL http://flai-svg-trace:8010
        info "Image-to-SVG tracing enabled (Unlimited-SVG, flai-svg-trace)"
    else
        set_optional_env_key SVG_TRACE_URL ""
    fi
    if [[ "$WITH_DOCLING" == "true" ]]; then
        set_env_key_value DOCLING_ENABLED true
        set_env_key_value DOCLING_URL http://flai-docling:8030
        ensure_sidecar_token DOCLING_API_TOKEN
        info "Docling document parsing enabled (flai-docling)"
    else
        set_optional_env_key DOCLING_ENABLED false
        set_optional_env_key DOCLING_URL ""
    fi
    if [[ "$WITH_CODE_INTERPRETER" == "true" ]]; then
        set_env_key_value CODE_INTERPRETER_ENABLED true
        set_env_key_value CODE_INTERPRETER_URL http://flai-code-interpreter:8031
        ensure_sidecar_token CODE_INTERPRETER_API_TOKEN
        info "Code interpreter enabled (flai-code-interpreter)"
    else
        set_optional_env_key CODE_INTERPRETER_ENABLED false
        set_optional_env_key CODE_INTERPRETER_URL ""
    fi
    if [[ "$WITH_VIDEO_UNDERSTAND" == "true" ]]; then
        set_env_key_value WEMM_VIDEO_URL http://flai-wemm:8020
        info "Video understanding enabled (WeMM-Video 2B, flai-wemm)"
    else
        set_optional_env_key WEMM_VIDEO_URL ""
    fi
    if [[ "$WITH_VIDEO" == "true" ]]; then
        if [[ "$VIDEO_BACKEND" == "wan" ]]; then
            set_env_key_value VIDEO_BACKEND wan
            info "Video backend: Wan 2.2 TI2V 5B (quality, 5 s clips)"
        else
            set_env_key_value VIDEO_BACKEND ltx
            info "Video backend: LTX-Video 2B (fast, clips up to 10 s)"
        fi
    fi
}

# ── Generate minimal llama-swap config ──
generate_llama_swap_config() {
    local CONFIG_DIR="llama-swap-config"
    mkdir -p "$CONFIG_DIR"

    # Don't overwrite if already generated by the web app
    if [[ -f "$CONFIG_DIR/llama-swap.yaml" ]]; then
        return
    fi

    info "Generating minimal llama-swap config..."

    # v11.2: the multimodal model is the single chat model (router + chat + vision).
    # It is always resident (ttl=0). No separate chat-only model exists anymore.
    # v11.4: CPU mode uses the light multimodal (Qwen3VL-4B) with 8192 ctx.
    # v11.4.1: llama-swap >= v243 requires `models` to be a map (modelMacroConfig);
    # the old list-style config crashed llama-swap on startup with
    # "cannot unmarshal !!seq into map[string]config.modelMacroConfig".
    local MULTIMODAL_MODEL="Qwen3VL-8B-Instruct-Q4_K_M"
    local CONTEXT_SIZE=16384
    if [[ "$COMPOSE_FILE" == "docker-compose.cpu.yml" ]]; then
        MULTIMODAL_MODEL="Qwen3VL-4B-Instruct-Q4_K_M"
        CONTEXT_SIZE=8192
    fi

    cat > "$CONFIG_DIR/llama-swap.yaml" << YAML
# Auto-generated by deploy.sh — replaced by web app on startup
logLevel: info
startPort: 10001

models:
  multimodal:
    cmd: "llama-server --port \${PORT} -m /models/${MULTIMODAL_MODEL}/${MULTIMODAL_MODEL}.gguf --host 0.0.0.0 --ctx-size ${CONTEXT_SIZE} --reasoning_format none --jinja"
    ttl: 0
YAML
}

# ── Model download helpers ──
HF_DOWNLOAD() {
    local repo="$1" file="$2" dest="$3"
    local url="https://huggingface.co/$repo/resolve/main/$file"
    info "Downloading $file from HuggingFace..."
    local dir="$(dirname "$dest")"
    mkdir -p "$dir"
    
    # Retry download up to 3 times
    for attempt in 1 2 3; do
        curl -L --progress-bar -o "$dest" "$url"
        
        # Check if file is valid (more than 1KB)
        local size=$(stat -c%s "$dest" 2>/dev/null || echo "0")
        if [[ "$size" -gt 1024 ]]; then
            info "Successfully downloaded: $file ($size bytes)"
            return 0
        else
            warn "Attempt $attempt failed, retrying..."
            rm -f "$dest"
            sleep 2
        fi
    done
    error "Failed to download $file after 3 attempts"
}

# ── llama.cpp models ──
# Only the defaults for THIS hardware are downloaded (auto mode). The pair is
# provisioned only where it IS the default (8 GB GPU, CPU below 15 GB RAM) or
# when --two-models explicitly asks for it; nothing is fetched as a spare.
download_qwen36_universal() {
    local model="$1" MODEL_DIR="$2" with_projector="${3:-true}"
    if [[ ! -f "$MODEL_DIR/$model.gguf" ]]; then
        info "Downloading $model.gguf (chat, vision and reasoning in one model)..."
        HF_DOWNLOAD "unsloth/Qwen3.6-35B-A3B-GGUF" "$model.gguf" "$MODEL_DIR/$model.gguf"
    else
        warn "$model.gguf already exists — skipping."
    fi
    if [[ "$with_projector" != "true" ]]; then
        return 0
    fi
    if [[ ! -f "$MODEL_DIR/mmproj-$model-F16.gguf" ]]; then
        info "Downloading the vision projector for $model..."
        HF_DOWNLOAD "unsloth/Qwen3.6-35B-A3B-GGUF" "mmproj-F16.gguf" "$MODEL_DIR/mmproj-$model-F16.gguf"
    else
        warn "mmproj-$model-F16.gguf already exists — skipping."
    fi
}

# Refuse a deployment the host cannot hold, before a byte is downloaded. The
# README's tiers are a contract; nothing used to check them, so an ENOSPC
# halfway through a 15 GB model left a truncated file and a failed build.
# Returns 0 always for warnings; a disk shortfall is fatal because the download
# cannot succeed and the failure would be opaque.
check_resources() {
    local cpu cores ram_gb disk_gb need_gb vram_mb=0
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

    info "Resources: ${cores} CPU cores, ${ram_gb} GB RAM, ${disk_gb} GB free disk, ${vram_mb} MB VRAM; need ~${need_gb} GB disk."
    if [[ "${disk_gb:-0}" -lt "$need_gb" ]]; then
        if [[ "$SKIP_DISK_CHECK" == "true" ]]; then
            warn "Disk check skipped by request: ${disk_gb} GB free, ~${need_gb} GB estimated for a full install. An update downloads only what is missing, but an ENOSPC still stops the build."
        else
            error "Not enough free disk: ${disk_gb} GB free, ~${need_gb} GB needed for this stack (models + Docker images). Free space, drop a --with-* profile, or pass --skip-disk-check when the rest is already installed."
            exit 1
        fi
    fi
    if [[ "${cores:-1}" -lt 4 ]]; then
        warn "Only ${cores} CPU cores: the README asks for 4+ (6+ recommended). OCR, CPU video and Whisper will be slow."
    fi
    if [[ "${ram_gb:-0}" -lt 16 ]]; then
        warn "Only ${ram_gb} GB of RAM: the README minimum is 16 GB; the pair and media profiles may swap."
    fi
    if [[ "${vram_mb:-0}" -gt 0 && "${vram_mb:-0}" -lt 8000 ]]; then
        warn "Only ${vram_mb} MB of VRAM: the README minimum is 8 GB; the default pair needs about that much."
    fi
    if [[ "${vram_mb:-0}" -ge 15000 && "${ram_gb:-0}" -lt 30 ]]; then
        warn "GPU tier with ${ram_gb} GB of RAM: Qwen4 needs 32 GB for its n-gram table, so the Qwen3.6 tier will be used."
    fi
}

download_qwen4_gsq_universal() {
    local MODEL_DIR="$1"
    local MODEL="Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS"
    local REPO="ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF"
    local DIR="$MODEL_DIR/$MODEL"
    mkdir -p "$DIR"
    if [[ ! -f "$DIR/$MODEL-00001-of-00002.gguf" ]]; then
        info "Downloading $MODEL (3.25 bpw, ~15 GB)..."
        HF_DOWNLOAD "$REPO" "$MODEL-00001-of-00002.gguf" "$DIR/$MODEL-00001-of-00002.gguf"
    else
        warn "$MODEL-00001-of-00002.gguf already exists — skipping."
    fi
    if [[ ! -f "$DIR/mmproj-$MODEL-F16.gguf" ]]; then
        info "Downloading the vision projector for $MODEL..."
        HF_DOWNLOAD "$REPO" "mmproj-Qwen4-35B-A3B-BF16.gguf" "$DIR/mmproj-$MODEL-F16.gguf"
    else
        warn "mmproj-$MODEL-F16.gguf already exists — skipping."
    fi
    if [[ ! -f "$DIR/$MODEL-00002-of-00002.gguf" ]]; then
        # The second shard is the per-layer n-gram table (Engram), the same
        # file in every Qwen4 build: take it from the Unsloth repo. llama.cpp
        # finds it by the -00002-of-00002 name next to the first shard.
        info "Downloading the Qwen4 n-gram table (~11 GB)..."
        HF_DOWNLOAD "unsloth/Qwen4-35B-A3B-GGUF" \
            "UD-IQ2_XS/Qwen4-35B-A3B-UD-IQ2_XS-00002-of-00002.gguf" \
            "$DIR/$MODEL-00002-of-00002.gguf"
    else
        warn "$MODEL-00002-of-00002.gguf already exists — skipping."
    fi
}

download_qwen3vl() {
    local model="$1" repo="$2" MODEL_DIR="$3"
    if [[ ! -f "$MODEL_DIR/$model/$model.gguf" ]]; then
        info "Downloading $model (multimodal)..."
        mkdir -p "$MODEL_DIR/$model"
        HF_DOWNLOAD "$repo" "$model.gguf" "$MODEL_DIR/$model/$model.gguf"
        # The projector drops the quant suffix: Qwen3VL-4B-Instruct-F16, not ...-Q4_K_M-F16.
        HF_DOWNLOAD "$repo" "mmproj-${model%-Q4_K_M}-F16.gguf" "$MODEL_DIR/$model/mmproj-F16.gguf"
    else
        warn "$model already exists — skipping."
    fi
}

download_llamacpp_models() {
    info "Downloading llama.cpp models (auto: only this tier's defaults)..."
    local MODEL_DIR="services/llamacpp/models"
    local VRAM_MB=0 RAM_MB=0 REASONING="" MULTIMODAL=""

    if command -v nvidia-smi &>/dev/null; then
        VRAM_MB=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d ' ')
    fi
    RAM_MB=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo 2>/dev/null || echo 0)

    if [[ "$COMPOSE_FILE" == "docker-compose.cpu.yml" ]]; then
        # CPU: the universal Q2 when the RAM holds it, the light pair otherwise.
        if (( RAM_MB >= 15000 )); then
            download_qwen36_universal "Qwen3.6-35B-A3B-UD-Q2_K_XL" "$MODEL_DIR"
        else
            info "RAM ${RAM_MB}MB: the default is the light pair."
            download_qwen3vl "Qwen3VL-4B-Instruct-Q4_K_M" "Qwen/Qwen3-VL-4B-Instruct-GGUF" "$MODEL_DIR"
            if [[ ! -f "$MODEL_DIR/gpt-oss-20b-mxfp4.gguf" ]]; then
                info "Downloading gpt-oss-20b-mxfp4.gguf (reasoning)..."
                HF_DOWNLOAD "ggml-org/gpt-oss-20b-GGUF" "gpt-oss-20b-mxfp4.gguf" "$MODEL_DIR/gpt-oss-20b-mxfp4.gguf"
            else
                warn "gpt-oss-20b-mxfp4.gguf already exists — skipping."
            fi
        fi
    elif [[ "$TWO_MODELS" == "true" ]]; then
        # The user asked for the pair: provision exactly that pair.
        info "Two-model mode: downloading the multimodal + reasoning pair."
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
        # Qwen4 is the project default where its 10.7 GiB table fits in RAM.
        download_qwen4_gsq_universal "$MODEL_DIR"
    elif (( VRAM_MB >= 24000 )); then
        download_qwen36_universal "Qwen3.6-35B-A3B-UD-Q4_K_M" "$MODEL_DIR"
    elif (( VRAM_MB >= 15000 )); then
        download_qwen36_universal "Qwen3.6-35B-A3B-UD-IQ3_XXS" "$MODEL_DIR"
    elif (( VRAM_MB >= 11000 )); then
        download_qwen36_universal "Qwen3.6-35B-A3B-UD-Q2_K_XL" "$MODEL_DIR"
    else
        # 8 GB (or an unreadable card): the default is the pair.
        info "VRAM ${VRAM_MB}MB: the default is the light pair."
        download_qwen3vl "Qwen3VL-4B-Instruct-Q4_K_M" "Qwen/Qwen3-VL-4B-Instruct-GGUF" "$MODEL_DIR"
        download_qwen36_universal "Qwen3.6-35B-A3B-UD-Q2_K_XL" "$MODEL_DIR" "false"
    fi

    # Embedding model — fits all tiers.
    if [[ ! -f "$MODEL_DIR/bge-m3-Q8_0.gguf" ]]; then
        info "Downloading bge-m3-Q8_0.gguf (embeddings)..."
        HF_DOWNLOAD "gpustack/bge-m3-GGUF" "bge-m3-Q8_0.gguf" "$MODEL_DIR/bge-m3-Q8_0.gguf"
    else
        warn "bge-m3-Q8_0.gguf already exists — skipping."
    fi

    # CPU cross-encoder for RAG reranking (small, optional, no GPU).
    if [[ ! -f "$MODEL_DIR/bge-reranker-v2-m3-Q4_K_M.gguf" ]]; then
        info "Downloading bge-reranker-v2-m3-Q4_K_M.gguf (CPU reranker, ~0.4 GB)..."
        HF_DOWNLOAD "gpustack/bge-reranker-v2-m3-GGUF" "bge-reranker-v2-m3-Q4_K_M.gguf" "$MODEL_DIR/bge-reranker-v2-m3-Q4_K_M.gguf"
    else
        warn "bge-reranker-v2-m3-Q4_K_M.gguf already exists — skipping."
    fi
}


# ── Stable Diffusion models ──
download_sd_cpp_models() {
    info "Downloading stable-diffusion.cpp models..."
    local DIFF_DIR="services/sd_cpp/models/diffusion_models"
    local VAE_DIR="services/sd_cpp/models/vae"
    local TXT_DIR="services/sd_cpp/models/text_encoders"

    # Z-Image Turbo (image generation)
    if [[ ! -f "$DIFF_DIR/z_image_turbo-Q8_0.gguf" ]]; then
        info "Downloading z_image_turbo-Q8_0.gguf..."
        HF_DOWNLOAD "leejet/Z-Image-Turbo-GGUF" \
            "z_image_turbo-Q8_0.gguf" "${DIFF_DIR}/z_image_turbo-Q8_0.gguf"
    else
        warn "z_image_turbo-Q8_0.gguf already exists — skipping."
    fi

    # Flux.2 Klein 4B (image editing)
    if [[ ! -f "$DIFF_DIR/flux-2-klein-4b-Q8_0.gguf" ]]; then
        info "Downloading flux-2-klein-4b-Q8_0.gguf (editing)..."
        HF_DOWNLOAD "leejet/FLUX.2-klein-4B-GGUF" \
            "flux-2-klein-4b-Q8_0.gguf" "${DIFF_DIR}/flux-2-klein-4b-Q8_0.gguf"
    else
        warn "flux-2-klein-4b-Q8_0.gguf already exists — skipping."
    fi

    # VAE (for generation)
    if [[ ! -f "$VAE_DIR/ae.safetensors" ]]; then
        info "Downloading ae.safetensors (VAE for generation)..."
        HF_DOWNLOAD "Comfy-Org/z_image_turbo" \
            "split_files/vae/ae.safetensors" "${VAE_DIR}/ae.safetensors"
    else
        warn "ae.safetensors already exists — skipping."
    fi

    # VAE (for editing)
    if [[ ! -f "$VAE_DIR/flux2_ae.safetensors" ]]; then
        info "Downloading flux2_ae.safetensors (VAE for editing)..."
        HF_DOWNLOAD "Comfy-Org/flux2-dev" \
            "split_files/vae/flux2-vae.safetensors" \
            "${VAE_DIR}/flux2_ae.safetensors"
    else
        warn "flux2_ae.safetensors already exists — skipping."
    fi

    # Text encoder (Qwen3-4B acts as the SD text encoder; NOT the chat model in v11.2)
    if [[ ! -f "$TXT_DIR/Qwen3-4B-Instruct-2507-Q4_K_M.gguf" ]]; then
        info "Downloading Qwen3-4B-Instruct-2507-Q4_K_M.gguf (text encoder)..."
        HF_DOWNLOAD "unsloth/Qwen3-4B-Instruct-2507-GGUF" \
            "Qwen3-4B-Instruct-2507-Q4_K_M.gguf" \
            "${TXT_DIR}/Qwen3-4B-Instruct-2507-Q4_K_M.gguf"
    else
        warn "Qwen3-4B-Instruct-2507-Q4_K_M.gguf already exists — skipping."
    fi
}

# ── LTX-Video models ──
download_ltx_video_models() {
    info "Downloading LTX-Video models..."
    local VIDEO_DIR="services/ltx_video/models"

    # LTX-Video distilled model (2B params)
    if [[ ! -f "$VIDEO_DIR/ltxv-2b-0.9.8-distilled.safetensors" ]]; then
        info "Downloading ltxv-2b-0.9.8-distilled.safetensors..."
        HF_DOWNLOAD "Lightricks/LTX-Video" \
            "ltxv-2b-0.9.8-distilled.safetensors" \
            "$VIDEO_DIR/ltxv-2b-0.9.8-distilled.safetensors"
    else
        warn "ltxv-2b-0.9.8-distilled.safetensors already exists — skipping."
    fi

    # T5 text encoder (PixArt T5 ≈ 8.9 GB)
    if [[ ! -f "$VIDEO_DIR/t5_encoder/text_encoder/model-00002-of-00002.safetensors" ]]; then
        info "Downloading T5 text encoder (PixArt T5-XXL, ~18 GB on disk)…"
        if bash "$SCRIPT_DIR/services/ltx_video/download-t5-encoder.sh"; then
            info "T5 text encoder downloaded."
        else
            warn "Failed to download T5 text encoder — video will run without it."
        fi
    else
        warn "T5 text encoder already exists — skipping."
    fi
}

# ── TTS (Speech Synthesis) models ──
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
        info "No TTS backend selected — skipping TTS model downloads."
    fi
}

download_wan_video_models() {
    info "Downloading Wan 2.2 TI2V 5B models (Apache-2.0)..."
    local SD_DIR="services/sd_cpp/models"

    # Turbo GGUF: 4 denoising steps at CFG 1.0. The non-Turbo Wan 2.2 5B needs
    # ~20 steps and is several times slower for the same clip.
    if [[ ! -f "$SD_DIR/diffusion_models/wan2.2-ti2v-5b-turbo-Q4_K_M.gguf" ]]; then
        info "Downloading Wan2_2-TI2V-5B-Turbo-Q4_K_M.gguf (~3.4 GB)..."
        HF_DOWNLOAD "hum-ma/Wan2.2-TI2V-5B-Turbo-GGUF" \
            "Wan2_2-TI2V-5B-Turbo-Q4_K_M.gguf" \
            "$SD_DIR/diffusion_models/wan2.2-ti2v-5b-turbo-Q4_K_M.gguf"
    else
        warn "wan2.2-ti2v-5b-turbo-Q4_K_M.gguf already exists — skipping."
    fi

    if [[ ! -f "$SD_DIR/vae/Wan2.2_VAE.safetensors" ]]; then
        info "Downloading Wan2.2_VAE.safetensors (~1.4 GB)..."
        HF_DOWNLOAD "QuantStack/Wan2.2-TI2V-5B-GGUF" \
            "VAE/Wan2.2_VAE.safetensors" \
            "$SD_DIR/vae/Wan2.2_VAE.safetensors"
    else
        warn "Wan2.2_VAE.safetensors already exists — skipping."
    fi

    # umt5-xxl is the Wan text encoder; it lives on the GPU unless the card is
    # below 12 GB, in which case the wrapper streams it from RAM.
    if [[ ! -f "$SD_DIR/text_encoders/umt5-xxl-encoder-Q8_0.gguf" ]]; then
        info "Downloading umt5-xxl-encoder-Q8_0.gguf (~6 GB)..."
        HF_DOWNLOAD "city96/umt5-xxl-encoder-gguf" \
            "umt5-xxl-encoder-Q8_0.gguf" \
            "$SD_DIR/text_encoders/umt5-xxl-encoder-Q8_0.gguf"
    else
        warn "umt5-xxl-encoder-Q8_0.gguf already exists — skipping."
    fi
}

download_kokoro_models() {
    local KOKORO_DIR="services/kokoro"

    info "Downloading Kokoro-82M TTS models..."
    if [[ -d "$KOKORO_DIR/models" && -f "$KOKORO_DIR/models/kokoro-ru-v2-base.pth" ]]; then
        info "Kokoro models already downloaded."
    else
        mkdir -p "$KOKORO_DIR/models" "$KOKORO_DIR/voices" "$KOKORO_DIR/espeak-data"
        bash "$KOKORO_DIR/download-model.sh"
    fi
}

download_piper_models() {
    info "Downloading Piper TTS models..."
    local PIPER_DIR="services/piper/piper_models"
    mkdir -p "$PIPER_DIR"
    # English (male)
    if [[ ! -f "$PIPER_DIR/en_US-ryan-medium.onnx" ]]; then
        info "Downloading en_US-ryan-medium.onnx..."
        HF_DOWNLOAD "rhasspy/piper-voices" \
            "en/en_US/ryan/medium/en_US-ryan-medium.onnx" \
            "$PIPER_DIR/en_US-ryan-medium.onnx"
        HF_DOWNLOAD "rhasspy/piper-voices" \
            "en/en_US/ryan/medium/en_US-ryan-medium.onnx.json" \
            "$PIPER_DIR/en_US-ryan-medium.onnx.json"
    fi
    # English (female)
    if [[ ! -f "$PIPER_DIR/en_US-ljspeech-medium.onnx" ]]; then
        info "Downloading en_US-ljspeech-medium.onnx..."
        HF_DOWNLOAD "rhasspy/piper-voices" \
            "en/en_US/ljspeech/medium/en_US-ljspeech-medium.onnx" \
            "$PIPER_DIR/en_US-ljspeech-medium.onnx"
        HF_DOWNLOAD "rhasspy/piper-voices" \
            "en/en_US/ljspeech/medium/en_US-ljspeech-medium.onnx.json" \
            "$PIPER_DIR/en_US-ljspeech-medium.onnx.json"
    fi
    # Russian (male)
    if [[ ! -f "$PIPER_DIR/ru_RU-dmitri-medium.onnx" ]]; then
        info "Downloading ru_RU-dmitri-medium.onnx..."
        HF_DOWNLOAD "rhasspy/piper-voices" \
            "ru/ru_RU/dmitri/medium/ru_RU-dmitri-medium.onnx" \
            "$PIPER_DIR/ru_RU-dmitri-medium.onnx"
        HF_DOWNLOAD "rhasspy/piper-voices" \
            "ru/ru_RU/dmitri/medium/ru_RU-dmitri-medium.onnx.json" \
            "$PIPER_DIR/ru_RU-dmitri-medium.onnx.json"
    fi
    # Russian (female)
    if [[ ! -f "$PIPER_DIR/ru_RU-irina-medium.onnx" ]]; then
        info "Downloading ru_RU-irina-medium.onnx..."
        HF_DOWNLOAD "rhasspy/piper-voices" \
            "ru/ru_RU/irina/medium/ru_RU-irina-medium.onnx" \
            "$PIPER_DIR/ru_RU-irina-medium.onnx"
        HF_DOWNLOAD "rhasspy/piper-voices" \
            "ru/ru_RU/irina/medium/ru_RU-irina-medium.onnx.json" \
            "$PIPER_DIR/ru_RU-irina-medium.onnx.json"
    fi
}

# ── Whisper ASR Models ──
# The flai-whisper container mounts ./data/hf-cache/hub as /root/.cache/whisper,
# so the model is fetched into that directory (cache_dir=/cache/hub) and the one
# named in docker-compose.gpu.yml (ASR_MODEL=large-v3-turbo) is used rather than
# medium, which never reached the mounted directory and was never used.
WHISPER_REPO="mobiuslabsgmbh/faster-whisper-large-v3-turbo"
WHISPER_CACHE_NAME="models--mobiuslabsgmbh--faster-whisper-large-v3-turbo"

download_whisper_models() {
    info "Downloading Whisper ASR model (${WHISPER_REPO})..."
    local CACHE_DIR="data/hf-cache"
    mkdir -p "$CACHE_DIR/hub"

    # compgen, not [[ -f ...*... ]]: a glob is not expanded inside [[ ]], so the
    # previous test was always false and the model was "downloaded" on every run.
    # hub/ is what the container sees; the cache root covers older installations.
    if compgen -G "$CACHE_DIR/hub/$WHISPER_CACHE_NAME/snapshots/*/model.bin" >/dev/null \
        || compgen -G "$CACHE_DIR/$WHISPER_CACHE_NAME/snapshots/*/model.bin" >/dev/null; then
        info "Whisper model already downloaded."
        return 0
    fi

    # Download using Docker (no host pip install)
    info "Downloading ~1.5 GB — this may take several minutes..."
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
    print(f\"OK: downloaded to {path}\")
except Exception as e:
    print(f\"Error: {e}\")
    sys.exit(1)
'
" && info "Whisper model downloaded successfully." || warn "Failed to download Whisper model. ASR will be unavailable."
}

# ── CUDA detection & compatible image selection ──
detect_cuda() {
    CUDA_VERSION_SD=""
    UBUNTU_VERSION_SD=""
    # Pinned llama-swap version (v284): the :cuda/:cuda13 floating tags move
    # with every upstream release, and major format changes (e.g. v243 macro
    # engine) then break deployments silently. Upgrade deliberately.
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
        info "CUDA driver ${cuda_full}: using CUDA 13 images (standard deployment)."
    elif [[ "$cuda_major" -eq 12 && "$cuda_minor" -ge 8 ]]; then
        CUDA_VERSION_SD="12.8.1"; UBUNTU_VERSION_SD="24.04"
        info "CUDA driver ${cuda_full}: using CUDA 12.8 images (standard deployment)."
    elif [[ "$cuda_major" -eq 12 && "$cuda_minor" -ge 6 ]]; then
        CUDA_VERSION_SD="12.6.3"; UBUNTU_VERSION_SD="24.04"
        LLAMA_SWAP_DISABLE_REQUIRE=1
        info "CUDA driver ${cuda_full}: non-standard deployment (driver below CUDA 12.8)."
        warn "NVIDIA image requirements will be waived (NVIDIA_DISABLE_REQUIRE=1); CUDA 12.x minor-version compatibility keeps the bundled runtimes working on this driver."
    elif [[ "$cuda_major" -eq 12 && "$cuda_minor" -ge 4 ]]; then
        CUDA_VERSION_SD="12.4.1"; UBUNTU_VERSION_SD="22.04"
        LLAMA_SWAP_DISABLE_REQUIRE=1
        info "CUDA driver ${cuda_full}: non-standard deployment (driver below CUDA 12.8)."
        warn "NVIDIA image requirements will be waived (NVIDIA_DISABLE_REQUIRE=1); CUDA 12.x minor-version compatibility keeps the bundled runtimes working on this driver."
    elif [[ "$cuda_major" -eq 12 && "$cuda_minor" -ge 2 ]]; then
        CUDA_VERSION_SD="12.2.2"; UBUNTU_VERSION_SD="22.04"
        LLAMA_SWAP_DISABLE_REQUIRE=1
        LTX_DISABLE_REQUIRE=1
        SD_DISABLE_REQUIRE=1
        info "CUDA driver ${cuda_full}: minimum supported driver (CUDA 12.2), non-standard deployment."
        warn "NVIDIA image requirements will be waived (NVIDIA_DISABLE_REQUIRE=1) for llama-swap, LTX-Video and sd.cpp."
        warn "Verified by users on RTX 3090 + CUDA 12.2: the full stack (chat, reasoning, image and video generation) runs via CUDA 12.x minor-version compatibility."
    else
        GPU_SUPPORTED=0
        warn "CUDA driver ${cuda_full} is below the minimum supported version (CUDA 12.2)."
        warn "FLAI will fall back to CPU-only mode. To enable GPU acceleration, update the NVIDIA driver to at least CUDA 12.2 (driver 525.60.13+):"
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

# ── Stack resolution (COMPOSE_FILE, PROFILES) ──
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

    # Platform: --platform/--gpu-*, else FLAI_PLATFORM from the environment, else
    # what the host reports.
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
            info "CPU mode — using CPU compose file (no GPU required)."
            ;;
        nvidia)
            COMPOSE_FILE="docker-compose.gpu.yml"
            detect_cuda
            if [[ "${GPU_SUPPORTED:-1}" != "1" ]]; then
                COMPOSE_FILE="docker-compose.cpu.yml"
                platform="cpu"
                info "GPU present but CUDA driver below 12.2 — falling back to CPU mode."
            else
                info "Platform: NVIDIA (CUDA) — using the GPU compose file."
            fi
            ;;
        amd|intel)
            COMPOSE_FILE="docker-compose.gpu-${platform}.yml"
            warn "Platform ${platform} (Vulkan) — EXPERIMENTAL: never verified on real hardware."
            warn "On ${platform} image generation, video and speech recognition run on CPU."
            ;;
        *)
            error "Unknown platform '${platform}'. Expected: auto, nvidia, amd, intel, cpu."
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

    # The choice is written to .env: the container has neither rocm-smi nor
    # vulkaninfo, so the app trusts this value and keeps the probes as a
    # fallback for a bare-metal run.
    set_env_key_value FLAI_PLATFORM "$platform"
    FLAI_PLATFORM="$platform"

    if [[ "$VIDEO_BACKEND" == "wan" && ( "$COMPOSE_FILE" == *cpu.yml || "$COMPOSE_FILE" == *amd.yml || "$COMPOSE_FILE" == *intel.yml ) ]]; then
        error "Wan 2.2 needs a GPU: a 5-second 480p clip takes ~90 minutes on CPU and exceeds the container RAM."
        error "Use --with-video (LTX-Video) on CPU hosts, or WAN_VIDEO_ALLOW_CPU=1 in .env to attempt it anyway."
        exit 1
    fi

    if [[ "$WITH_MUSIC" == "true" && "$COMPOSE_FILE" == *cpu.yml ]]; then
        local ram_gb disk_gb
        ram_gb=$(awk '/MemTotal/{printf "%.0f", $2/1048576}' /proc/meminfo 2>/dev/null || echo "0")
        disk_gb=$(df -Pk /home 2>/dev/null | awk 'NR==2{printf "%.0f", $4/1048576}')
        if [[ "${ram_gb:-0}" -lt 30 || "${disk_gb:-0}" -lt 25 ]]; then
            warn "Music on CPU: ${ram_gb} GB of RAM, ${disk_gb} GB free — below the recommended 30 GiB and 25 GB."
            warn "A song takes ~15 GB of RAM and 4–5 minutes: expect swap and very slow answers."
            warn "The 11.8 GB image and 11 GB of weights may not fit on this disk."
        else
            warn "Music on CPU: ${ram_gb} GB of RAM and ${disk_gb} GB free disk — enough."
        fi
        warn "Do not run video and music at the same time: ~17 GB + ~15 GB of RAM."
    fi
}

# ── Start hints (printed BEFORE the build) ──
show_start_hints() {
    echo ""
    echo "============================================"
    info "Start-up hints:"
    echo "============================================"
    echo "  Web UI:     http://localhost:5000"
    echo "  Health:     http://localhost:5000/health"
    echo ""
    echo "  Settings:   Admin Panel → Settings is stored in the database and"
    echo "              overrides .env; the flags above still edit .env."
    echo ""
    echo "  How to start:"
    echo "  1. Open http://localhost:5000 in a browser (LAN: http://<server-IP>:5000)"
    echo "  2. Set the admin password:"
    echo "       docker exec flai-web flask admin-password YourStrongPassword"
    echo "  3. Log in as admin at the sign-in page"
    echo ""
    echo "  Useful commands:"
    echo "  Start:      docker compose -f $COMPOSE_FILE$PROFILES up -d"
    echo "  Logs:       docker compose -f $COMPOSE_FILE logs -f"
    echo "  Stop:       ./deploy.sh --down   (the camera sidecar too)"
    echo "============================================"
}

# ── Stop the whole stack ──
# `docker compose down` only covers one compose project, so the camera sidecar
# (its own project under services/room-snapshot-api) and anything started by hand
# survive it. This stops both and reports what is left.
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
    info "Stopping FLAI stack ($COMPOSE_FILE)..."
    docker compose -f "$COMPOSE_FILE" --profile "*" down --remove-orphans 2>/dev/null \
        || warn "The main stack did not stop cleanly — check 'docker ps'."

    local cam_file="services/room-snapshot-api/docker-compose-local.yml"
    if [[ -f "$cam_file" ]] && [[ -n "$(docker compose -f "$cam_file" ps -q 2>/dev/null)" ]]; then
        info "Stopping the camera sidecar (its own compose project)..."
        docker compose -f "$cam_file" down --remove-orphans 2>/dev/null || true
    fi

    local left
    left=$(docker ps -a --format '{{.Names}}' | grep -E '^flai-' || true)
    if [[ -n "$left" ]]; then
        warn "These flai-* containers belong to no compose project started here and were left alone:"
        echo "$left" | sed 's/^/    /'
        warn "Stop one with: docker stop <name>"
    else
        info "FLAI is stopped — no flai-* container remains."
    fi
}

# ── Build & Launch ──
pull_prebuilt_images() {
    local registry="$1"
    info "Pulling prebuilt images from $registry (tag $IMAGE_TAG)..."
    FLAI_IMAGE_REGISTRY="$registry" FLAI_IMAGE_TAG="$IMAGE_TAG" \
        docker compose -f "$COMPOSE_FILE" $PROFILES pull
}

build_and_launch() {
    # Detect GPU VRAM tier (GPU mode only)
    local VRAM_MB=0
    if [[ "$COMPOSE_FILE" == "docker-compose.gpu.yml" ]] && command -v nvidia-smi &>/dev/null; then
        VRAM_MB=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d ' ')
        if [[ "$VRAM_MB" -ge 16000 ]]; then
            info "GPU VRAM: ${VRAM_MB}MB (tier: 16GB+) — full performance; the default model is chosen by VRAM and RAM"
        elif [[ "$VRAM_MB" -ge 12000 ]]; then
            info "GPU VRAM: ${VRAM_MB}MB (tier: 12GB) — good fit; the default model is chosen by VRAM and RAM"
        elif [[ "$VRAM_MB" -ge 8000 ]]; then
            info "GPU VRAM: ${VRAM_MB}MB (tier: 8GB) — tight fit; the default pair runs with partial CPU offload"
        else
            warn "GPU VRAM: ${VRAM_MB}MB — below 8GB minimum. Performance will be severely limited."
        fi
    elif [[ "$COMPOSE_FILE" == "docker-compose.cpu.yml" ]]; then
        info "CPU-only mode — performance depends on CPU cores and RAM."
    fi

    # Clean up old containers to avoid runtime conflicts
    info "Stopping old containers (if any)..."
    docker compose -f "$COMPOSE_FILE" --profile "*" down --remove-orphans 2>/dev/null || true

    export FLAI_IMAGE_TAG="$IMAGE_TAG"
    export FLAI_IMAGE_REGISTRY="$IMAGE_REGISTRY"
    if [[ "$FORCE_BUILD" != "true" ]]; then
        if pull_prebuilt_images "$IMAGE_REGISTRY"; then
            info "Prebuilt images ready (tag $IMAGE_TAG)."
        else
            warn "Prebuilt images unavailable from $IMAGE_REGISTRY — trying mirror $IMAGE_MIRROR..."
            if pull_prebuilt_images "$IMAGE_MIRROR"; then
                export FLAI_IMAGE_REGISTRY="$IMAGE_MIRROR"
                info "Prebuilt images ready from mirror (tag $IMAGE_TAG)."
            else
                warn "Prebuilt images unavailable from both registries — building locally."
                FORCE_BUILD=true
            fi
        fi
    fi
    if [[ "$FORCE_BUILD" == "true" ]]; then
        info "Building Docker images locally..."
        docker compose -f "$COMPOSE_FILE" $PROFILES build
    fi

    # Compile .mo translation files BEFORE the first start: the ./translations
    # bind-mount hides the .mo files baked into the image, so a fresh clone
    # has no compiled catalogs and the UI (footer, labels, language switch)
    # renders untranslated. Flask-Babel reads the catalogs at startup, so
    # compiling after the start alone would need a web restart — do it here.
    info "Compiling translations (.mo)..."
    if command -v pybabel &>/dev/null; then
        pybabel compile -d translations --use-fuzzy 2>&1 | tail -1 || true
    else
        info "pybabel not found on host — will compile inside the web container."
    fi

    info "Starting services..."
    docker compose -f "$COMPOSE_FILE" $PROFILES up -d

    info "Waiting for services to start..."
    sleep 10

    # Fallback when pybabel was missing on the host: compile inside the
    # container (writes .mo through the bind-mount). The .mo catalogs
    # are now tracked in git so a fresh clone already has them; this
    # only refreshes them when the host .po changed. The retry loop
    # tolerates the brief window after `up -d` where the container is
    # not yet ready.
    if ! command -v pybabel &>/dev/null; then
        local compiled=0
        local err=""
        for _attempt in 1 2 3 4 5; do
            err=$(docker exec flai-web pybabel compile -d /app/translations 2>&1) && compiled=1 && break
            info "Container not ready yet, retrying in 3s..."
            sleep 3
        done
        if [[ "$compiled" == "1" ]]; then
            info "Compiled translations inside container — restarting flai-web..."
            docker restart flai-web
            sleep 10
        else
            warn "Could not compile translations inside the container:"
            warn "  $err"
            warn "UI may fall back to English — run: pybabel compile -d translations"
        fi
    fi

    # Sanity check: compiled catalogs must exist, otherwise the UI
    # falls back to English. On a fresh clone they come from git;
    # this only fails if the clone is corrupt or .po changed without
    # recompilation.
    for LOC in en ru; do
        local mo="translations/$LOC/LC_MESSAGES/messages.mo"
        local magic=""
        [[ -f "$mo" ]] && magic=$(head -c 4 "$mo" 2>/dev/null | od -An -tx1 | tr -d ' \n')
        if [[ "$magic" != "de120495" ]]; then
            # An interrupted pybabel compile leaves a zero-length .mo, and then
            # every page in that language answers 500 (gettext cannot parse it).
            error "translations/$LOC/LC_MESSAGES/messages.mo is broken or missing — that language will answer 500. Run: pybabel compile -d translations"
        fi
    done

    local STATUS
    STATUS=$(curl -s http://localhost:5000/health 2>/dev/null | python3 -c "import sys,json; print(json.load(sys.stdin).get('status','unknown'))" 2>/dev/null || echo "unreachable")
    if [[ "$STATUS" == "ok" ]]; then
        info "FLAI v14.3 is running! Open http://localhost:5000 in your browser."
    else
        warn "Health check returned: $STATUS — check 'docker compose logs' for details."
    fi
}

# ── Tests ──
run_tests() {
    info "Running unit tests..."
    pip install -e ".[test]" -q --disable-pip-version-check --root-user-action=ignore 2>/dev/null || pip install -r requirements.txt -q --disable-pip-version-check --root-user-action=ignore 2>/dev/null
    pytest --tb=short -q 2>&1 || warn "Some tests failed — check output above."
}

# ── Usage ──
usage() {
    cat <<'USAGE'
FLAI v14.3 — Deployment Script

Usage: ./deploy.sh [OPTIONS]

Options:
  --with-voice        Deploy Whisper ASR + TTS (Piper backend, default TTS choice)
  --with-voice-piper  Deploy Whisper ASR + Piper TTS (same as --with-voice)
  --with-stems        Deploy Demucs stem separation (vocals / accompaniment)
  --with-svg-trace    Deploy image-to-SVG tracing (Unlimited-SVG, CPU sidecar)
  --with-docling      Deploy the Docling sidecar (structured PDF/DOCX extraction)
  --with-code-interpreter  Deploy the run_python sandbox (pandas/matplotlib/openpyxl)
  --with-video-understand  Deploy video understanding (WeMM-Video 2B, GPU sidecar)
  --with-voice-kokoro Deploy Whisper ASR + Kokoro TTS (higher quality, ~6 GB RAM)
                      (mutually exclusive with --with-voice-piper)
  --with-rag          Deploy Qdrant for RAG (document search)
  --with-image-gen    Deploy stable-diffusion.cpp for image generation/editing
                      (default: disabled, use this flag to enable)
  --with-video        Deploy LTX-Video (fast backend, clips up to 10 s)
  --with-video-wan    Deploy Wan 2.2 TI2V 5B (quality backend, 5 s clips)
                      (mutually exclusive with --with-video; needs a GPU)
  --with-net-tools    Deploy the network diagnostics sidecar (dig, whois, ping,
                      mtr, nmap, iperf3); tools are then granted per user in the panel
  --with-search       Deploy SearXNG for web search (default: disabled)
  --with-crawler      Deploy Crawl4AI for deep site reading (default: disabled)
  --with-music        Deploy ACE-Step 1.5 music generation (songs from lyrics)
                      (adds the flai-music container; ~11 GB of weights on first start)
  --with-slm          Deploy the lightweight CPU memory-embedding sidecar
                      for semantic long-term memory (default: enabled)
  --without-slm       Do not deploy the memory-embedding sidecar (lexical recall only)
  --cpu               Force CPU-only mode (no GPU required)
  --gpu-nvidia        NVIDIA/CUDA platform (default when nvidia-smi is present)
  --gpu-amd           AMD platform (Vulkan) — EXPERIMENTAL, not verified
  --gpu-intel         Intel platform (Vulkan) — EXPERIMENTAL, not verified
  --platform=NAME     The same as one option: auto|nvidia|amd|intel|cpu
  --build             Build all service images locally instead of pulling the
                      prebuilt ones (default: pull from GHCR, with the Docker
                      Hub mirror as a fallback)

Switching between GPU and CPU is instant (no rebuild): images are tagged per
backend (flai-sd_cpp:cuda/cpu, flai-ltxvideo:cuda/cpu) and coexist locally.
Simply re-run ./deploy.sh (GPU) or ./deploy.sh --cpu (CPU) to switch.
  --models=auto       Download only the default models for THIS hardware (recommended)
  --models=none       Download no models; pick them in Admin -> Model Hub
                      (also accepted as --no-models)
  --download-models   Alias for --models=auto
  --run-tests         Run unit tests after deployment
  --down              Stop the stack and exit (the main compose project and the
                      camera sidecar); reports any flai-* container it did not start
  --rollback          Restore the previous image tag after a pre-rollback
                      database backup; never downgrades the database silently
  --two-models        Keep the two-model stack (multimodal + reasoning) instead
                      of the single universal model, even where one would fit
  --strict-stack      On an existing .env, switch off the optional services this
                      run does not ask for (default: keep them as they are, so an
                      update without the original flags cannot disable features)
  --skip-disk-check   Proceed despite the disk estimate. The estimate counts a
                      whole installation; an update already holds most of it, so
                      the remaining download may fit where the full figure does
                      not. The free space and the estimate are still printed.
  --help, -h          Show this help message

Model Download Sizes (approximate):
  llama.cpp (auto mode downloads ONE default set):
    24+ GB VRAM, 32+ GB RAM  Qwen4-35B GSQ-RCO IQ3_XXS + mmproj  ~15 GB + ~11 GB table + ~1 GB
    16 GB VRAM, 32+ GB RAM   Qwen4-35B GSQ-RCO IQ3_XXS + mmproj  ~15 GB + ~11 GB table + ~1 GB
    24+ GB VRAM, <32 GB RAM  Qwen3.6-35B UD-Q4_K_M + mmproj       ~21 GB + 0.9 GB
    16 GB VRAM, <32 GB RAM   Qwen3.6-35B UD-IQ3_XXS + mmproj      ~13 GB + 0.9 GB
    12 GB VRAM               Qwen3.6-35B UD-Q2_K_XL + mmproj      ~12 GB + 0.9 GB
    8 GB VRAM                Qwen3VL-4B + Qwen3.6 Q2 + projectors ~2.5 + 12 + 1.5 GB
    CPU >=15 GB RAM          Qwen3.6-35B UD-Q2_K_XL + mmproj      ~12 GB + 0.9 GB
    CPU <15 GB RAM           Qwen3VL-4B + gpt-oss-20b             ~2.5 + 12 GB
    bge-m3 Q8_0 (embeddings)                               ~1.5 GB
    bge-reranker-v2-m3 Q4_K_M                              ~0.4 GB
  Image generation (Z-Image Turbo)   ~6.5 GB
  Image editing (Flux.2 Klein 4B)    ~5 GB
  Video generation (LTX-Video 2B)    ~5.9 GB
  T5 text encoder (PixArt T5-XXL)    ~18 GB (on disk, float32)
  Video generation (Wan 2.2 TI2V 5B) ~3.4 GB (Q4_K_M GGUF)
  Wan VAE + umt5-xxl encoder         ~1.4 GB + ~6 GB
  TTS (Piper)                        ~0.2 GB
  TTS (Kokoro)                       ~1 GB
  Memory embedding model (ONNX)       ~0.2 GB (pre-downloaded during Docker build)
USAGE
}

# ── Parse arguments ──
VOICE_PIPER=false
VOICE_KOKORO=false
WITH_RAG=false
WITH_IMAGE_GEN=false
WITH_VIDEO=false
WITH_MUSIC=false
WITH_SLM=true
SLM_FLAG_SET=false
WITH_SEARCH=false
WITH_CRAWLER=false
WITH_STEMS=false
WITH_SVG_TRACE=false
WITH_DOCLING=false
WITH_CODE_INTERPRETER=false
WITH_VIDEO_UNDERSTAND=false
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
        --with-slm)                      WITH_SLM=true ;;
        --without-slm)                   WITH_SLM=false; SLM_FLAG_SET=true ;;
        --with-search)                   WITH_SEARCH=true ;;
        --with-crawler)                  WITH_CRAWLER=true ;;
        --with-stems)                    WITH_STEMS=true ;;
        --with-svg-trace)                WITH_SVG_TRACE=true ;;
        --with-docling)                  WITH_DOCLING=true ;;
        --with-code-interpreter)         WITH_CODE_INTERPRETER=true ;;
        --with-video-understand)         WITH_VIDEO_UNDERSTAND=true ;;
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
    error "--with-voice-piper and --with-voice-kokoro are mutually exclusive — choose only one TTS backend."
    exit 1
fi

if [[ "${VIDEO_USE_WAN:-false}" == "true" && "${VIDEO_USE_LTX:-false}" == "true" ]]; then
    error "--with-video and --with-video-wan are mutually exclusive — choose only one video backend."
    exit 1
fi

VIDEO_BACKEND="ltx"
[[ "${VIDEO_USE_WAN:-false}" == "true" ]] && VIDEO_BACKEND="wan"

VOICE_BACKEND=""
[[ "$VOICE_PIPER" == "true" ]] && VOICE_BACKEND="piper"
[[ "$VOICE_KOKORO" == "true" ]] && VOICE_BACKEND="kokoro"

# ── Main ──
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
        error "No $DEPLOY_STATE_FILE found — run a deployment first."
        exit 1
    fi
    prev=$(state_value PREVIOUS_IMAGE_TAG || true)
    compose_file=$(state_value COMPOSE_FILE || true)
    profiles=$(state_value PROFILES || true)
    current_tag=$(state_value IMAGE_TAG || true)
    if [[ -z "$prev" || "$prev" == "$current_tag" ]]; then
        error "No previous image tag is recorded in $DEPLOY_STATE_FILE."
        exit 1
    fi
    if [[ -z "$compose_file" || ! -f "$compose_file" ]]; then
        error "Cannot roll back: the recorded compose file '$compose_file' is missing."
        exit 1
    fi
    mkdir -p backups
    pg_user=$(sed -n 's/^POSTGRES_USER=//p' .env 2>/dev/null | head -1)
    pg_db=$(sed -n 's/^POSTGRES_DB=//p' .env 2>/dev/null | head -1)
    pg_user="${pg_user:-flai}"
    pg_db="${pg_db:-flai}"
    if ! docker ps --format '{{.Names}}' 2>/dev/null | grep -qx 'flai-postgres'; then
        error "Cannot roll back safely: flai-postgres is not running, so the required database backup cannot be taken."
        exit 1
    fi
    dump="backups/pre-rollback_$(date +%Y-%m-%d_%H-%M-%S).sql"
    info "Backing up the database before rollback: $dump"
    if ! docker exec flai-postgres pg_dump -U "$pg_user" -d "$pg_db" > "$dump"; then
        rm -f "$dump"
        error "Pre-rollback database backup failed — aborting rollback."
        exit 1
    fi
    if [[ ! -s "$dump" ]]; then
        error "Pre-rollback database backup is empty — aborting rollback."
        exit 1
    fi
    warn "Rolling back images ${current_tag:-unknown} -> $prev. The database is NOT rolled back; if the new schema is unreadable by the old code, restore the backup above explicitly."
    export FLAI_IMAGE_TAG="$prev"
    export FLAI_IMAGE_REGISTRY="${FLAI_IMAGE_REGISTRY:-ghcr.io/barval}"
    if ! docker compose -f "$compose_file" $profiles up -d; then
        error "Rollback failed starting the previous image tag — the pre-rollback backup is at $dump."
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
    info "Rollback complete: FLAI now runs image tag $prev (backup: $dump)."
}

# ── PostgreSQL major-version migration ──
# A major PostgreSQL image bump (for example 18 -> 19) cannot start on the
# previous data directory. Dump the old database, archive the old volume, start
# the new image on a fresh volume and restore the dump before the stack comes up.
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
        error "PostgreSQL volume $volume holds version $old_major, newer than the configured $target_major — downgrade is not supported."
    fi
    info "PostgreSQL major upgrade detected: $old_major -> $target_major."
    pg_user=$(sed -n 's/^POSTGRES_USER=//p' .env 2>/dev/null | head -1)
    pg_db=$(sed -n 's/^POSTGRES_DB=//p' .env 2>/dev/null | head -1)
    pg_user="${pg_user:-flai}"
    pg_db="${pg_db:-flai}"
    if ! docker ps --format '{{.Names}}' 2>/dev/null | grep -qx 'flai-postgres'; then
        error "PostgreSQL $old_major data needs migration to $target_major, but flai-postgres is not running. Start the existing stack first so the backup can be taken, then rerun ./deploy.sh."
    fi
    mkdir -p backups
    ts=$(date +%Y-%m-%d_%H-%M-%S)
    dump="backups/pre-pg-migration_${ts}.sql"
    backup="backups/postgres_data_pg${old_major}_${ts}.tar.gz"
    info "Backing up the PostgreSQL $old_major database to $dump..."
    if ! docker exec flai-postgres pg_dump -U "$pg_user" -d "$pg_db" > "$dump"; then
        rm -f "$dump"
        error "PostgreSQL backup failed — aborting before touching the volume."
    fi
    if [[ ! -s "$dump" ]]; then
        rm -f "$dump"
        error "PostgreSQL backup is empty — aborting before touching the volume."
    fi
    info "Archiving the PostgreSQL $old_major volume to $backup..."
    if ! docker run --rm --entrypoint tar -v "${volume}:/var/lib/postgresql:ro" "$helper_image" \
        czf - -C /var/lib/postgresql . > "$backup"; then
        rm -f "$backup"
        error "Could not archive the old PostgreSQL volume — aborting before stopping the database."
    fi
    if [[ ! -s "$backup" ]]; then
        rm -f "$backup"
        error "The old PostgreSQL volume archive is empty — aborting before stopping the database."
    fi
    info "Stopping web and PostgreSQL to replace the data volume..."
    docker stop flai-web flai-postgres >/dev/null 2>&1 || true
    docker rm flai-postgres >/dev/null 2>&1 || true
    docker volume rm "$volume" >/dev/null
    info "Starting fresh PostgreSQL $target_major and restoring the dump..."
    docker compose -f "$COMPOSE_FILE" up -d postgres
    status=""
    for attempt in $(seq 1 60); do
        status=$(docker inspect -f '{{.State.Health.Status}}' flai-postgres 2>/dev/null || true)
        [[ "$status" == "healthy" ]] && break
        sleep 2
    done
    if [[ "$status" != "healthy" ]]; then
        error "PostgreSQL $target_major did not become healthy — the dump is at $dump and the old volume archive at $backup."
    fi
    if ! docker exec -i flai-postgres psql -v ON_ERROR_STOP=1 -U "$pg_user" -d "$pg_db" < "$dump" >/dev/null; then
        error "Restoring the PostgreSQL dump failed — the dump is at $dump and the old volume archive at $backup."
    fi
    info "PostgreSQL migrated to $target_major (dump: $dump, old volume: $backup)."
}

resolve_models_mode() {
    if [[ "$MODELS_MODE" == "ask" ]]; then
        if [[ -t 0 ]]; then
            echo ""
            echo "Download the default models for this hardware now?"
            echo "  auto: only this tier's defaults (12-23 GB). Admin -> Model Hub can do it later."
            read -r -p "Download models? [Y/n] " answer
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
        info "Models: auto (only this hardware's defaults)."
    else
        DOWNLOAD_MODELS=false
        info "Models: not downloaded. Choose them later in Admin -> Model Hub."
    fi
}

main() {
    echo "============================================"
    echo "  FLAI v14.3 — Deployment Script"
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
        warn "Build/launch interrupted. Check the output above and the hints."
    fi

    if [[ "$RUN_TESTS" == "true" ]]; then
        run_tests
    fi

    echo ""
    echo "============================================"
    info "Deployment complete!"
    echo "============================================"
    echo "  Web UI:   http://localhost:5000"
    echo "  Health:   http://localhost:5000/health"
    echo ""
    echo "  Next steps:"
    echo "  1. Open the interface in your browser: http://localhost:5000 (from the network — http://<server-ip>:5000)"
    echo "  2. Set your own admin password:"
    echo "       docker exec flai-web flask admin-password YourSecurePassword"
    echo "  3. Log in as admin on the login page"
    echo ""
    echo "  Useful commands:"
    echo "  Start:    docker compose -f $COMPOSE_FILE$PROFILES up -d"
    echo "  Logs:     docker compose -f $COMPOSE_FILE logs -f"
    echo "  Stop:     ./deploy.sh --down   (the camera sidecar too)"
    echo "============================================"
}

main "$@"