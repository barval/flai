# Code interpreter sidecar

Optional CPU service behind the `with-code-interpreter` compose profile and the
`run_python` chat tool. It executes Python with `pandas`, `matplotlib` and
`openpyxl` inside a fresh temporary workspace per request and returns stdout,
stderr, the exit code and files written to the working directory.

```bash
./deploy.sh --with-code-interpreter
# or:
docker compose -f docker-compose.gpu.yml --profile with-code-interpreter up -d code-interpreter
```

`deploy.sh --with-code-interpreter` writes `CODE_INTERPRETER_URL=http://flai-code-interpreter:8031`,
`CODE_INTERPRETER_ENABLED=1` and a generated `CODE_INTERPRETER_API_TOKEN` into `.env`.

Limits are enforced twice — in the web client (`CODE_INTERPRETER_TIMEOUT_S`,
`CODE_INTERPRETER_DAILY_RUNS`) and inside the container (`CODE_INTERPRETER_MEMORY_MB`,
`CODE_INTERPRETER_MAX_OUTPUT_CHARS`, `CODE_INTERPRETER_MAX_FILES`,
`CODE_INTERPRETER_MAX_FILE_MB`, `CODE_INTERPRETER_MAX_OUTPUT_MB`,
`CODE_INTERPRETER_FILE_SIZE_MB`). The container drops every capability, runs as a
non-root user, has a read-only root filesystem and lives on an internal Docker
network shared only with `web` (no route to the internet, PostgreSQL or Redis).

Routes:

- `GET /health` — liveness and Python version, Bearer token required.
- `POST /run` — JSON `{code, files: [{name, content_b64}], timeout_s}`; returns
  `{ok, exit_code, stdout, stderr, duration, files: [{name, mime, content_b64, size}], timed_out}`.
