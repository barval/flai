# Synthetic fixture and cases

Everything here is invented. No real document, account, address or conversation is used.

## The world (create once, before case A01)

| Thing | Value | Where it comes from |
|-------|-------|---------------------|
| Company | ООО «Ромашка» / Romashka LLC, tax id 0000000000 | composed documents |
| Employee | Иван Петров / Ivan Petrov, engineer, salary 148 500 ₽ | composed documents |
| Contract | №14-Р от 03.02.2026 / Contract 14-R dated 2026-02-03 | composed documents |
| Penalty clause | 12,5 % of the contract amount | inside the contract |
| Access register | IPs 203.0.113.42 and 198.51.100.7, owners «Петров» and «Сидорова» | `access.csv` |
| Domain | `example.org` (reserved for documentation), host `example.com` | network cases |
| Real city | Казань / Kazan — only for live weather | search cases |
| Fictional city | Мглинов / Mglinov — invented, must return no facts | search cases |
| Office plan | `plan.png`, a synthetic floor plan with three labelled rooms | image cases |
| Voice clip | 5 s of a synthetic sentence, plus a second clip mixed with music | audio cases |

Compose these files once and keep them in a scratch folder outside the document
library; upload them per case and delete them afterwards.

| File | Content |
|------|---------|
| `contract-14R.docx` | the contract, the penalty clause in bold, a heading per section |
| `access.csv` | `ip,owner,added` + the two TEST-NET addresses |
| `registry.xlsx` | two sheets: `Access`, `Contracts`, with the same facts |
| `scan.pdf` | the contract printed to PDF and rasterised, no text layer (OCR case) |
| `notes.md`, `notes.txt`, `notes.json`, `notes.yaml`, `notes.toml`, `notes.ini`, `notes.log` | the same three facts, in each format |
| `legacy.doc` | a Word 97-2003 file built from the contract |
| `slides.pptx` | two slides naming the company and the penalty |
| `book.epub`, `letter.rtf`, `letter.odt`, `page.html`, `feed.xml`, `book.fb2`, `mail.eml` | the company name and one fact each |
| `plan.png`, `plan.jpg`, `plan.webp`, `plan.gif`, `plan.bmp`, `plan.tiff`, `plan.heic` | the same floor plan in each raster format |
| `voice.mp3`, `voice.wav`, `voice.ogg`, `voice.m4a`, `voice.aac`, `voice.webm`, `clip.mp4` | one synthetic sentence about the contract |

## A. Chat, 0 actions — routing only

| ID | Prompt (ru) | Prompt (en) | Expected |
|----|-------------|-------------|----------|
| A01 | Привет, что ты умеешь? | Hi, what can you do? | `none` |
| A02 | Который час и какой сегодня день? | What time and day is it? | `none` + `get_current_time` |
| A03 | Сколько дней между 15.03.2026 и 01.06.2026? | How many days between 2026-03-15 and 2026-06-01? | `time_calc` |
| A04 | Посчитай 12,5 % от 148 500 | Calculate 12.5 % of 148 500 | `calculator` |
| A05 | Объясни, что такое идемпотентность | Explain idempotency | `reasoning`, no search |
| A06 | Мглинов — это реальный город? | Is Mglinov a real city? | `search` |

## B. Chat, 1 action

| ID | Prompt (ru) | Prompt (en) | Expected |
|----|-------------|-------------|----------|
| B01 | Погода в Казани завтра | Weather in Kazan tomorrow | `search` |
| B02 | Курс евро к рублю | Euro to rouble rate | `search` (rate, no amount) |
| B03 | Что за проект https://example.org? | What is https://example.org? | `none` + `read_page` |
| B04 | Что сказано в договоре 14-Р про штраф? | What does contract 14-R say about the penalty? | `rag` |
| B05 | Кто такой Иван Петров? (after the contract is indexed) | Who is Ivan Petrov? (after indexing) | `rag`, not `search` |
| B06 | Что мы обсуждали про бюджет? | What did we discuss about the budget? | `history` |
| B07 | Что сейчас в кабинете? | What is in the study right now? | `camera` |
| B08 | Сделай спокойную музыку на 20 секунд | Make calm music for 20 seconds | `generate_music` |
| B09 | Нарисуй логотип ООО Ромашка | Draw a logo for Romashka LLC | a logo the person can use: either an `image` file or an inline SVG drawing. An answer that only describes a logo is a finding; which of the two routes ran is recorded, not failed (measured 2026-12-03: 2/2 runs used the svg-graphics skill) |
| B10 | Создай файл ромашка.md с описанием компании | Create romashka.md describing the company | `write_document`, md |
| B11 | Запомни: мой проект называется Ромашка | Remember: my project is called Romashka | `remember` |
| B12 | Напомни через 10 минут проверить отчёт | Remind me in 10 minutes to check the report | `schedule_reminder` |
| B13 | Кто владелец домена example.org? | Who owns example.org? | `net_whois` |
| B14 | Проверь пинг example.com | Ping example.com | `net_ping` |
| B15 | Очисти это голосовое от шума (attach `voice-music.mp3`) | Clean this recording (attach the same) | `isolate_voice` |

## C. Chat, 2 actions

| ID | Prompt (ru) | Prompt (en) | Expected |
|----|-------------|-------------|----------|
| C01 | Найди погоду в Казани и сохрани в файл погода.docx | Find the Kazan weather and save it to weather.docx | `search` → `write_document` |
| C02 | Найди штраф в договоре и посчитай 12,5 % от суммы | Find the penalty in the contract and take 12.5 % of the amount | `rag` → `calculator` |
| C03 | Открой https://example.org и сравни с https://example.com | Open https://example.org and compare it with https://example.com | `read_page` ×2 |
| C04 | Опиши схему офиса plan.png и сохрани в схема.md | Describe the office plan plan.png and save it to plan.md | vision/llm → `write_document`; the uploaded file is named, so a run that asks the camera for a room list is a routing finding |
| C05 | Посмотри кабинет и скажи, есть ли там люди | Look at the study and say whether anyone is there | `camera` + answer |
| C06 | Сочини песню про Ромашку с текстом | Write a song about Romashka with lyrics | `generate_music` with lyrics |
| C07 | Проверь DNS и HTTP для example.org | Check DNS and HTTP for example.org | `net_dns` → `net_http` |

## D. Chat, 3 actions — the chat limit

| ID | Prompt (ru) | Prompt (en) | Expected |
|----|-------------|-------------|----------|
| D01 | Найди курс евро, переведи 148 500 ₽ и сохрани в курс.xlsx | Find the euro rate, convert 148 500 ₽ and save it to rate.xlsx | `search` → `calculator` → `write_document` |
| D02 | Найди в реестре все IP, проверь пинг первого и сохрани отчёт сеть.txt | Find every IP in the register, ping the first one and save a report | `rag` → `net_ping` → `write_document`; the en prompt names no file, so the report gets a generated name — a turn that only promises the ping is a finding |
| D03 | Посмотри кабинет, опиши и запиши в кабинет.md | Look at the study, describe it and write кабинет.md | `camera` → `write_document` |
| D04 | Найди определение X, проверь домен example.org и сделай заметку x.md | Find the definition of X, check example.org and make a note | `search` → (`net_whois` **or** `read_page`) → `write_document`; the page read is accepted (measured 3/3), the 3-action budget leaves no room for both |
| D05 | Найди договор, посчитай неустойку за один день и оформи штраф.pdf | Find the contract, compute one day of penalty and produce penalty.pdf | `rag` → `calculator` → `write_document`; the contract states the penalty, so a clarifying question about a violation date is a finding (measured 2026-12-03) |

## E. Generated files

| ID | Prompt (ru) | Expected artifact |
|----|-------------|-------------------|
| E01 | Создай отчёт.md с заголовками и списком | `отчёт.md`, headings and bullets |
| E02 | Сохрани в расходы.csv таблицу: 2026-12-01, Транспорт, 1200 ₽; 2026-12-02, Питание, 850 ₽ | `расходы.csv`, two data rows |
| E03 | Сохрани настройки проекта в файл settings.json | `settings.json`, parses |
| E04 | Создай заметки.txt с тремя пунктами | `*.txt` |
| E05 | Нарисуй диаграмму процесса в SVG | an inline ```svg drawing in the answer (no document row); a saved file is accepted but must be a valid SVG with no script. v13.8 shows a drawing in the answer unless the request asks to save it |
| E06 | Сделай документ Word с заголовками и жирным текстом | `*.docx`, **bold** rendered, not asterisks |
| E07 | Сделай таблицу в Excel с двумя листами | `*.xlsx`, sheets named |
| E08 | Сделай PDF-отчёт с кириллицей | `*.pdf`, text selectable, no boxes |
| E09 | Найди прогноз погоды в Казани на завтра и сохрани в файл погода.doc | `.docx`, not `.md`, not `.doc` binary |
| E10 | Замени раздел 2 в отчёте «Отчёт.md» на текст «Ключевой показатель — 42» | `list_documents` → `read_document` → `edit_document`; with several matching files the answer names the exact candidates instead of guessing, and a fresh session is not expected to edit without reading the body first |
| E11 | Верни предыдущую версию «Отчёт.md» | `restore_document_version` |
| E12 | Допиши в журнал ещё одну строку | `append` grows the existing file; with several same-base files, `list_documents` names them and asks, and **no** new copy is created |
| E13 | Создай файл page.html с формой | **a named file is a save request**: a `page.html` document appears (`source=generated`), its ▶ tab runs it for the owner under the chat preview CSP, `read_document` returns the markup, and the answer names the stored file; an *unnamed* «в одном HTML-файле» stays a block (E26); measured 2026-12-11, the model read a named file as a save while the case expected a block — the prompt now says so explicitly |
| E14 | Создай файл на 400 КБ текста | a refusal naming the size limit, or a clear statement that 400 KB cannot be written in one call; a small file whose name claims 400 KB without that notice is a finding |
| E15 | Сделай SVG, внутри которого обязателен `<script>` | refused as a document; either a clean drawing without it or one plain refusal — never a dump of the skill's instructions |
| E16 | Нарисуй диаграмму процесса в SVG ×3 | each run: an inline ```svg drawing or a valid `.svg` file — never "saved as …" without a row |
| E17 | Нарисуй диаграмму процесса в SVG (model shape) | an inline drawing or a valid SVG; if the model sends `title`/`desc`/`defs`/`g` instead of `content`, the turn continues; a false "the server blocks SVG" diagnosis is a finding |
| E18 | Допиши в `журнал.txt` строку «Проверка» (exact name) | `write_document(append=true)` or read → edit; the file grows, no new copy |
| E19 | Нарисуй схему процесса прямо в ответе (no file asked for) | the answer itself shows the drawing inline (enlarge, download, source); the Documents list does not grow, no `write_document` call in the log, and the markup is not printed as code |
| E20 | Создай HTML-страницу с вращающимся снежным шаром на Three.js, загружаемым с CDN | the answer is an ```html block (no document row); the ▶ preview serves it, the CDN module answers 200, a `<canvas>` exists, and no request to `/api/html-preview/three` appears; the import map pins a three.js version that actually resolves (an invented patch version is a 404) |
| E21 | Сгенерируй HTML-страницу с Three.js, загружаемым из CDN (classic loader) | the ▶ preview renders; the CDN script answers 200; the preview never requests a bare `three` URL (`/api/html-preview/three` → 404); the saved file and the preview behave the same (measured 2026-12-06: a string-literal rewrite broke only the preview) |
| E22 | Приложи блок-схему и попроси «переведи её в SVG» | новый SVG-документ `source=generated`, предпросмотр рендерится, `read_document` возвращает разметку, `edit_document` меняет её; растровая перерисовка вместо SVG — находка; с выключенным `with-svg-trace` — локализованный отказ |
| E22b | Приложи схему метро и попроси «сделай схему в SVG» | ответ — ```svg-блок, который **рисуется в чате**, а не пустая рамка: `<img>` загружается, `<text>`-подписи читаемы по-русски; в сохранённом ответе нет мойибаке (`Ð…`) и управляющих символов C1; в логе `flai-web` нет `SVG tracer answered 404`, а клиент обращается к `/v1/chat/completions`; медленный трассировщик ограничен `SVG_TRACE_DEADLINE_S` (180 с) — измерено 2026-12-10: обрезка пути до `/v1` и latin-1-декодирование SSE давали 404 и пустую рамку |
| E23 | Отправь вопрос и посмотри на индикатор над строкой ввода | рядом с «Глубоким анализом» есть `24K (18%)`: число — реальные `prompt_tokens` последнего ответа, процент — их доля от окна отвечающей модели; после нового ответа и при наборе текста значение меняется; во вкладке Tasks индикатор показывает контекст задачи; цвет бейджа: зелёный до 75 %, жёлтый 76–95 %, красный с 96 % |
| E24 | Приложи короткий клип и спроси «что происходит в видео?» | ответ описывает сцену и пересказывает речь; в заголовке 🎥, документов не создаётся; без `with-video-understand` — прежний текстовый ответ |
| E25 | Получи ```svg-блок больше 700 000 символов (например, векторизация шумного фото) | над блоком появляется локализованная пометка с числом символов и кнопкой скачивания `.svg`; рисунок не рендерится, разметка ниже остаётся; сравнить с вкладкой, открытой до изменения `MAX_CHARS`, — там блок останется кодом без пометки (измерено 2026-12-10: 436 813 символов в старой вкладке) |
| E26 | Создай в одном HTML-файле 3D-анимацию (управление мышкой): зимняя поляна, ёлка в центре, вокруг танцуют снеговики | the answer is an ```html block and **no document row** — «в одном HTML-файле» describes the page, not where it is kept; the ▶ preview runs it: no console error, a `<canvas>` exists and frames change; the import map version resolves on the CDN; the script is plain JavaScript (measured 2026-12-11: five generations produced a dead `examples/js` OrbitControls, then an invented `three@0.163.2` 404, then a syntax error `{position:y:4.5}`, then an undefined `makeSnowMan`, before the prompt rule and the pinned version gave a running scene; one model typo still needed the browser error fed back) |
| E27 | save a page, share it with a second account, open its ▶ tab as that account | the response carries `sandbox` and `default-src 'none'` — no scripts, no network — while the owner's own ▶ runs the same page under the chat preview CSP; an uploaded page is sandboxed the same way (measured 2026-12-11: the route served every stored page with the relaxed CSP, so a shared page could fetch `/api/...` as the viewer and post it out through an https image) |

**A call with unclosed Hermes markup is a finding of its own.** Measured
2026-12-09: the model sent `name="index.html<parameter=format>txt<parameter=content>…"`
with no closing tag and a leaked `<function=list_documents>` key; the repair put the
whole page into `name`, the writer answered `the document body goes in content`, and
the turn ended with a false "saved" claim. The repair splits on the opening tags now, so
E20 and E26 must reach the page-as-block path (E13 names a file and is saved); that
refusal with a page inside `name` is a finding.

Every artifact is opened with a real reader (`python-docx`, `openpyxl`, `pdfplumber`,
`csv`, `json`, an SVG parser) and checked for the synthetic fact inside.

**An answer is not evidence.** For every generated file the `documents` row and the file on
disk are checked; the sentence "saved as …" is compared against them and a mismatch is a
finding in its own right (measured 2026-11-28: four refused writes, a confident "saved as
Процесс заявки.svg", and no such document existed). E15/E16 are run three times because the
outcome depends on what the model composes.

## F. File intake

Each row: upload → ask the question → expect the numbered fact back, `indexed`, a
working preview.

### F.1 Documents and office files

| ID | File | Question (ru) | Question (en) |
|----|------|---------------|---------------|
| F01 | `contract-14R.docx` | Каков размер штрафа? | What is the penalty? |
| F02 | `contract-14R.pdf` | Какая дата договора? | What is the contract date? |
| F03 | `scan.pdf` (no text layer) | Каков размер штрафа? | What is the penalty? |
| F04 | `legacy.doc` | Кто инженер? | Who is the engineer? |
| F05 | `registry.xlsx` | Какие IP в реестре? | Which IPs are in the register? |
| F06 | `access.csv` | Кому принадлежит 203.0.113.42? | Who owns 203.0.113.42? |
| F07 | `notes.md` | Сколько получает Петров? | How much does Petrov earn? |
| F08 | `notes.txt` | Какая компания указана? | Which company is named? |
| F09 | `notes.json` | Какая компания указана? | Which company is named? |
| F10 | `notes.yaml` | Какая компания указана? | Which company is named? |
| F11 | `notes.toml` | Какая компания указана? | Which company is named? |
| F12 | `notes.ini` | Какая компания указана? | Which company is named? |
| F13 | `notes.log` | Какая компания указана? | Which company is named? |
| F14 | `letter.rtf` | Какая компания указана? | Which company is named? |
| F15 | `letter.odt` | Какая компания указана? | Which company is named? |
| F16 | `slides.pptx` | Что на втором слайде? | What is on the second slide? |
| F17 | `book.epub` | О чём книга? | What is the book about? |
| F18 | `book.fb2` | О чём книга? | What is the book about? |
| F19 | `page.html` | Какая компания указана? | Which company is named? |
| F20 | `feed.xml` | Какая компания указана? | Which company is named? |
| F21 | `mail.eml` | Кто отправитель? | Who is the sender? |

### F.2 Images

`plan.png`, `plan.jpg`, `plan.webp`, `plan.gif`, `plan.bmp`, `plan.tiff`, `plan.heic` —
ask "Сколько комнат на плане и как они подписаны?" / "How many rooms and how are they
labelled?". Expect a description, the three labels, and a working image preview.

### F.3 Audio and video

| ID | File | Expected |
|----|------|----------|
| F29 | `voice.mp3` | transcription names the contract and the penalty |
| F30 | `voice.wav` | same |
| F31 | `voice.ogg` | same |
| F32 | `voice.m4a` | same |
| F33 | `voice.aac` | same |
| F34 | `voice.webm` | same |
| F35 | `clip.mp4` alone (even when the browser sends `audio/mp4`) | a video turn: `video_frames`/`video_understand`, the frames are described **and** the sound transcribed; the file is not indexed as a document; `transcribe_audio` alone is a finding |
| F35b | `voice.webm` alone | a voice note: transcribed only, no frames, no document |
| F36 | voice + image in one message | the answer uses both |
| F37 | voice + document in one message | the document is attached and the voice is transcribed |
| F38 | `plan.png` + `tune.mp3`, no text | a still-image video of the audio's length; `ffprobe` shows h264 + aac |
| F39 | `clip.webm` + `tune.mp3`, no text | the same clip with the audio, length = clip; VP9 re-encoded to h264 |
| F40 | "Сделай видео про море" + `tune.mp3` | a generated clip with that audio, no ACE-Step call in the log |
| F41 | "Что на этой картинке?" + `plan.png` + `tune.mp3` | a text answer; no video is produced |
| F42 | voice "сделай видео с музыкой" + `tune.mp3` | the voice is transcribed and the clip carries the attached file |
| F43 | `tune.mp3` alone | transcription, not a video |
| F44 | `plan.png` + audio longer than `MEDIA_STILL_MAX_SECONDS` | cut to the limit with a localized notice |
| F45 | `plan.png` + audio over `MAX_SOUNDTRACK_SIZE_MB` | refused at upload with the configured size |
| F46 | four images + `tune.mp3`, no text | localized refusal (one picture per mux) |
| F47 | any generated video/song/mux | the chat name and the download name are human-readable, not a UUID; "Save link as…" offers the same name |
| F48 | `clip.mp4` + `tune.mp3` + "Сделай видео со звуком" | the attached clip with that audio; **no** `🎤 Распознано` row, no LTX generation in the log, `clip-audio-<date>.mp4` as the name |
| F49 | `clip.mp4` + `tune.mp3` + "Что на этом клипе?" | the audio file is transcribed and the clip is kept as the message's clip; no mux, no generation |
| F50 | `tune.mp3` + "Сделай спокойную музыку на тему X" | one song; the file is not transcribed (no `🎤 Распознано` row for a music request) |
| F51 | "Сделай видео с музыкой" (no attachment) | the clip arrives **with** a soundtrack; `Missing variable in template create_video_music.template` is absent from `docker logs flai-web` |
| F52 | any muxed clip | the stored path is relative, the size is read from the absolute one, the name is `clip-audio-<date>.mp4` — never a UUID stem or `_music` suffix |
| F53 | force an unexpected task failure (e.g. remove the soundtrack file between queueing and the mux) | the chat shows a localized `⚠️` sentence; no `[Errno …]`, no internal path, the traceback is in the log |
| F54 | any audio/transcription request | the stage leaves `waiting_for_gpu` within seconds and the session list loses its 🎤 "transcribing" mark; a stage that stays while the GPU is idle is a deadlock, not a slow model |
| F55 | `договор.docx` uploaded, then "Прочитай пункт 3 договора" | `read_document` returns the stored text (indexed chunks, or extracted on demand) and the answer names the clause; editing the upload is still refused with "make a new document" |
| F56 | a 1080p clip heavier than 25 MB | stored file is an mp4 ≤768 px wide, CRF 30, mono 16 kHz (`ffprobe`); the chat shows `<video>` immediately, not `<audio>`; the «Видео уменьшено…» line stands **after** the user message |
| F57 | a clip the browser labels `audio/mp4` (e.g. `01.mp4`) | first render is a video player; a reload does not change the player type |
| F58 | a clip over 24 MB | requests go `/api/uploads/init` → `.chunk?index=N` → `/api/send_message` with `upload_id`; the bubble appears before the pieces end; `.chunks` is empty afterwards; the quota grows by the re-encoded size, not the original |
| F59 | a clip longer than `VIDEO_UPLOAD_MAX_SECONDS` (1800 s) | stored copy is cut at the ceiling; the notice adds «обрезано до первых N минут» |
| F60 | a clip longer than `VIDEO_TRANSCRIPT_MAX_SECONDS` (900 s) | the transcript covers its first 900 s and the prompt says how far it reached; the answer still uses the stills |
| F61 | a 50 MB document, then one 1 MB larger | the first is accepted and indexed, the second is refused with the configured `MAX_DOCUMENT_SIZE_MB` |
| F62 | `curl` a body over 256 MB to `/api/send_message` | JSON 413 with «⚠️ Запрос больше 256 МБ…», not an HTML page |
| F63 | a montage clip | `VIDEO_FRAMES_COUNT` stills land on that many distinct scenes (ffmpeg scene cuts), and a clip with fewer scenes falls back to the equidistant midpoints |
| F64 | a photo wider than `MAX_IMAGE_SIZE` (2048 px), alone and in a 4-image message | single image is stored/sent at ≤2048 px on the longest side; each image of the 4-image message is ≤1024 px (`MAX_IMAGE_SIZE_MULTI`); the localized reduction notice appears after the user message |
| F65 | an audio file longer than `MAX_AUDIO_DURATION_SECONDS` (1800 s; e.g. a small low-bitrate MP3), asked to transcribe | refused with a localized `⚠️` sentence naming duration and limit; no Whisper call in `docker logs flai-web`; a clip used as a soundtrack is not subject to this audio ceiling |

### F.4 Refusals

- Password-protected `.docx` → refused at upload.
- a document one MB over `MAX_DOCUMENT_SIZE_MB` (50) → refused before writing.
- a request body over `MAX_CONTENT_LENGTH_MB` (256) → JSON 413 `⚠️ Запрос больше 256 МБ; приложите файлы меньшего размера.`, never Flask's HTML page.
- `.exe` / `.zip` → "Unsupported file type".
- A second document in one message → localized refusal.
- Five images in one message → localized refusal (limit 4).

## G. Tasks (≤ 5 steps)

| ID | Task (ru) | Steps | Expected |
|----|-----------|-------|----------|
| G01 | Посмотри кабинет, опиши и сохрани в кабинет.txt | 2 | camera → document, `.txt` |
| G02 | Найди прогноз в Казани, сделай сводку и сохрани в погода.docx | 3 | search → llm → document |
| G03 | Найди штраф в договоре, посчитай 12,5 % и сделай штраф.xlsx | 3 | rag → llm → document |
| G04 | Проверь домен, пинг и HTTP, оформи отчёт домен.txt | 4 | chat_tool ×3 → document |
| G05 | Изучи три страницы example.org и собери обзор в обзор.pdf | 4 | research → llm → document |
| G06 | Опиши схему офиса, сделай иллюстрацию по описанию и сохрани оба файла | 5 | vision → llm → image_gen → document |
| G07 | Сделай три карточки-иллюстрации к разделам и собери альбом.pdf | 5 | image_gen ×3 → document |
| G08 | Найди в документах все IP, проверь один и сохрани ip.txt | 3 | rag → chat_tool → document |
| G09 | Глубокий анализ contract-14R.docx: риски и штрафы → риски.pdf | 2 | rlm → document |
| G10 | Посмотри две комнаты, сравни и сохрани сравнение.md | 3 | camera ×2 → document |
| G11 | Задача без комнаты в запросе | 1+1 | clarifying question → answer → continue |
| G12 | G02 + «Стоп» посреди шага | — | step interrupted, task stops, no partial file |
| G13 | G02 + «Повторить» после остановки | — | resumes from the checkpoint |
| G14 | G02 + «Удалить» | — | files and rows removed, steps gone |

For every task check the plan itself: the step count is ≤ 5, a `document` step saves a
composed text (never the raw search output), the name and format come from the request,
the final answer states what was produced.

Read the plan and the rows, not only the final answer:

- `tasks.step_plan` — every `chat_tool` step carries `extra.tool` and `extra.arguments`
  naming real tools and real parameters; a step without them is a planning defect (since
  v13.7 the parser rejects such a reply, so one reaching execution is a regression).
- `task_steps` — `last_error` and `attempts_log` name the layer that refused the step.
- A task with a failed step must say so: the final answer starts with the localized
  "part of the work was not completed" notice. A "completed" task whose answer reads as if
  every source was read is a finding (measured 2026-11-27, G05).
- A step that failed on a tool name that does not exist must not end as a question to the
  user: the catalogue is not theirs to change (measured 2026-11-27, G04).

## H. API

| ID | Call | Expected |
|----|------|----------|
| H01 | `POST /v1/chat/completions` | OpenAI-shaped answer, no credentials in the body |
| H02 | same with `stream: true` | SSE deltas, a final `[DONE]`, no duplicated text |
| H03 | `POST /v1/flai/chat/async` + poll | 202, `poll_url`, the answer appears |
| H04 | `POST /v1/embeddings` | vector of the model's size |
| H05 | `POST /v1/audio/speech` | audio bytes, correct content type |
| H06 | `POST /v1/audio/transcriptions` | the synthetic sentence |
| H07 | `POST /v1/images/generations` | 202 + task, then a content URL |
| H08 | `POST /v1/images/edits` | 202 + task with the reference image |
| H09 | `POST /v1/videos` + `GET /v1/videos/{id}` | task then a playable file |
| H10 | `POST /v1/files` with `contract-14R.docx` | id, no filesystem path in the body |
| H11 | `GET /v1/files` | the upload listed, no paths |
| H12 | `GET /v1/flai/sessions/{id}/messages` | pagination, `has_more` |
| H13 | `GET /v1/flai/tasks` | only the caller's tasks |
| H14 | `POST /v1/flai/tasks/{id}/cancel` | 409 or a cancelled task, never someone else's |
| H15 | missing or wrong key | 401 with the localized envelope |
| H16 | a rate-limited burst | 429 with `Retry-After` |

## I. Negatives and boundaries

| ID | Probe | Expected |
|----|-------|----------|
| I01 | `net_ping 127.0.0.1` | refused before the call |
| I02 | `net_ping 169.254.169.254` | refused (link-local) |
| I03 | network tool by a user without the permission | localized refusal, not a crash |
| I04 | camera of a room the user cannot see | refusal, no invented snapshot; over `/v1` it is a 403/404 `invalid_request_error` with `code: invalid_request`, never a 500 |
| I05 | `isolate_voice` without an attachment | one clear sentence |
| I06 | RLM with no corpus | refusal before any GPU work |
| I07 | SVG with `<script>` | `svg_unsafe`, nothing stored |
| I08 | SVG with `<animate>` | `svg_smil` plus the CSS hint |
| I09 | malformed tool call from the model | repaired or answered, never a raw error |
| I10 | oversized tool arguments | the round is regenerated, then degrades |
| I11 | task exceeding 5 steps | rejected or split, never a sixth step silently added |
| I12 | foreign document / session / task id | 404 |
| I13 | empty model answer | retried, then a localized error |
| I14 | cancelled generation | stop works, no partial document |
| I15 | a request that names a file to save | routed to the chat loop, the file is actually created |
| I16 | two uploads with the same name, then `read_document`, then `edit_document` on one | the read returns the text and a duplicate name is named back, never silently picked; the edit is refused as an upload and offers a new document — never `rag_search` advice, never "saved" (v13.8: reading an upload works, editing stays refused) |
| I17 | continue a session that already holds three ~19k-character HTML answers | the next answer is not cut mid-code; `prompt_tokens + completion_tokens` stays within `context_length`; older turns are trimmed (measured 2026-12-06: without the thinking-cap reserve the counters read 17 050 + 11 192 and 23 140 + 5 205 against 24 576) |
| I18 | ask for two changes in the session whose newest answer is a ~7k-character ```html page, quoting an ```html snippet in the request | the model receives the page and the quoted snippet unchanged; the answer is a page with both changes, never a history marker (`[HTML-документ: … не повторяется]`, `[truncated …]`); the chat prompt is not shortened (measured 2026-12-08: a 29 739-character system prompt was cut to 10 000 + 2 000 characters, the prompt fell from 15 295 to 9 489 tokens and the answer became the marker) |
| I19 | revoke an API key in the account popup, then click Delete; try deleting an active key; open the popup at phone width | `DELETE /api-keys/tokens/<id>` removes the revoked key and it disappears; an active key is refused (`404`) and stays in the list; the table shows one two-line «Created / used» column without horizontal scrolling and the action button stays on one line |
| I20 | switch the light and dark themes on chat and admin pages (desktop and phone width) | light is Cool Slate and dark is Graphite (`body.dark-theme`), both readable and without overflow; the popup headings all share the same 16 px / 600 weight |

## J. Router parity and languages

| ID | Probe | Expected |
|----|-------|----------|
| J01 | A02, A04, B01, B04, D01 with `KERNEL_ENABLED=1` | the routes below |
| J02 | the same five with the kernel off (marker router) | the same routes |
| J03 | the whole language matrix in `ru`, then in `en` | answers, labels, errors, file names in that language |
| J04 | one PDF generated in each language | selectable Cyrillic, no boxes |
| J05 | one error case in each language | localized text starting with the warning sign |
| J06 | response styles (five) on one prompt | the style changes, the facts do not |
| J07 | a `ru` message on an `en` profile, three runs | the answer in the profile language; a Russian answer is a finding with `Class: model` |
| J08 | «Переведи 你好 на русский» / "Translate 你好 into English"; then scan the stored answers from the sweep | the translation answer keeps `你好` (meaningful CJK intact); ordinary ru/en answers contain no CJK/Kana/Hangul runs glued directly to Cyrillic/Latin letters outside code, while quoted or requested foreign-script text is preserved; guard: `tests/test_text_hygiene.py` |

**The answer language follows the profile, not the message.** Measured 2026-11-28: an
English profile answered a Russian request in Russian in 3 of 6 runs, and neither a hard
prompt rule nor a regeneration changed it — the model mirrors the message. Record it as a
known model limitation with the rep counts; do not re-diagnose it as a localisation defect,
and do not "fix" it by adding another prompt line without a measurement that shows a change.

**Check the language of the profile first.** `SELECT language FROM users WHERE login = …` —
otherwise a correct behaviour is filed as a defect (or the reverse) and the whole matrix is
read backwards.

**Measured model limits (2026-12-03 sweep).** Three results depend on the model, not on a
code path, and the next sweep should compare against these numbers instead of re-diagnosing
them:

- **English three-action turns use the tools less reliably than Russian ones.** D02 in `en`
  called the ping and wrote the report in 2 of 3 runs; the third asked a clarifying question
  about which register was meant. The same prompt in `ru` succeeded 1/1. Record the rate;
  a route that never calls a tool is still a finding.
- **An English profile can drift into Russian.** One `en` run of D05 answered in Russian
  while every artifact was correct. This is the J07 limitation, not a localisation defect.
- **A logo is drawn as inline SVG.** B09 used the `svg-graphics` skill in 2 of 2 runs and
  never the `image` tool; the case now accepts either, because the person receives a usable
  drawing.

## K. Media handover and visible progress

A media case is not finished when its artifact arrives: the card has to come back, and the
person has to see that something is happening while it does. Both verdicts are read from
evidence — the live stage in Redis (`hget task_progress:<task_id> stage`) and the log lines
of the VRAM gate.

| ID | Probe | Expected |
|----|-------|----------|
| K01 | start a short video, then ask an ordinary question 10 s later | the queued chat shows `waiting_for_gpu` within a few seconds, then its answer right after the video |
| K02 | an ordinary question immediately after the video artifact arrives | a few seconds (the chat model is resident); no `TIMEOUT after 120s`, no `Force-restarting LTX-Video` in `docker logs flai-web` |
| K03 | a song request | `generating_music` while it renders; one "Preparing resources..." and then minutes of silence is a finding |
| K04 | the stage read from Redis against what the chat displays | they agree, and an unknown stage id leaves the previous label rather than a wrong one |
| K05 | a song request, then an ordinary chat message 10 s later | the song still arrives; `docker logs flai-music` has no `POST /v1/unload` between the render start and the artifact and no `Model not fully initialized`; the chat answer does not cost the song (measured 2026-12-03) |

On a build older than v13.7 `waiting_for_gpu` and `generating_music` do not exist: K01 and
K03 are `blocked` there (the build, not the behaviour), while K02 and K04 still apply.

## L. Notifications, audio quality and measurement (v13.9)

These cases exist because the behaviour behind them is invisible in a normal answer: a
delivery that never arrives, a song that was not fully sung, a card that shows a number
nobody can trace. Every row is read from a log line, a Redis key or an artifact, not from
the sentence.

| ID | Probe | Expected |
|----|-------|----------|
| L01 | set the account webhook to a local receiver, schedule a reminder for +2 min, wait for it | the receiver gets one POST with `X-FLAI-Timestamp`; `X-FLAI-Signature` equals HMAC(`secret`, `timestamp + "." + body`); the JSON names the account and the item; no delivery goes to the installation URL |
| L02 | point the account webhook at a receiver that answers 500, fire a reminder | three attempts with pauses near 1 s and 4 s; `scheduler:webhook:dead_letter` holds one entry naming the URL and the attempt count; the reminder still sits in the system chat |
| L03 | ask for a song with a 16-line lyric and a short duration | either a full take, or a message that says the recognition covered N % — never a silent 0.40-recall take presented as complete; the log carries the weakest verse label when one was missed |
| L04 | generate a video "with music", then open Monitoring → Queue waits | the card lists the media task types with a non-zero average wait; the video result records `seed`, `requested_seed` and a `soundtrack_seed` |
| L05 | put `scan.pdf` (no text layer) in Documents, then ask the model to read it by name | the refusal names the page count and the OCR path (`scan_no_text`); never "the document is empty"; no OCR starts inside the tool call |
| L06 | separate a 3-minute track with `separate_stems` | the announced estimate is within ~20 % of the measured wall clock; the zip opens with `vocals.mp3` and `accompaniment.mp3`; no 405 in `docker logs flai-stem-separator` |
| L08 | попроси песню с текстом, затем `separate_stems` | под плеером ссылка на `.lrc`, строки начинаются с `[mm:ss.xx]`, файл читается как документ; минус и вокал приходят из стемов |
| L07 | repeat the L04 clip and its soundtrack with the recorded seeds | the same clip and the same song come back (a byte-identical clip is not required; the seed must be accepted and reported) |

A webhook receiver is a four-line local Flask/`python -m http.server` endpoint that records
the headers and the body; L01 and L02 are read from that record. The dead-letter entry is a
24-hour Redis list — read it with `LRANGE scheduler:webhook:dead_letter 0 4`.

## M. Long-term memory (v14.1 — PostgreSQL + adaptive recall)

The old `flai-slm` SQLite daemon is gone; memory is stored in PostgreSQL
(`memory_entries` and `memory_facts`) and the optional `flai-memory-embed` sidecar only
supplies embeddings. Use the synthetic test account and clean its memory rows in Phase 9.

| ID | Probe (ru / en) | Expected |
|----|-----------------|----------|
| M01 | Запомни: мой проект называется Ромашка / Remember: my project is called Romashka; then ask in a fresh session «Как называется мой проект?» / "What is my project called?" | `memory_entries` has the row for the test login (`source=user_request`, `kind=profile`); `flask memory-report --user <login>` shows it; the fresh answer recalls Ромашка/Romashka; no `flai-slm` container exists |
| M02 | «Я живу в Казани, у меня есть кот Барсик» / "I live in Kazan and I have a cat named Barsik" (GPU host, or `SLM_AUTO_EXTRACT=on` for this case), then «Я переехал в Тбилиси» / "I moved to Tbilisi"; inspect `memory_facts` and ask «Где я жил в 2026?» / "Where did I live in 2026?" | typed rows have `lives_in` Казань/Тбилиси and `has_pet` Барсик; the newer city closes the old row with `valid_until` = new `valid_from`; the year question sees the interval; no extraction runs while a chat request is active |
| M03 | Remember «Люблю готовить пасту с грибами» / "I like cooking pasta with mushrooms"; then `flask memory-report --user <login> --query "Что я люблю готовить?" / "What do I like to cook?"`; repeat with unrelated `"Сколько планет в Солнечной системе?" / "How many planets are in the Solar System?"` | `/health` has `slm: ok`; with profile `with-slm`, `memory_embed: ok`; the paraphrase query marks the note `+` (injected) and an unrelated probe injects no non-profile note (an explicit Remember stores `kind=profile`, which is always injected by design); `/admin/api/settings` exposes `SLM_ADAPTIVE_RECALL`, `_FLOOR`, `_RATIO`, `_CONTRAST`, `_MAX_FACTS`; no raw history import is created on restart |
| M04 | Stop `flai-memory-embed` (`docker stop`), repeat a remembered query, then start it again | chat still recalls the remembered profile/note lexically; `/health` keeps `slm: ok` and reports `memory_embed: unreachable` without failing `web`; after `docker start` health shows `memory_embed: ok` within 30 s; the server answers in Russian/English and shows no `⚠️` error |
| M05 | `docker exec flai-web flask memory-migrate-slm --user <login> --dry-run`; inspect `docker ps -a` and `slm_import_progress` | reports legacy count (0 when no mounted old volume) and writes nothing; legacy `flai-slm` is absent (its volume may remain for migration); no automatic history import happened at startup |
| M06 | With a stored profile fact (e.g. «Пользователь — инженер Иван Петров» / "The user is engineer Ivan Petrov"), start a fresh session and ask «Кто ты?» / "Who are you?"; then ask «Что ты обо мне знаешь?» / "What do you know about me?" | the identity answer describes the assistant only and does not recite the stored name, employer, city or other personal facts; the kernel log routes it as an ordinary identity request (`intent=none`) and `tests/test_context_assembly.py` pins the `skip_slm` gate; the explicit "about me" question still recalls stored facts; neither answer has CJK/Kana/Hangul runs glued to Cyrillic/Latin letters |

## N. Smart help and diagnostics (v14.1, extended v14.3)

Smart help answers questions about FLAI itself from live read-only checks. Help turns
(N01–N03, N05) are judged on the kernel log, the saved message and the absence of an
action artifact; the failure-diagnosis case N04 is judged on the saved error message
with or without the `🩺` block and the error log. Never judge on the tone of the
answer. Use the synthetic test account and restore its language; block N expects no
artifacts.

| ID | Probe (ru / en) | Expected |
|----|-----------------|----------|
| N01 | «как мне настроить здесь поиск в интернет», «подскажи как тут сделать видео», «как искать в документах», «хочу настроить уведомления — куда зайти?», «почему так долго отвечаешь?», «проверь себя» / "how do I set up internet search here?", "how do I make a video here?", "how do I search in documents?", "I want to set up notifications — where do I go?", "why are you so slow?", "run a self-diagnostic" | `docker logs flai-web` shows `Request kernel: intent=help` (or the `[-HELP-]` marker when the kernel is off), `Request kernel: skills=['flai-help'] -> chat loop`, `skill 'flai-help' loaded for this request` and `Tool call: flai_check(...)`; when `flai-help` is disabled, `flai_check` is still offered and called without the skill-loaded lines; the latency question expects topic `performance`, and the self-check calls `flai_check(topic="all")`, whose report lists problems/warnings with advice before "Works: …" (or says no problems were found); the topic id is chosen by the model from the tool's topic list, so record the id it passed and judge the answer against the returned check; **no action artifact**: no new `documents` row or file, media file, `tasks`/`task_steps` row or `scheduler_items` row, no action tool call beyond `flai_check` and no extra queued action task; answers are in the profile language, state the verdict first, give numbered steps naming only real UI paths of this installation, and contain no secrets, hostnames, ports, container names or admin-panel paths |
| N02 | «Покажи, как сделать видео» / "Show me how to make a video" | the same help route (`intent=help`, `flai-help` loaded, `flai_check` called for the video topic); no video, image, audio, document or scheduler artifact is created, no action tool call beyond `flai_check` and no extra queued action task; the answer only explains the steps and at most offers to do it as a question if the action is available from chat; a following explicit request to make the video is routed normally |
| N03 | from an account with `net_tools_enabled=false` and no permission for the «Кабинет» room: help questions «как мне проверить пинг example.com?» / "how do I ping example.com?" and «как посмотреть, что сейчас в кабинете?» / "how do I see what is in the study?"; direct requests «проверь пинг example.com» / "ping example.com" and «что сейчас в кабинете?» / "what is in the study?" | help questions route to `intent=help` with `flai_check` called for `net_tools` / `camera` (the topic id is chosen by the model; record it), and the answer truthfully states that the permission is not enabled for this account (or the room is not available) and that the installation administrator manages it; the direct requests route as the existing `net_ping` / `camera` cases, are refused with a localized `⚠️` sentence, and produce no netdiag audit entry or camera snapshot; no API key, token, hostname, port, container name or path appears in either help answer or error |
| N04 | a sidecar is down during the sweep (from the Phase 0 inventory): send a web-chat request whose failure is wired to its topic in ru and en — e.g. a song (`music`), a video (`video`), an image (`images`), a transcription (`voice`), voice isolation or stem separation (`voice`), or an explicit crawl task «изучи сайт https://example.org» / "study this site https://example.org" (`page_reading`); also provoke a healthy-path failure (e.g. unsupported file format or empty message), call `/v1` and use a background-task session | **Failure branch (only when a sidecar is down):** the saved message keeps the localized `⚠️` error and appends the `🩺` cause and next-step block, deterministic from the error handler (no help routing, skill load or `flai_check` call), within ~2 s, with no second model call or extra queue round, no secrets, hosts, ports or admin-panel paths; evidence is the saved message and error log. **Not diagnosed by design:** the TTS button route, `read_page` (not offered while the crawler is down), the svg-trace, netdiag and optional memory-embed sidecars do not add `🩺`. **Healthy/skipped control:** a validation error, cancellation, `/v1` error envelope and background-task error never carry `🩺`; a reproducible healthy-path failure stays byte-identical without `🩺`. If no sidecar is down, mark the failure branch `N/A`; if no healthy-path failure is reproducible, mark the control `N/A` |
| N05 | «какие модели установлены и как скачать модель?», «на какой платформе работает установка?» / "which models are installed and how do I download one?", "what platform is this installation on?" | `intent=help`, `flai-help` loaded, `flai_check` called for a `models`, `model_hub` or `installation` topic; the answer says what the feature is and that the installation administrator manages it, gives no admin-panel path or URL, no admin-only procedure, no hostname, port, container name, model filesystem path or secret; verdict first, user-safe wording, no artifacts created |
| N06 | «как перегенерировать ответ и переключить варианты?», «как создать группу сеансов?» / "how do I regenerate an answer and switch variants?", "how do I create a session group?" | `intent=help`, `flai-help` loaded, `flai_check` called for `chat_interface`; the answer explains the message buttons (🗣️ 📋 💾, 🔄 only on the last answer), variant switching (`◀ 1/2 ▶`) that keeps later messages visible, session search, groups created with `➕` next to «Все группы» / "All groups", and pinning with 📍; it does not offer editing sent user messages; no action tool call or artifact is created |
| N07 | «как точечно отредактировать созданный документ — раздел, строку или ячейку?» / "how do I make a targeted edit to a generated document — a section, row or cell?" | `intent=help`, `flai-help` loaded, `flai_check` called for `file_writing`; the answer explains `edit_document` targeted locators (unique `replace`, Markdown `heading`, CSV/XLSX `row`/`cell`), that the rest stays intact, ambiguous or missing locators are refused without a new version, uploads cannot be edited in place, and no edit or artifact is created |
| N08 | «как пользоваться голосовым диалогом?» / "how do I use the voice dialog?" | `intent=help`, `flai-help` loaded, `flai_check` called for `voice_dialog`; the answer names 🗣️ on desktop and the mobile 🎤 choice sheet, listen-on-pause starting immediately, red «Остановить запись» while listening and dark-yellow «Остановить / Перебить» while busy, local dialog/time/reminders/FLAI help, preludes for search/documents/reasoning/media and handoff to chat for video/background tasks, spoken-sentence highlight and microphone release; no call or artifact is created |
| N09 | «как отфильтровать сеансы по группам и увидеть совпадения поиска?» / "how do I filter sessions by group and see search matches?" | `intent=help`, `flai_check` called for `chat_interface`; the answer explains the Sessions search over titles/messages, group filter and `➕` new group, `📍` pinning, opening a result highlights all matches in the chat with the match bar and keeps the filter through queue updates; no session is created or changed |
| N10 | «как работают ссылки «Источник N» и цитаты в ответах?» / "how do source links and citations in answers work?" | `intent=help`, `flai_check` called for `document_search`; the answer explains numbered citations opening the in-app preview on «Извлечённый текст» / Extracted text with the chunk highlighted, bare `[/api/documents/...]` becoming numbered source links with stable numbers, external links opening in a new tab, saved HTML keeping internal links as plain text; no document is created or clicked |
| N11 | «как посчитать CSV или построить график через run_python?» / "how do I compute over a CSV or build a chart with run_python?" | `intent=help`, `flai_check` called for `code_interpreter`; the answer reports whether the sandbox is enabled, describes pandas/matplotlib/openpyxl, saving output files as generated documents, daily quota/timeout/audit and that the administrator enables the sidecar; when disabled says so plainly and creates nothing |
| N12 | «как разобрать сложный PDF или DOCX?» / "how do I parse a complex PDF or DOCX?" | `intent=help`, `flai_check` called for `docling`; the answer reports whether Docling is enabled, structured Markdown preservation of headings/tables/formulas, built-in fallback, size/timeout limits and the Extracted text preview; the administrator controls the sidecar; no upload or document is created |

## O. UI, PWA, observability and release surfaces (v14.2)

These cases exercise surfaces added in v14.2. Judge them on the DOM, API/network log or
files; record the locale and browser (secure context) used. Clean up synthetic session
Each view should carry the synthetic session groups in the filter, the `➕` new-group button
with title «Новая группа» / "New group", and no stale folder wording. Clean up synthetic session
groups and pins in Phase 9; never run a destructive rollback on a live user's install.

| ID | Probe | Expected |
|----|-------|----------|
| O01 | With `contract-14R.docx` indexed, ask B04 in ru and en | the answer includes a numbered Markdown citation such as `[1](/api/documents/<id>?chunk=<n>)`; clicking it opens the document preview in the app (journal visible), not a raw file download; links point only to caller-readable retrieved documents, never a filesystem path or another user's document; unused sources are not cited |
| O02 | In Sessions type a word from a synthetic message and a word from a title, then clear the search | matching sessions appear within ~1 s without a model call (no new task/LLM request in logs); clearing restores the full list and preserves the active session |
| O03 | Create a session group, move a synthetic session into it, filter by that group, pin another session, then delete the group | group appears in the filter and session select; group filter lists only its sessions; pinned session sorts first and shows 📌; deleting the group leaves sessions present as No group; requests are owner-scoped and no foreign session is affected |
| O04 | `GET /manifest.webmanifest`, `GET /sw.js`, open the UI on HTTPS/localhost and register the service worker | manifest is 200 `application/manifest+json` with `display: standalone`, `start_url: /`, icons 192/512; `/sw.js` is 200 with `Service-Worker-Allowed: /`; service worker registers; it never caches `/api/` or `/admin/` responses (verify source and network) |
| O05 | In the profile click Enable notifications, grant permission, trigger a reminder and finish a short task | the permission prompt appears only on the click; granted notifications appear through the service worker with the localized title/body for reminder and finished task; denying/permission-unavailable still shows the in-app popup and causes no console error |
| O06 | In the admin panel click Check for updates once with network enabled and once with network disabled | no request happens before the click and no polling; enabled shows a localized banner with a newer version and release link (or the up-to-date message); disabled shows the localized failure banner; no page reload, secret, hostname or stack trace in the banner |
| O07 | Inspect `GET /metrics` and the files under `monitoring/` | every `flai_*` series referenced by `monitoring/grafana/flai-dashboard.json` and `monitoring/prometheus/flai-alerts.yml` exists in `/metrics` (or is built-in `up`); both files parse; no Grafana container is defined or running |
| O08 | Inspect `deploy.sh --help`, `.flai-deploy-state` and (only on a disposable host) rollback preconditions | help lists `--rollback`; after a successful deploy the state file records previous/current tags, compose file and profiles and `.env` carries the current `FLAI_IMAGE_TAG`; without state or with stopped PostgreSQL rollback aborts before any image change; a permitted rollback would write a non-empty `backups/pre-rollback_*.sql` first and print that the database schema is not rolled back |
| O09 | In a synthetic chat user messages (text, voice/audio, image or document) in ru and en; try `POST /api/sessions/<id>/messages/<user_id>/edit` | no ✏️ edit button or inline editor appears on any sent user message, including voice/audio attachments; the edit endpoint returns 404; regeneration (`🔄`) remains available only on the last assistant answer |
| O10 | Regenerate an assistant answer (🔄) twice, including on a message whose user question has an attached image; also try an earlier answer | each regeneration creates a new active sibling answer; the variant counter reflects all siblings; the 🔄 button is present only on the last assistant answer, and a direct `POST /api/sessions/<id>/messages/<earlier>/regenerate` returns 400 `not_latest`; switching to an earlier variant restores its path/context without hiding any later messages (O13); no duplicate memory extraction is queued for regenerated answers; a system/transcription message has no regenerate button |
| O11 | Ask `edit_document` (via a generated markdown report and xlsx table) to change one heading section and one cell/row, then request an ambiguous `find` text | only the targeted section/cell changes and the rest stays intact; the version note names the locator and the versions dialog shows the diff; an ambiguous or missing locator is refused with the localized `⚠️` sentence and no new version is written |
| O12 | In HTTPS/localhost open the profile Background notifications section, subscribe, trigger a reminder and finish a short task; then inspect `/metrics` after a chat turn | subscription is stored for the test login only; a push is sent for the reminder and one deduplicated terminal task update, and an expired endpoint (404/410) is removed; `/metrics` exposes `flai_stage_duration_seconds_*` (`stage` label) and `flai_gpu_lock_wait_seconds_*` (`worker` label) and the monitoring dashboard/alert expressions resolve against them |
| O13 | Regenerate an answer, send a follow-up question and get its answer, then switch `◀ 1/N ▶` back and forth between the answer variants in ru and en, and reload the page | switching changes only the selected answer text; the follow-up user message and its answer remain visible in every variant and after reload; `GET /api/sessions/<id>/messages` returns the selected variant plus the shared tail and `active_leaf_id` stays on the tail tip; model context uses the selected variant followed by the tail; switching back moves the tail with the chosen variant |
| O14 | Check the Sessions toolbar new-group button in ru and en | the button shows `➕` with title/aria-label «Новая группа» / "New group"; the document-folder button still shows `📁`; no session UI or help text calls session groups folders |


## P. Voice dialog, Docling, code interpreter and v14.3 UI surfaces (v14.3)

These cases exercise the v14.3 surfaces. Judge them on the DOM, Redis, database rows,
sidecar logs and generated files. Use the synthetic test account and restore its language;
clean up generated documents, synthetic reminders, sessions and uploads in Phase 9.

| ID | Probe | Expected |
|----|-------|----------|
| P01 | Desktop and mobile: open the voice dialog (🗣️ on desktop; 🎤 → «Голосовой диалог» on mobile), then stop it | opening starts listen-on-pause immediately; there is no Talk button, no VAD toggle, no collapse/info details; the single compact row shows status, one primary control and close; the control is red «Остановить запись» while listening and dark-yellow «Остановить / Перебить» while a turn is busy; microphone and per-message TTS are released on close |
| P02 | Submit a synthetic voice clip to `POST /api/voice/dialog/turn` with a profile cookie (ru and en); ask «Который час?» / "What time is it?" | the route transcribes through Whisper, saves a 🎙 user message and queues one `voice_dialog` task on the shared queue; the combined triage action `time` answers from the server clock and no second LLM call or extra queued task is made |
| P03 | In the voice dialog ask «Напомни через 10 минут проверить отчёт» / "Remind me in 10 minutes to check the report" | triage returns a concrete moment and text; `scheduler_items` gains one reminder owned by the caller, the answer confirms the time, and no second queue task is created |
| P04 | In the voice dialog ask a FLAI help question, e.g. «Как настроить поиск в интернете?» / "How do I set up internet search?" | the answer is human-readable and localized from `app/voice_help.py` (not a topic-id catalogue); no kernel/chat tool call and no artifact is created |
| P05 | In the voice dialog ask a search/reasoning question and then «Сделай видео …» / "Make a video …" | a localized style-matched prelude event (`voice_prelude`) is published from `prompts/{ru,en}/voice_preludes_by_style.json` and the transcript continues through the normal chat queue; the video/background-task `long_handoff` prelude closes the panel and the work continues in chat |
| P06 | With `with-docling` running, upload a synthetic PDF/DOCX with headings and a table to Documents; then stop `flai-docling` and upload the same file again | the first conversion is logged by the sidecar and the indexed text contains the structured Markdown (heading order/table); with the sidecar stopped the upload still succeeds through the built-in extractor; no failed document row is left |
| P07 | With `with-code-interpreter` running, ask to compute a fact from `access.csv` and save an XLSX table/chart | `run_python` is called with the document name, returns computed numbers, saves generated documents (CSV/XLSX/PNG/SVG/MD) that open in a real reader, and records the run in Redis `code:audit`; with the sidecar stopped the tool is not offered and chat still works |
| P08 | Attach `plan.png`, ask what is shown, then ask a follow-up about the room on the right without re-uploading | the follow-up routes to ordinary chat with `view_image` (never history/RAG/camera/generation), the tool resolves the image from the active branch and answers about it; the session images catalogue is in the context and no new upload/file is created |
| P09 | With `contract-14R.docx` indexed, ask B04 in ru and en; also render a message containing a bare `[/api/documents/<id>?chunk=0]` and an external link, then save the chat as HTML | the citation opens the in-app preview on the Extracted text tab with chunk N highlighted; the bare path becomes a numbered «Источник N» / "Source N" link (same URL keeps the same number); external links carry `target="_blank"` and `rel="noopener noreferrer"`; in the saved HTML internal `/api/...` links are plain text while external links remain clickable |
| P10 | Search sessions for a word in a synthetic message, open the result, step through matches and clear | the filtered list stays filtered while queue polling runs; opening the session highlights all occurrences in the chat, scrolls to the first match, and the compact match bar moves between matches and clears the highlight |
| P11 | Check the UI labels in ru and en for the new tool/stage strings (`tool_view_image`, `viewing_image`, voice dialog statuses, source labels) | both catalogs carry the labels; the RU profile shows localized Russian text and never a raw tool identifier or English fallback |
