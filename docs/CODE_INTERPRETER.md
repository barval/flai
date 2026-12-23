# Code interpreter in chat

The `run_python` tool runs Python for data work inside an optional CPU sidecar:
`pandas`, `matplotlib` and `openpyxl` are installed in the container, every run
gets a fresh working directory, and files the script writes there are saved as
generated documents of the caller.

## Enabling

```bash
./deploy.sh --with-code-interpreter
# or:
docker compose -f docker-compose.gpu.yml --profile with-code-interpreter up -d code-interpreter
```

`deploy.sh --with-code-interpreter` writes `CODE_INTERPRETER_ENABLED=true`,
`CODE_INTERPRETER_URL=http://flai-code-interpreter:8031` and a generated
`CODE_INTERPRETER_API_TOKEN` into `.env`. The tool is offered to the model only
while the sidecar's `/health` answers; when the container is stopped the tool
disappears from the catalogue and chat works as before.

Settings in Admin → Settings → Code interpreter:

- `CODE_INTERPRETER_ENABLED` — master switch; also requires a URL.
- `CODE_INTERPRETER_URL` — sidecar address; empty disables the tool.
- `CODE_INTERPRETER_API_TOKEN` — shared Bearer token (secret, masked in the panel).
- `CODE_INTERPRETER_TIMEOUT_S` — wall-clock limit for one run (default 60 s).
- `CODE_INTERPRETER_DAILY_RUNS` — runs per account per day; `0` disables the ceiling.

The sidecar reads its own resource ceilings from the compose environment:
`CODE_INTERPRETER_MEMORY_MB` (1024), `CODE_INTERPRETER_MAX_FILES` (10),
`CODE_INTERPRETER_MAX_FILE_MB` (10), `CODE_INTERPRETER_MAX_OUTPUT_MB` (25),
`CODE_INTERPRETER_MAX_OUTPUT_CHARS` (40000) and `CODE_INTERPRETER_FILE_SIZE_MB` (20).

## What a turn does

1. The model calls `run_python` with `code` and, optionally, `documents` — a
   list of exact display names from `list_documents`. The web application
   resolves each document the caller may read (own or shared), checks the
   documents-folder containment and sends the bytes to the sidecar in the
   `files` array.
2. The sidecar writes the inputs and `script.py` into a temporary workspace and
   runs `python -I script.py` as its unprivileged user with CPU, address-space,
   file-size and descriptor limits. `MPLBACKEND=Agg` is set, so `matplotlib`
   saves charts without a display.
3. After the run the sidecar returns stdout, stderr, the exit code and every
   file created in the working directory whose extension is one of `.png`,
   `.svg`, `.csv`, `.xlsx`, `.json`, `.txt` or `.md` (bounded by the file and
   total limits).
4. The web application saves each returned file as a generated document through
   `documents_write.write_document_file()`: PNG charts become previewable
   documents, XLSX workbooks are reopened with `openpyxl` and rewritten through
   the existing multi-sheet pipeline, CSV rows go through the CSV writer, and
   SVG is validated by the existing SVG safety check. Quota, storage limits and
   the generated-document rules are therefore the same as for `write_document`.
5. The tool result shows the truncated stdout/stderr and the saved document
   names. A non-zero exit code or a timeout is returned as a `⚠️` sentence; the
   run still consumes one daily quota slot, and every run is recorded in the
   Redis audit list `code:audit` (login, exit code, seconds, files written,
   timeout flag) for 24 hours.

## Isolation and limits

The container drops every capability, runs as a non-root user, has a read-only
root filesystem and a writable `tmpfs` at `/tmp`, and lives on the internal
Docker network `flai_code_interpreter_network` shared only with `web`. It has
no route to the internet, PostgreSQL or Redis. The code subprocess has no
access to the documents folder: it only receives the files explicitly named in
`documents`. Each run has `RLIMIT_CPU`, `RLIMIT_AS`, `RLIMIT_FSIZE` and
`RLIMIT_NOFILE` ceilings and is killed as a process group on timeout.

The interpreter is on the CPU lane and never takes `_gpu_lock`; it cannot block
chat or media generation. The container is an optional profile, so a host that
does not need it pays no memory or image size for it.

## Limitations

- No network, no shell commands beyond Python's standard library, no access to
  other users' files.
- Only the listed output extensions are accepted; executable files are ignored.
- PNG documents are generated-only and cannot be edited by `edit_document` or
  restored into a re-renderable state; edit the source code and run it again.
- The high-level task planner's `chat_tool` capability reaches `run_python`
  through the ordinary chat tool catalogue, like every other chat tool.
