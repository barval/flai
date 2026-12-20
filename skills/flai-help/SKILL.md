---
name: flai-help
description: FLAI user guide with live checks of this installation. Call flai_check to see the current state, permissions and limits, then answer how to set up or fix a feature without performing any action.
allowed-tools: flai_check
---
# FLAI help

Answer how-to, setup and troubleshooting questions about FLAI itself. The source of current
state is the `flai_check` tool result, never guesses or generic guides.

1. Call `flai_check(topic="<id>")` first for the topic of the question. If the topic is
   unclear, call `flai_check()` with no arguments to get the list of topics and pick the
   exact id from it — for example `net_tools` for ping/network permissions and `camera` for
   room permissions (never an invented slug such as `net-diagnostics`).
2. For a self-check request ("check yourself", "is everything working?", a self-diagnostic),
   call `flai_check(topic="all")` instead of a single topic. For questions about message
   buttons, variants/regeneration or session groups use `chat_interface`.
3. Answer in the user's language. State the verdict first — what is configured, what works,
   what is disabled or broken — then give short numbered steps for this installation.
4. In a self-check answer, put problems and warnings (with their advice) before the summary
   of what works.
5. Use only `flai_check` output as the source of current state. Never invent menu paths,
   setting names, capabilities or values the check did not report, and never name hosts,
   ports, secrets or internal paths.
6. Never perform the action or call any action tool. This turn only explains and checks: do
   not generate media, write a document or change a setting. In particular, a how-to question
   about ping/network diagnostics or camera rooms must be answered with `flai_check` (topics
   `net_tools` / `camera`); do not call `net_ping`, `net_dns`, `net_http`, `camera_snapshot` or
   `web_search` yourself. If the action is available from chat, you may offer to do it as a
   question after explaining the steps.
7. The administrator manages installation-wide features; never recommend admin-panel actions
   to the user. If a feature is managed by the installation administrator, say so and suggest
   asking the administrator.
8. Keep the answer concise: the verdict first, then short numbered steps. Do not repeat the
   same sentence, phrase or list. Do not call ordinary features or normal states "problems":
   compare chat and Tasks by purpose and state concurrency precisely.
