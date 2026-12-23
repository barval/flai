# FLAI Help Reference

Short how-to sections for the built-in help assistant. Each section is one topic: what the feature does, how a chat user can use it, and what limits apply.

### Search

## web_search
Ask in chat for fresh information ("what is the dollar rate today", "latest news about ..."). The assistant can search the web instead of answering from memory alone.

1. Type your question in chat. Naming a date or saying "latest/current" helps route it to search.
2. Check the answer: it cites the sources it used.
3. Optional: add your own free Tavily API key in the profile popup (click your name in the header and open the "Internet search via Tavily" section). The key is verified before saving, shown only masked, and gives 1000 credits per month. Without a key, search runs on the local SearXNG engine.
4. To test search, ask for a current fact such as the latest release of a project.

Limits: Tavily is tried first and the query falls back to local search automatically. The search service must be enabled on this installation by the administrator.

## page_reading
Paste a link and ask what is on it: "what does this page say?" or "summarize this article" with the URL in the message. The assistant opens the page in a real browser and reads its text.

For a whole site, ask explicitly to study it: "study this site and summarize its documentation". The pages are collected, saved as a document named after the domain in your Documents panel, and indexed for later questions.

Prerequisites: the page reader is an optional installation service enabled by the administrator; without it a link is not opened. Some sites block automated access; the assistant then falls back to ordinary web search. Pages behind a login are not reachable. A crawl stops after the configured page, depth and time limits and never fetches private or local addresses.

## net_tools
The assistant can run network diagnostics from chat when the optional diagnostics service is enabled and the administrator has granted your account access (off by default).

Ask in plain language with one host per request: "check DNS for example.com", "ping 8.8.8.8", "trace the route to ...", "check open ports on ...", "check HTTP response of ...", "measure speed to ..." or "whois for ...".

Results are short factual output from standard tools: DNS lookup, ping, traceroute, a scan of the top 100 ports, an HTTP request, iperf3 throughput and whois. Private and local addresses are always refused, one call covers one host, and calls are rate-limited (10 per minute, 60 per hour). A speed test needs an iperf3 server on the target host. Every call is logged for audit.

### Documents

## documents_upload
Open the Documents tab in the left sidebar. Press the ➕ button in the Documents tab to upload files; use the 📁 button to create a folder first if you want them organised.

Supported inputs include PDF, DOC/DOCX, TXT, Markdown, HTML, ODT, RTF, CSV, JSON, EPUB, XLSX/XLS, PPTX, FB2, XML, YAML, TOML, INI, CFG, LOG and images. Uploaded files are stored under your account and indexed for search: text documents are ready after indexing, images are described by the vision model, scanned PDFs are recognized page by page, and complex PDF/DOCX files can be parsed by Docling when enabled.

Limits: up to 50 MB per document, 1000 documents and 1024 MB of document storage per account (the administrator can change these). Identical files are stored once. A file attached directly to a chat message becomes a document in your library too. Deleting a document removes it from search and frees its space.

## document_search
Upload files in the Documents tab and once a document is indexed, ask questions in chat in ordinary words: "what does my contract say about termination?", "find the invoice from March". The assistant searches your indexed documents and answers from the matching fragments, naming the file when useful.

Use the 🔍 Search scope button in the chat composer to narrow the search to all documents, selected folders or a date range. Tick the checkbox on a document card in the Documents tab to select it for the Deep analysis corpus (clicking the card itself opens its preview); ordinary chat search covers every indexed document in the chosen scope.

Prerequisites: the document storage and embedding service must be running; the administrator enables them at installation. A newly uploaded document shows its indexing status on its card. A generated file the assistant wrote is not searchable until you tick the index switch on its card.

RAG answers cite retrieved chunks with numbered links such as [1](/api/documents/...). Clicking a citation opens the in-app preview on the Extracted text tab with the cited fragment highlighted. A bare document path shown as [Source N] becomes a numbered clickable source link; external links open in a new tab, while a saved HTML chat keeps internal links as plain text.

## document_ocr
Scanned PDFs and photographed pages have no text layer, so the assistant recognizes them with the vision model when they are uploaded to the Documents tab. Each page is rendered and read, and the recognized text is indexed like an ordinary document.

1. Upload the scanned PDF through the Documents tab and wait: the card shows indexing until the pages are processed.
2. Ask questions about it after indexing finishes.
3. If the time budget expires, the pages recognized so far are indexed and the card notes how far recognition reached; upload a cleaner or smaller scan, or split the PDF into parts, to cover the rest.

Limits: recognition needs the multimodal model and the PDF rendering tools on the server; the default budget is 30 minutes per document and the administrator can change it. PDFs that already contain text skip recognition and index directly.

## document_management
The Documents tab organizes your files in folders. Use 📁 in the Documents tab to create a folder, the pencil and trash buttons to rename or delete it (deleting a folder deletes its documents after confirmation), and the ➤ 📂 button or drag-and-drop to move documents. Expand or collapse folders with the arrow; checkboxes show how many documents and how much space are selected.

Open the 👥 share dialog on a document card to share it with other accounts of this installation. Sharing grants read-only access: recipients can preview, open and search it in their own questions, and nothing is copied. Revoke sharing there at any time; the change applies to their next question. Shared cards show who shared them and cannot be changed by the recipient.

Generated documents the assistant wrote carry a 🕘 history button: the last 10 versions are kept, can be compared and restored (a restore creates a new version). Uploads cannot be edited in place: ask the assistant to write a new document from them.

## file_writing
Ask the assistant to produce a file: "write a report as a document", "save this as a table", "draw the queue as a diagram". It can write Markdown, CSV, JSON, plain text, DOCX, XLSX, PDF and SVG documents into your library. HTML pages are answered in chat and saved only when you ask to keep them (press the 💾 button beside the page preview or ask to save it).

1. Describe the content and the format in chat. For tables, say "as a spreadsheet" or "as CSV".
2. The assistant answers with the stored file name and size. The file appears in the Documents panel marked as generated.
3. Tick the index switch on its card if you want it searchable and included in the knowledge graph; until then it is not indexed.
4. Ask to edit the file or restore an earlier version later. Generated documents support targeted edits: replace one unique snippet, a Markdown heading section, or a CSV/XLSX row or cell while keeping the rest; ambiguous or missing locators are refused without writing a version. Uploaded files are never edited in place.

Limits: text up to 256 KB per write, rendered files up to 5 MB, document quota applies. Tables must be passed as rows, which the assistant handles. Formula-like cells are stored as text. PDFs embed DejaVu so Russian text stays real text. SVG drawings are never indexed and accept CSS animation only.

## deep_analysis
Deep analysis is the multi-step reasoning mode for work across several documents: comparing contracts, extracting every exception from a policy, or building a report from a set of texts. The assistant works through the selected material in a loop instead of answering from a single retrieval pass.

1. Open the Documents tab and tick the checkboxes on the document cards for the corpus; green check marks show selected documents.
2. In the chat composer tick the 🔬 Deep analysis toggle. The counter shows how many documents are selected.
3. Type the question and send. You may attach one image alongside the question; the assistant describes it and adds the description to the corpus.
4. Progress stages appear in the chat; when finished the answer includes the analysis result.

Prerequisites: the toggle needs at least one selected document or an attached image; without material the send is refused and the toggle stays on. Deep analysis needs the reasoning model and the administrator must enable the feature. It is slower and uses more model calls than ordinary chat. The corpus has a size limit.

## knowledge_graph
The knowledge graph is a visual map of who and what your indexed documents mention and how those things connect. It is built from indexed chunks in the background while the installation is idle, and opens in the chat main window as a 3D cloud (2D when WebGL is unavailable).

1. Make sure the documents are indexed: the graph reads indexed content only. A generated document gains the graph button after you tick its index switch; generated drawings are never indexed.
2. Open the Documents tab and press the 🕸️ button on an indexed document card, or open the graph from the Documents panel header.
3. Drag to rotate, zoom with the wheel, click a node to list its neighbours and source documents, and right-click two nodes to draw the shortest relation path.

The graph is an exploration tool, not a replacement for search. Using it as a retrieval source is off by default and enabled by the administrator, who can also build or refresh a graph for an existing corpus. Extraction needs the multimodal model and runs only when nothing else is using the model.

## memory
FLAI remembers durable facts about you between chats: preferences, profile details, projects and standing instructions. Memory is stored in the installation's database and recalled into later answers automatically. You can also say "remember that ..." explicitly.

1. After a message that looks personal or explicitly asks to remember something, the assistant extracts short facts in the background when the model is idle.
2. Stored facts are recalled when they help the current question; the newest profile facts lead the answer context. A newer fact replaces an older contradicting one for the same subject and predicate, while the old value stays in history.
3. You do not manage memory from chat; the administrator can inspect or consolidate a user's memory with server tools. Deleting your account removes its memory.

Optional: a semantic embedding service improves recall by meaning rather than words; without it recall is lexical and memory still works. Automatic extraction is off on CPU-only installations by default because it takes one short model generation.

### Media

## images
Ask in chat for a picture: "draw a red fox in the snow", "generate a photo of a mountain lake at sunrise". To change an attached image, attach it and say what to change: "replace the background with a beach", "make the jacket blue". For a new similar picture, attach reference images and ask for something similar.

1. Type a clear subject, style and details. The aspect ratio follows the request when possible.
2. Attach up to 4 images to the message when you want an edit or new similar images based on references; attached images are resized automatically.
3. Wait for the generation to finish; the image appears as a chat message and can be downloaded or reused in a task. Ask follow-up questions about earlier images without re-uploading them (see chat_interface).

Prerequisites: the image generation service must be enabled by the administrator; it needs enough GPU/VRAM, or CPU where resolution is automatically halved to finish inside the time limit and the assistant tells you so. Image generation and editing share the GPU queue with chat, so a wait for the model to load is normal. A generation has a time limit and can be cancelled while running.

## svg_trace
Turn an attached picture into an editable SVG document: a diagram, chart, screenshot or logo becomes vector markup. Flowcharts and schematics with readable text are traced by the SVG model; photographs, illustrations and logos are vectorized geometrically. The result is shown inline in chat and stored as an SVG document only when you ask to save it.

1. Attach the picture to a chat message.
2. Write an explicit request: "trace this diagram as an SVG", "convert this screenshot to an editable drawing" or "vectorize this logo". A request to draw something new is image generation, not tracing.
3. The result previews inline; save it to keep it in the Documents library. A saved SVG can be read and edited by the assistant like other generated documents, and is never indexed.

Prerequisites: the administrator enables the optional SVG tracing service, which runs on CPU. Input is padded and scaled to a square canvas; transparent areas become white. Very detailed photos may be refused with a notice if the result stays too complex. Output size and document quota limits apply.

## video
Ask in chat to create a short clip: "generate a 5 second video of waves on a beach" or, with an image attached, "animate this picture". The clip is generated by the video backend configured on this installation: LTX-Video by default, or Wan 2.2.

1. Describe the scene, motion and duration in your message. Attach an image to animate it (image-to-video).
2. Send and wait: video generation is the heaviest task, so the queue unloads other models first and it can take from seconds to a few minutes.
3. The finished clip appears as a chat message and can be downloaded. Stop a running generation with the cancel button.

Limits: LTX generates up to 10 seconds at 24 fps; Wan generates 5-second clips and needs a 24 GB GPU, and is refused on CPU-only hosts. 8–12 GB cards may be capped to shorter or smaller clips. On a CPU-only installation resolution and length are reduced automatically to fit the time budget. The administrator must enable the video service and choose its backend.

## video_understanding
Attach a short video clip to a chat message and ask a question about it: "what happens in this video?", "what does the person say?", "is there a cat in the clip?". FLAI can watch the clip and answer in text.

Two paths may answer, chosen by the installation setting:
- a video-understanding model that reads frames and soundtrack together (needs its optional service and a capable GPU);
- a hybrid path that takes several still frames plus a transcription of the soundtrack and answers with the chat model.

1. Attach the clip with 📎 or send a recording from your device.
2. Type your question; with no text the assistant asks for a default description of the scene and speech.
3. Uploaded clips are re-encoded to a smaller copy automatically; longer or heavier files are cut and the chat notes it.

Limits: clip duration, frame count and size are capped by installation settings; the default limit for the video model is 120 seconds and the hybrid transcript cap is 900 seconds. Private or local links are not fetched. The administrator chooses the mode; if both paths are unavailable, the clip is not watched.

## music
Ask for a song or an instrumental track in chat: "write a cheerful song about summer" or "make 30 seconds of calm background music". The assistant creates lyrics when needed and renders an audio file.

1. Write the style, mood, length and lyrics; leave the lyrics empty for instrumental music.
2. Send the request; a song usually takes seconds to a few minutes while the music model loads and renders.
3. The finished track arrives as an audio message with playback and download.

Limits: duration is 10–600 seconds (default 30 s when no lyrics are given); about 6 seconds per lyric line is a good estimate. The music service is optional and the administrator must enable it. It needs a large share of GPU memory, so the chat model is unloaded while a song renders and reloads afterwards. On a CPU-only installation rendering is several times slower (around 8× real time measured).

## voice
Voice features work from chat:
1. Transcription: attach an audio file with 📎 or record a voice message with the microphone button. Up to 4 audio items per message are transcribed in order and the transcripts become the question. Default limits: 15 MB per audio file and 30 minutes per item.
2. Speech synthesis: press the 🗣️ button on an assistant answer to hear it read aloud. Use the voice-gender switcher in the header to choose a male or female voice when the backend offers both.
3. Voice isolation: attach a recording and ask to "isolate the voice" or "remove the noise and music". The cleaned audio arrives as a new message with a player and download; the original file stays unchanged.
4. Stem separation: attach a song and ask to "separate the vocals from the music". You get a zip with vocals and accompaniment.
5. Voice dialog: open 🗣️ to talk continuously; it listens on pause, answers locally for ordinary dialog, time, reminders and FLAI help, and hands heavier work to chat. See voice_dialog.

Prerequisites: Whisper transcription, a speech backend (Piper or Kokoro), voice isolation and stem separation are optional services enabled by the administrator. Isolation and separation are CPU or queue tasks that can take time on long recordings; they can be cancelled while running.

## camera
If cameras are connected, ask in chat about a room: "is there a cat in the kitchen?", "check every room for people". The assistant takes a fresh snapshot (one per room for "every room") and answers what is visible.

1. Ask in ordinary words, naming the room. The assistant knows the room names available to you.
2. For several rooms, ask explicitly: "check the living room and the kitchen", or "check every room" to sweep all rooms you may view (up to the installation's per-request cap).
3. Ask again for the current state; snapshots are fresh captures, not stored history.

Prerequisites: the camera service is optional and enabled by the administrator. Access is per user: the administrator grants which rooms or cameras your account may see; without permission you get a refusal. A room whose camera is offline is skipped and reported. Snapshots are analysed by the multimodal model, so a request may wait for the model and the GPU.

### Behaviour

## tasks
The Tasks tab in the left sidebar (between Documents and Sessions) runs long background jobs: a multi-page report, research across sources, a set of images, a spreadsheet from documents. Chat and Tasks are two ordinary modes, not problems: chat answers in a dialogue, while a task runs a multi-step job in the background. Tasks work at lower priority than chat and are paused whenever you chat, so chat stays responsive.

1. Open the Tasks tab and press ➕ to create a task; describe the result you want in the main window and send the description.
2. The planner makes a step-by-step plan; progress, steps, tool results and clarifying questions appear in the same window. Answer a question in the input box when the task shows "Awaiting answer".
3. Stop a running task with ■ and delete it with 🗑️. A task keeps its state across restarts.

Limits: chat and Tasks are served by priority queues, chat first. You may keep any number of chat sessions and tasks, but on one graphics card one request runs at a time: active chats are not served concurrently, the rest wait in the queue; at most one active task exists across the whole installation and its steps run only while no chat is active. A new chat request interrupts the current task step, which resumes afterwards. Its execution budget is 24 hours by default (waits do not count). The administrator must enable the Tasks feature; plan and step limits are configured on the server.

## scheduler
FLAI can act at a time, created entirely from chat:
- Reminder: a prepared sentence delivered later with no model work: "remind me tomorrow at 9 about the report", "every Friday at 16:00 remind me to send the timesheet".
- Action: real work that runs by itself using your tools and skills: "every morning at 8 check the news and save a summary to a file".

1. Ask in plain language with a concrete time. The assistant confirms the stored time ("🔔 Reminder set for ..."); check that answer before it fires.
2. Reminders arrive in the chat "🔔 Scheduler: reminders" and also appear in an on-screen popup; actions arrive in "🛠️ Scheduler: actions".
3. Inspect or delete any scheduled item in the profile popup: click your name in the header and open the Scheduled section. Deleting an item stops it.
4. Optional webhook: in the same profile popup set a URL and optional secret so account reminders are POSTed to your endpoint; the secret signs deliveries.

Recurrence is once, every N minutes (at least 15), daily, weekly on chosen weekdays, or monthly; one item covers several weekdays. Missed firings follow the installation policy. The administrator enables the scheduler; retries and expired runs are reported in the item's chat.

## chat_interface
The chat has a left sidebar with Sessions, Documents and Tasks tabs. The header shows the assistant name, model, response style, request counters and a cancel button while an answer streams.

1. Type and press Enter. Attach up to 4 images plus one document (📎) or record up to 4 audio items (microphone); images are resized automatically. Ask follow-up questions about earlier images without re-uploading them.
2. The assistant picks the answer path automatically (chat, search, documents, image, video, and so on); there are no commands to remember.
3. Header buttons switch language, theme and voice gender. The name button opens the profile popup: Scheduled items, Tavily key, webhook, notifications/Web Push and API keys.
4. Message header: 🗣️ read aloud, 📋 copy; on the last answer 🔄 regenerates a branch variant and ◀ 1/2 ▶ switches variants. 💾 in the chat header saves HTML. Long sessions are summarised; start a new chat with ➕.
5. In Sessions, search titles and messages, filter by group, create groups with ➕ next to All groups, assign a group in a session card, and pin with 📍. A search result highlights every match in the chat with a match bar and keeps the filter through queue updates. The connector row also has 🎤 (voice message) and 🗣️ (voice dialog; mobile opens a choice).

Limits: request body up to 256 MB, image 15 MB, audio 15 MB, document 50 MB; a larger video is uploaded in pieces up to 2 GB. Current context window usage appears in the composer.

## api
FLAI offers an OpenAI-compatible API under /v1: chat completions (streaming or not), async chat with polling, embeddings, speech synthesis, transcription, voice isolation, image generation and editing, video generation, files/documents and deep analysis. API requests go through the same router and GPU queue as web chat, so one model at a time still applies.

1. Click your name in the header to open the profile popup and find the API keys section.
2. Create a key with a name. The secret is shown once, so copy it immediately; only its hash is stored. Send it as `Authorization: Bearer <key>`.
3. Read the interactive reference at /v1/docs and the machine-readable /v1/openapi.json; both work without a key.
4. Revoke a key in the same popup when it is no longer needed; revocation takes effect on the next request.

Limits and prerequisites: API access is subject to the installation's per-user rate limit and a concurrent wait cap, and answers 429 when exceeded. A key belongs to one account and sees that account's documents, sessions and model settings. The administrator can tune rate limits and must enable features whose endpoints you call. The API is optional and does not replace the web interface.

## skills
A skill is a small instruction file the assistant can load on demand. The catalogue (name and description) sits in the prompt; the full instructions are loaded only when a request matches the skill, so a skill improves specific work without spending context on every message.

1. Just ask for the task; when a skill matches, the assistant loads it and follows its instructions. You can also ask for a specific skill by name if you know it, for example web research or document writing.
2. Bundled skills ship with FLAI (for example web research, documents, SVG graphics and network diagnostics). The administrator can install, upload, edit, enable or disable skills and may add localized variants.
3. If a skill needs a tool that is unavailable on this installation (for example a network tool whose service is off), the skill is not offered until the service is running.

Skills never grant extra permissions: the assistant acts with your account's permissions and tools. A skill is instructions, not a program, and cannot run code outside the existing tools.

## mcp
MCP (Model Context Protocol) lets the installation connect external tool servers. Their tools appear to the assistant under a namespaced name (mcp__server__tool) and are called over HTTP like other tools.

1. MCP servers are configured by the installation administrator; regular users do not add or change servers.
2. When servers are enabled, ask in chat for what they provide; the assistant can use the offered tools when the request matches.
3. Servers marked as user-scoped (for example some camera setups) are not offered in chat, because MCP calls carry no user identity and per-account permissions cannot be enforced inside them. Use the native chat tool for those cases.
4. If an MCP server is unreachable, its tools are silently absent for that request rather than breaking your chat.

Prerequisites: MCP must be enabled and at least one server reachable; the administrator sets the timeout and allowed tools. MCP tools run with the same safety rules as other tools, and their results are wrapped and size-limited.

### Administration

## models
The assistant runs local GGUF models loaded by llama.cpp through llama-swap: a multimodal model that understands text and images, a reasoning model for complex answers, and an embedding model for document search. Depending on the installation mode, one universal model can serve both the multimodal and reasoning roles.

1. The installation administrator chooses the models, downloads their files and adjusts context windows to the hardware. Chat users cannot switch models from chat.
2. If a model is missing, cannot fit in memory or fails to load, the assistant reports it; the administrator can inspect the model list and health diagnostics with the server's health and doctor tools.
3. A request waits while the needed model loads or while another model uses the GPU; the interface shows the current model and loading stage.
4. The answer header shows which model type produced the answer, its token counts and speed.

Prerequisites: model files must exist on disk and the model service must be reachable. The administrator configures models, VRAM fit and context lengths; users only choose conversation features.

## model_hub
Model Hub is an administration feature for finding and downloading extra GGUF models from Hugging Face. It searches Hugging Face for GGUF repositories, estimates whether a model fits this machine's GPU and RAM, downloads the file with resume support, verifies it and makes it available to the model settings. It also lists installed models and lets the administrator delete models that are not in use.

Regular users cannot download or remove models from chat. A new model can change which model answers your questions and how fast it is. If the installation is offline, Model Hub cannot reach Hugging Face; the administrator then places GGUF files on disk manually and refreshes the model list. A model selected for a role is reported as in use and cannot be deleted by mistake.

Prerequisites: outbound HTTPS access to Hugging Face for search and download, free disk space and a valid model repository. Gated or private repositories are refused, and non-commercial licenses are marked with a warning.

## settings_monitoring
Settings and monitoring are administration tools. The Settings page edits most installation parameters from a browser: saved values override the environment file, most apply without a restart (a few startup-only settings need one), secrets are masked and every change is audited. The administrator can reset a field to its environment value.

Health monitoring shows whether components work: the web app, PostgreSQL, Redis, llama.cpp via llama-swap, Qdrant, the image wrapper, Whisper and video, plus per-user statistics such as storage, sessions, messages, tasks, internet requests, token usage, files and documents. A health endpoint and a Prometheus-style metrics endpoint report live status; the administrator can view database sizes and host CPU, RAM, GPU and VRAM usage.

Regular users cannot open these pages. Settings you control yourself live in the chat header and profile popup: language, theme, voice gender, API keys, Tavily key, scheduled items and webhook. If a feature appears switched off, the installation administrator can check the health and settings pages.

## users_limits
User accounts, permissions, storage quotas and daily GPU budgets are managed by the installation administrator. Each account has an interface language, a response style, optional permissions (for example cameras and network diagnostics), document and upload quotas, an API key list and a daily GPU-time budget shown in the profile popup.

1. See your own limits and usage: the Documents panel reports document count and space, the profile popup shows the GPU budget for today and your API keys, and upload errors state when a quota is exceeded.
2. Free space by deleting unused documents, sessions or uploads you own. Deleting a shared document is owner-only, and revoking a share does not delete the file.
3. Ask the installation administrator to raise a quota or grant a permission (camera rooms, network diagnostics, higher storage or GPU budget); you cannot change these from chat.

Prerequisites: the administrator creates accounts and assigns service classes, which set queue priority. Quotas apply to new uploads and requests, not retroactively to existing data, and an account's data is removed when the account is deleted.

## branding_backups
Branding and backups are administration features. Personalization lets the administrator upload a custom header logo (PNG, JPEG or WebP up to 2 MB, scaled down to 128 px) or restore the built-in logo, and set the site name separately for each interface language. The site name appears in the header, browser tab and exported chats, and is included in backups.

Backups: the administrator can create and download full or users-only archives to the server's backup folder, restore an archive (which replaces current data, so use with care) or delete old archives. A backup contains the database dump and user files; branding settings are included in full backups.

Regular users do not manage branding or backups. A site name or logo change appears after the administrator saves it. The assistant never asks you for a backup password or admin credentials. If you need your data restored or deleted, ask the installation administrator.

## installation
Installation and hardware are managed by the installation administrator. FLAI runs as a set of Docker containers: the web app, PostgreSQL, Redis, llama.cpp via llama-swap with the model files, Qdrant for document vectors, and optional profiles for image generation, video, voice, music, search, crawler, network diagnostics, video understanding and SVG tracing. The deploy script detects the platform, picks the matching compose file and can download the models for the detected tier.

The installation has a GPU mode (NVIDIA recommended; AMD and Intel are experimental Vulkan) and a CPU-only mode with the same features at lower speed and automatically reduced media settings. Platform, accelerator, VRAM/RAM and model tier (default models and context windows) are detected or chosen at deployment; the administrator can view them in the hardware overview and doctor or health output.

Regular users cannot change the hardware, installed profiles or model tier. The assistant reports when a feature is disabled on this installation; ask the administrator to enable a missing profile or change the deployment.

## performance
Why answers can be slow:
1. Only one model runs on the GPU at a time. The reasoning model and the chat/multimodal model may be swapped when the task changes, which takes seconds to tens of seconds. Video, image, music and deep analysis also unload the chat model.
2. An answer waits in the queue if another request or a background task is using the GPU. Background tasks pause while you chat, but a running media task finishes first.
3. Long conversations make a bigger prompt and are trimmed or summarised; starting a new chat shortens history and usually speeds up the first token.
4. Reasoning and deep analysis spend time thinking before answering; image, video and music generation is much heavier than text.
5. On a CPU-only installation everything is slower and media resolution is deliberately reduced to finish in time.

What you can do: start a new chat when the session is long, wait for a running generation or queued request to finish, and avoid heavy media while you need quick chat answers. If speed drops suddenly or stays far below the installation's usual level, the administrator can check free memory, model placement, context window and which model is loaded; tuning is an administrator task.


## voice_dialog
The voice dialog is a continuous conversation mode in the web chat, separate from one-shot voice messages.

1. On desktop press 🗣️ beside the microphone; on mobile tap 🎤 and choose Voice dialog. Opening starts listen-on-pause immediately: speak, and the phrase is sent after a pause. The single primary button is red Stop recording while listening and dark-yellow Stop / Interrupt while a turn is transcribing, queued, thinking or speaking.
2. Ordinary dialog, time and date, reminders and FLAI help are answered locally by one compact triage call without a second model call. Search, documents, reasoning, media and camera play a short style-matched prelude and continue through the normal chat queue; video and background tasks close the panel and continue in chat.
3. The spoken sentence is highlighted like the regular per-message TTS. Audio is not stored as an attachment; only transcript and answer are saved. Closing, an error, reload or session switch releases the microphone and playback.

Prerequisites: the installation administrator enables the voice dialog, speech recognition and a speech backend (Piper or Kokoro). Recording and spoken reply lengths are capped by installation settings.

## code_interpreter
The optional code interpreter gives the assistant the run_python tool for data work in a sandbox with pandas, matplotlib and openpyxl.

1. Ask in chat to analyze a CSV/XLSX, calculate over data or build a chart. You can name library documents; they are copied into a fresh workspace for that run.
2. Files the script writes (PNG, SVG, CSV, XLSX, JSON, TXT, MD) are saved as your generated documents; stdout and errors return in the tool result.
3. Each run has a daily per-account limit and a wall-clock timeout; every run is recorded in the audit list. Python has no network or shell access outside the sandbox.

Prerequisites: the installation administrator enables the code interpreter sidecar. When it is not enabled or unavailable, run_python is not offered and the rest of chat keeps working.

## docling
Docling is an optional structured parser for complex PDF and DOCX files used before document indexing.

1. Upload a PDF or DOCX in Documents as usual. When Docling is enabled it converts the file to structured Markdown, preserving headings, tables and formulas before chunking.
2. If the parser is disabled, unavailable or cannot read the file, the normal built-in extractor takes over; upload and indexing still finish through the usual path. Scanned PDFs continue to page-by-page OCR when no text is extracted.
3. Extracted text is visible on the PDF preview's Extracted text tab and is used by document search.

Prerequisites: the installation administrator enables the Docling sidecar. Its per-file size and conversion timeout are set by the installation.
