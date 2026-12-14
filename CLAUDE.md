# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Running the App

Requires **Python 3.10+** (uses `str | None` union syntax). Only two pip dependencies (`requests`, `urllib3`); Tkinter is from the stdlib.

```bash
pip install -r requirements.txt
python -m app.main
```

The app requires a `config.json` in the project root (auto-created on first run). On first launch it will prompt via GUI dialogs for a missing API key or CS2 log path.

**Dev shortcut:** set the `OPENAI_API_KEY` environment variable before launching — `config.py` reads it at startup so you don't need to edit `config.json` or open the settings dialog.

## Building the Executable

Run from PowerShell:

```powershell
.\build.bat
```

From Bash (Claude Code), use:

```bash
cmd.exe /c "\"C:\path\to\build.bat\""
```

This uses Nuitka to produce `dist/CounterTranslate/CounterTranslate.exe` (Launcher) and `dist/CounterTranslate/current/CounterTranslate_app.exe` (App). Language files are copied into the `current/lang/` folder. The version string is auto-generated from the current date/time and written to `app/_build_version.py`.

**Build-time dependencies** (not in `requirements.txt`): `nuitka` and `Pillow` (used to convert `app/icon.png` → `app/icon.ico`). Set the `BUILD_VERSION` env var to override the auto-generated version (e.g. from CI: `set BUILD_VERSION=1.2.3`).

## Architecture Overview

The app is a Windows-only overlay that tails the CS2 `console.log`, parses chat messages, translates them via an OpenAI-compatible LLM API, and displays the result in a transparent Tkinter HUD.

**Data flow:**

```
console.log  →  file_follow.py  →  tailer.py  →  llm.py  →  hud.py
(CS2 log)       (robust tail)      (worker thread  (chat         (Tkinter
                                    + hot-reload)   completion)   overlay)
```

**Key modules:**

- `app/main.py` — Entry point. Detects compiled vs. dev mode via `__compiled__` (Nuitka) / `sys.frozen` (PyInstaller): in compiled mode `BASE_DIR` is `current\` (next to the app EXE) and `CONFIG_DIR` is one level up (the install root); in dev mode both equal the project root. Handles config bootstrapping (log path picker if missing/invalid), wires up the `Queue` between `tailer` and `hud`, and launches both. Installs `_HudStream` that tees `sys.stdout` into the HUD queue so `print()` calls appear as overlay lines; lines starting with `[LLM-Error]` or `[Error]` are styled as errors. Also writes every line to the file logger (`log_setup`). No startup API-key prompt — the key is set via the settings dialog. After `TkHud` init, creates `_alpha_var` (shared `tk.IntVar`) and wires `_on_alpha_change` to save alpha and update the var; `save_font` persists font size changes; both are assigned as callbacks on the `hud` object post-construction. `open_settings_dialog` passes `alpha_var=_alpha_var` so the settings slider stays in sync with F2. Starts `status_checker` via `_on_status` callback; maintains `_status` dict with last known `color`/`tooltip`; `_apply_status()` overrides color to `"blue"` when a custom `gpt_api` URL is set, otherwise forwards the checker result. Current status is passed to `open_settings` at dialog open-time so the settings dot reflects live state.
- `app/tailer.py` — Background daemon thread. Reads chunks from `file_follow`, calls `iter_chat_entries`, submits each message to the `ThreadPoolExecutor` (3 workers). Each worker calls `call_chatgpt` (non-streaming) and on success pushes a single `structured` queue message (see HUD Queue Protocol below). Because the pool's submit queue is unbounded, a worker first checks how long its item waited and drops it if that exceeds `_MAX_QUEUE_AGE_S` (20 s) — a stalled API drains the backlog instead of trickling stale translations into the HUD minutes later. The age is checked again after `call_chatgpt` returns, so a slow or retried request can't surface a stale translation either. Parses the `[lang_code]` prefix from the LLM response and enforces `no_translate_langs` client-side — skips the message if the detected language is in the skip set. Also hot-reloads `config.json` every 5 seconds via `load_config(write_back=False)` (read-only: never writes the file, and an unreadable file raises so the current config is kept); only reacts to changes in `_RELOAD_KEYS` (`gpt_api`, `gpt_model`, `no_translate_langs`, `target_lang`, `log_path`, `poll_interval_ms`, `ignore_names`, `open_ai_api_key`) — UI-only keys like `hud_geometry` and `lang` are intentionally ignored to avoid spurious reloads. If `log_path` changes, reopens the file. Logs each detected chat entry, each LLM response, skipped-language messages, and empty responses via `log_setup`. After each chunk, `trim_before_last_ts` (from `parser.py`) discards buffer content before the last timestamp — non-chat console noise that can never match — so the regex never rescans old data; the 2 MB cap (trim to 1 MB) remains as a safety net. `should_ignore(name, targets)` matches by stripping zero-width chars (`normalize()`) then `casefold()`; `targets` is the precomputed `ignore_targets(ignore_names)` set, rebuilt only on config reload (likewise `skip_lang_codes` for `no_translate_langs`); trailing name suffixes — bracketed tokens (`[DEAD]`/`[SPEC]`, any language) and the team-chat location after `﹫` (e.g. `﹫AT-Startzone`) — are additionally stripped for a second comparison so ignored players stay ignored while dead, spectating or in team chat. After the language-skip check, `is_echo(orig, translation)` drops responses that merely repeat the original (ignoring case, spacing and punctuation) — small models echo things like `b`, `eco?` or `GG` instead of returning nothing.
- `app/llm.py` — LLM I/O. `call_chatgpt` performs a non-streaming chat-completions request and returns the response text (empty string on error or empty response). Falls back to `DEFAULT_API_URL` (from `config.py`) when `api_url` is empty. `build_system_prompt` constructs the system prompt from `no_translate_langs` and `target_lang`: an explicit "never return the message unchanged" rule, a CS2 glossary (bombsites A/B incl. Cyrillic а/б, callouts, grenades, tactics, weapons) and format examples. The examples deliberately use English with a note that the output must be in the target language, and the empty case is described in prose — models copied both literal example phrases and a `(nothing)` placeholder into their output. Re-run a fixed set of test messages against the proxy when changing it. No `temperature` is ever sent — GPT-5+ and o-series models reject any non-default value with a 400, so the setting was removed entirely (`config._REMOVED_KEYS` drops it from old config files). The original GPT-5 family (`gpt-5`, `gpt-5-mini`, `gpt-5-nano`, optionally dated; `_MINIMAL_REASONING_RE`) is sent `reasoning_effort: "minimal"`; `gpt-5.x` and `gpt-6+` (`_NO_REASONING_RE`) are sent `reasoning_effort: "none"` — they reject `"minimal"`, and some (e.g. `gpt-6-luna`) reason by default otherwise. Translation should never reason: it only adds latency. Requests to the proxy (`api_url == DEFAULT_API_URL`) also carry `service_tier: "priority"` (OpenAI's Fast tier, ~0.4 s faster at twice the token price); custom URLs never get it, since servers like LM Studio may reject unknown fields. The request body is sent as raw UTF-8-encoded JSON bytes (not `json=` kwarg). Logs each outgoing request via `log_setup`.
- `app/log_setup.py` — File logging singleton. `setup(log_dir)` creates/overwrites `countertranslate.log` in `log_dir` on every startup (mode `'w'`). Records go through a `QueueHandler` to a `QueueListener` thread that does the file I/O, so logging never blocks the Tk thread, tail thread or workers on disk writes; the listener is flushed and stopped at exit. `get()` returns the `logging.Logger` named `"ct"`. Import `log_setup` and call `get()` from any module that needs to log.
- `app/parser.py` — Exports `CHAT_ENTRY_RE` (regex), `iter_chat_entries(buffer)` (generator), and `trim_before_last_ts(buffer)` (drops buffer content before the last timestamp; used by `tailer.py` to keep the scan buffer small). Matches CS2 chat lines for all supported game languages via an explicit scope alternation (`_SCOPE`): covers ALL-chat variants (`ALL`, `ALLE`, `TOUS`, `TODOS`, `ВСЕ`, `WSZYSCY`, `TUTTI`, `ТÜМÜ`, Cyrillic/CJK variants, etc.) and team scopes (`CT`, `T`, `AT`, `КТ`, `Т`). Accepts both ASCII colon `:` and full-width colon `：` as the name/message separator. `[DEAD]`/`[SPEC]` suffixes after the player name are captured as part of the name field. Uses `re.DOTALL`. Yields `(dt, scope, name, msg, endpos)` tuples. A match that ends at the very end of a buffer **not** terminated by a newline is withheld: the regex's `\Z` alternative matches unconditionally there, so a line still being written would otherwise be reported as a finished entry — translating a truncated message and losing the remainder. The partial stays in the caller's buffer and is yielded once the rest arrives.
- `app/file_follow.py` — Tail implementation that handles log rotation and truncation by reopening the file.
- `app/hud.py` — Transparent, always-on-top Tkinter window that reads from a `Queue` at ~30 fps (33 ms poll via `root.after`) and renders chat lines. Two layout modes: **normal** (`_normal_frame`: topbar + text widget + resize handle) and **compact** (`_compact_frame`: scrolling ticker canvas + buttons). The topbar contains a **status dot** (14×14 canvas, top-left), then ⊟ compact-toggle, ⛭ settings, − minimize, and ✕ close buttons (all `Consolas 12 bold`, `padx=4`); compact mode has the same minimize button. `_minimize` uses Win32 `ShowWindow(SW_MINIMIZE)` because Tk's `iconify()` refuses override-redirect windows; the taskbar button (from `_show_in_taskbar`) restores the HUD. The status dot is present in both normal and compact topbars; hovering shows a tooltip (`_tooltip_show`/`_tooltip_hide` via `Toplevel`). `set_status_color(color, tooltip)` is thread-safe: it puts a `status` message on the HUD queue so the update is applied by `_apply_status` on the Tk thread (Tk must never be touched from the status-checker thread). `set_status_visible(enabled)` applies directly and is Tk-thread-only. `set_status_visible` sets the user preference flag; `_update_dot_visibility()` shows the dot when enabled OR when color is `"yellow"`/`"red"` (force-shown regardless of toggle). Status colors: `green=#44dd44`, `yellow=#ffcc00`, `red=#ff4444`, `blue=#4488ff`, gray=`#555555` (initial). Compact mode shows a single scrolling line (delta-time animation at ~60 fps via `_ticker_tick`; the loop only runs while ticker items exist and the HUD is visible — `_ticker_start()` restarts it from `_ticker_add` and F1); speed is configurable via `set_ticker_speed(px)`. Mode switch is purely visual — content is always written to the text widget. `Ctrl+MouseWheel` zooms font size (7–28pt); persisted via `on_font_change`, debounced by 500 ms. Geometry is persisted via `on_geometry_change` only when it actually changed (`_save_geometry`), because `<ButtonRelease-1>` fires for every click on any child widget. Alpha is set from `cfg["hud_alpha"]`; F2 cycles through 5 steps (1.0→0.8→0.6→0.4→0.2) and calls `on_alpha_change`. `_show_in_taskbar` sets `WS_EX_APPWINDOW` + withdraw/deiconify cycle so the window appears in the taskbar, and adds `WS_MINIMIZEBOX | WS_SYSMENU` (refreshed via `SWP_FRAMECHANGED`) so a click on the taskbar button toggles minimize/restore — borderless windows otherwise ignore it. Before creating the Tk root, `SetCurrentProcessExplicitAppUserModelID("Crankerer.CounterTranslate")` gives the window its own taskbar identity (otherwise it is grouped under `python.exe` with that icon). `_apply_icon` sets the Tk icon from `app/icon.ico` (or `icon.png` via PIL) and `_set_native_icons` sends `WM_SETICON` big/small at the system icon sizes (falling back to the EXE's embedded icon when the file is missing); it runs again after the withdraw/deiconify cycle. `app/icon.png` is a square 1024×1024 source; `build.bat` turns it into a 16–256 px `icon.ico` (gitignored) and ships it via `--include-data-files`. Completed translations arrive as `structured` queue messages and are rendered via `_append_struct`. `_poll` handles at most 50 queue items per tick (`_MAX_ITEMS_PER_POLL`), sets the text state and scrolls once per tick, then trims the widget to 1800 lines once it exceeds 2000 (counted from the widget itself, since payloads can contain newlines). `_append_line`/`_append_struct` expect the caller to have set `state=normal`. `_poll` and `_ticker_tick` re-arm their `root.after` timer in a `finally` block and log-and-drop a failing item, so a single rendering error cannot kill the callback chain and silently freeze the HUD.
- `app/settings_ui.py` — `open_settings(parent_root, cfg, config_path, on_save, base_dir, alpha_var, status_color, status_tooltip)` opens a borderless 620×680 Tkinter `Toplevel` settings dialog. `base_dir` is used for live UI language switching. `alpha_var` is a shared `tk.IntVar` (20–100) passed from `main.py` so F2 key presses update the opacity slider live; the trace is removed on window destroy. Interface section includes compact mode checkbox, ticker speed entry, HUD opacity slider (`field_slider`), a **Proxy-Status row** (colored dot + status text, hover tooltip using `status_color`/`status_tooltip` passed at open-time), and a `show_status_dot` checkbox. `target_lang` uses a styled combobox; `lang` (UI language) uses a read-only one showing native names — selecting a language rebuilds the dialog, deferred via `parent_root.after_idle` (not `win`, which the rebuild destroys). `no_translate_langs` uses a checkbox-dropdown popup. The API key field is masked with `•`; an empty key field means "keep the stored key" — the key cannot be cleared via the UI. Widget values are gathered by a single `_collect()` helper shared by Save and the live UI-language switch (which rebuilds the dialog with collected values as the new `cfg`). Saves back via `on_save`; does not write `config.json` itself.
- `app/config.py` — `load_config` / `save_config` around `config.json`. `load_config(path, write_back=True)` writes migrations back; the tailer passes `write_back=False`. Merges `DEFAULTS` for backward compatibility. `save_config` is **atomic**: it writes a `.config-*.tmp` in the same directory, `fsync`s, then `os.replace`s it into place under `_SAVE_LOCK`, so the tailer's 5-second reload can never read a half-written file (on Windows `os.replace` is retried briefly — it fails while a reader holds the destination open). `load_config` retries a parse failure a few times (absorbing any torn read), and a file that stays unreadable is moved to `config.json.bak` and logged as an ERROR rather than silently overwritten with defaults. Keys listed in `_REMOVED_KEYS` (currently `temperature`) are deleted from old files on load. A `gpt_api` pointing at a former proxy host (`_OLD_PROXY_HOSTS`, matched by hostname via `is_old_proxy_url`, so any scheme, case, port or trailing slash) is cleared on load so it counts as the proxy again — otherwise it would be treated as a custom API (blue dot, no Fast tier, no status check). No code ever pre-fills `gpt_api`; such a value can only come from manual entry. Exports `DEFAULT_API_URL` (the built-in proxy endpoint used when `gpt_api` is empty) and `DEFAULT_MODEL` (`gpt-6-luna`, run with `reasoning_effort: "none"` and, via the proxy, on the Fast tier — chosen by measuring quality, latency and price per message against the proxy: ~0.95 s (0.97 s re-measured on the new host on 2026-12-14), 99 %, ~$0.11 per 1000 messages, close to the old `gpt-4.1` speed. `gpt-5.6-terra` matched the quality at 10× the price; `gpt-5-nano` echoed messages untranslated and leaked reasoning; `gpt-4.1-mini`/`gpt-4o-mini` are retired on 2027-01-14. The measurements are in the comment above `DEFAULT_MODEL`). When `gpt_api` is empty (proxy), `load_config` keeps `gpt_model` on `DEFAULT_MODEL`, which is how a default-model change reaches existing installs. `_RETIRED_MODELS` maps model names to OpenAI shutdown dates; `is_retired()` checks the date, so announced shutdowns can be listed ahead of time and migrate automatically once they pass. Supports an `open_ai_api_key_file` pointer as an alternative to embedding the key (config only, not exposed in settings UI). `DEFAULTS` contains legacy keys `llm_api` and `llm_model` (kept for backward compatibility with older config files; not used at runtime).
- `app/status_checker.py` — Polls `GET https://idiotshavefun.de/status` every 5 minutes (3 s initial delay) in a daemon thread. `_check(key)` returns `(color, tooltip_text)`: `"red"` if unreachable, no `ct_key` in response (no key configured), or key is invalid/expired; `"yellow"` if key is valid but `openai.reachable`/`key_set` is false or `status != "ok"`; `"green"` otherwise. If `open_ai_api_key` starts with `ct-` it is sent as `Authorization: Bearer` so the server validates it and returns a `ct_key` block. Tooltip includes status, key validity + days remaining, OpenAI reachability, and formatted uptime. Does **not** use `http_session.SESSION` (no retries — fail fast for a status probe). `start(on_status_change, get_key, initial_delay)` launches the thread; `get_key` is a callable returning the current key string; callback receives `(color, tooltip)`.
- `app/http_session.py` — Module-level `SESSION`: a shared `requests.Session` with retry/backoff (2 retries, `backoff_factor=0.4`, retries on 429/5xx, `respect_retry_after_header=False` — urllib3 would otherwise sleep for an uncapped server-requested `Retry-After`). Deliberately short: this serves live chat translation, where a late answer is useless. Combined with `call_chatgpt`'s 10 s per-attempt timeout the worst case is ~31 s per message. Import and reuse this instead of creating new sessions.
- `app/util.py` — Small helpers: `ts()` (HH:MM:SS timestamp string), `normalize(s)` (strips zero-width Unicode characters from chat text), `primary_lang_tag(code)` (extracts the primary subtag from a BCP 47 code).
- `app/i18n.py` — Loads `app/lang/lang_<code>.json`; `t("key", **kwargs)` does string substitution. Call `configure(base_dir, lang_code)` once at startup before any module uses `t()`. Module-level singleton; falls back to `lang_en.json` then `_DEFAULTS` if the JSON is missing. Supported UI language codes: `en`, `de`, `fr`, `pl`, `ru`.
- `app/updater.py` — Checks GitHub releases (repo `Crankerer/CounterTranslate`) on startup when running as frozen EXE (`maybe_update(prereleases=False)`). Only stable (non-draft, non-prerelease) releases are considered. If the first page of the release listing has none, `/releases/latest` is consulted (pagination-proof); only when the repo has no stable release at all does the updater fall back to the newest prerelease (bootstrap phase before the first promoted release). If a newer version is found, shows a yes/no dialog asking the user to confirm before downloading. On confirmation, shows a `_UpdateUI` progress window while downloading. Stages the update in `update_pending/`, then restarts via the launcher which applies it.
- `launcher.py` — Thin starter EXE: applies any pending update (`update_pending/` → `current/`), then launches `CounterTranslate_app.exe` with `cwd=current` so DLL resolution works on fresh installs.
- `app/_build_version.py` — Auto-generated by `build.bat`; contains `CURRENT_VERSION`. Never edit manually.

## Manual Testing Helper

`test/replay.py` replays a recorded `test/console.log` line by line into `test/live.log` with configurable delays so the running app can follow it live. Apart from `test/test_config_migration.py` (config migrations; run `python test/test_config_migration.py` from the project root — `python -m unittest test....` fails because `test` is a stdlib package) there are no automated tests — verify behavior by running the app against a real or simulated `console.log`.

Usage:
1. Set `log_path` in `config.json` to the absolute path of `test/live.log`
2. Start CounterTranslate
3. In a second terminal: `python test/replay.py`

**Note:** `replay.py`'s internal scope regex only recognises `ALLE|ALL|CT|AT|T`. Lines with other game-language scopes (Russian, CJK, etc.) still replay correctly — the full parser handles them — but they won't increment `replay.py`'s `chat_count` console output.

For testing against a live CS2 installation, CS2 must be launched with the `-condebug` Steam launch option. The log is then written to:
```
C:\Program Files (x86)\Steam\steamapps\common\Counter-Strike Global Offensive\game\csgo\console.log
```

## HUD Keyboard Shortcuts

| Key | Action |
|-----|--------|
| `Escape` | Close the HUD |
| `F1` | Toggle HUD visibility |
| `F2` | Cycle opacity: five steps — 1.0 → 0.8 → 0.6 → 0.4 → 0.2 → 1.0 (0 % to 80 % transparent). Finds nearest step and advances to next. Saved to config and synced to Settings slider. |
| `Ctrl+MouseWheel` | Zoom font size (7–28 pt, normal mode only). Saved to config immediately. |

## HUD Queue Protocol

`tailer.py` and `main.py` communicate with `hud.py` via a `queue.Queue`. Each item is a `(type, payload)` tuple:

| Type | Payload keys | Description |
|------|-------------|-------------|
| `"line"` | `str` | Plain info/status line |
| `"error"` | `str` | Error line (rendered red) |
| `"structured"` | `dt, scope, name, msg, orig, lang` | Completed translation, rendered via `_append_struct` |
| `"status"` | `color, tooltip` | Proxy status change, applied via `_apply_status`; how `set_status_color` reaches the Tk thread |

## config.json Keys

| Key | Default | Description |
|-----|---------|-------------|
| `log_path` | `""` | Absolute path to `console.log` |
| `gpt_api` | `""` | OpenAI-compatible chat completions URL; empty = use `DEFAULT_API_URL` |
| `gpt_model` | `gpt-6-luna` | Model name (`DEFAULT_MODEL`; forced to it on load and on settings save when `gpt_api` is empty). Models in `config._RETIRED_MODELS` are migrated to `DEFAULT_MODEL` on load once their OpenAI shutdown date has passed (e.g. `gpt-4.1-nano` 2026-10-23, `gpt-5-nano` 2026-12-11, `gpt-4.1-mini` 2027-01-14) |
| `open_ai_api_key` | `""` | API key (or set via `OPENAI_API_KEY` env var) |
| `open_ai_api_key_file` | _(optional)_ | Path to a file containing the API key |
| `no_translate_langs` | `["de"]` | ISO 639-1 codes — messages in these languages are skipped |
| `target_lang` | `"German"` | Natural-language name of the target translation language |
| `ignore_names` | `[]` | Player names to ignore |
| `poll_interval_ms` | `100` | Log polling interval |
| `lang` | `"en"` | UI language (`en`, `de`, `fr`, `pl`, or `ru`) |
| `hud_geometry` | _(absent = `800x320+40+720`)_ | Saved HUD window position/size (written automatically on move/resize) |
| `hud_font` | `"Consolas 11"` | Saved HUD font string (written on Ctrl+MouseWheel zoom — debounced 500 ms — or settings save) |
| `hud_alpha` | `0.72` | HUD opacity 0.2–1.0 (written on F2 or settings save) |
| `compact_mode` | `false` | Start in compact/ticker mode |
| `ticker_speed` | `2` | Ticker scroll speed in px/frame at 60 fps |
| `show_status_dot` | `true` | Show proxy status dot in HUD topbar; yellow/red always override this and force the dot visible |
| `always_on_top` | `true` | Keep the HUD window above all other windows (`-topmost`); can be toggled in settings |
| `llm_api` | local endpoint | Legacy key kept in `DEFAULTS` for backward compatibility; not used at runtime |
| `llm_model` | `"local-model"` | Legacy key kept in `DEFAULTS` for backward compatibility; not used at runtime |

Config is hot-reloaded by `tailer.py` every 5 seconds while running; changes to most fields take effect immediately without restart.

`open_ai_api_key_file` is used as a fallback only when `open_ai_api_key` is empty (key is read from the file at load time).

## Thread Safety

`tailer.py` snapshots `cfg` and `system_prompt` into local variables before submitting a `_translate_worker` to the pool. When adding new pool-submitted workers, always capture the config you need in default-argument closures (`snap=dict(current_cfg)`) so hot-reloads don't race with in-flight requests.

Three more rules, each of which had a bug behind it:

- **Never call Tkinter from a non-Tk thread** — not even `root.after`. Push a message onto the HUD queue and handle it in `_poll` (see `set_status_color`). Methods that are Tk-thread-only say so in their docstring.
- **`_HudStream.write` holds a lock.** `print()` emits several `write()` calls per line and is called from the tail thread, all pool workers and the Tk thread; without the lock, lines from different threads splice together in both the HUD and the log file.
- **`config.json` has one writer thread (Tk) and one reader thread (tailer).** Writes must stay atomic — use `save_config`, never `open(path, "w")` directly. The tailer's reload uses `load_config(..., write_back=False)` so it never becomes a second writer.

## Logging

`countertranslate.log` is written to `CONFIG_DIR`. In dev mode `CONFIG_DIR` equals the project root. In compiled builds `CONFIG_DIR` is the install root (one level above `current/` where the EXE lives), so `config.json` and the log survive updates. The log is overwritten on every startup. Use `log_setup.get()` to obtain the logger from any module — do not create new loggers.

| Level | What is logged |
|-------|---------------|
| `INFO` | Startup config summary, all `print()` output (via `_HudStream`) |
| `DEBUG` | `[chat]` every detected CS2 message, `[ignored]` messages from ignored players, `[llm_request]` outgoing API call, `[llm_response]` translated result, `[skipped_lang]` messages suppressed after LLM detected a skip language, `[skipped_echo]` response only repeated the original, `[skipped_empty]` LLM returned empty, `[skipped_stale]` message waited longer than `_MAX_QUEUE_AGE_S` in the pool queue |
| `ERROR` | Lines starting with `[LLM-Error]` or `[Error]` |

The log file is excluded from git via the existing `*.log` rule in `.gitignore`.

## Versioning and Releases

Version format: `0.<major>.<yyMMddHHmm>`. Releases are built and published by CI (`.github/workflows/release.yml`): pushing any `v*` tag triggers a Windows build with `BUILD_VERSION` set to the tag name (`build.bat` strips the leading `v`), zips `dist\CounterTranslate` into `CounterTranslate-windows-x64.zip`, and creates a prerelease whose notes are built from the conventional-commit subjects since the previous `v*` tag (`feat` → Features, `fix` → Fixes, `perf` → Performance; `chore`/`docs`/`refactor` are omitted — GitHub's `--generate-notes` only lists merged PRs, and this repo commits straight to `main`). Commit messages therefore double as release notes.

To release a new major version (e.g. `0.16` → `0.17`):

1. Update the two occurrences of the old version in `build.bat` (lines with `CURRENT_VERSION` and `WIN_VERSION`)
2. Commit: `chore: bump version to 0.17`
3. Tag with the full version: `git tag v0.17.<yyMMddHHmm>` (use the current date/time for the suffix — the tag itself defines the built version)
4. Push the tag: `git push origin v0.17.<yyMMddHHmm>` — CI does the rest

**Important:** the auto-updater (`maybe_update(prereleases=False)`) ignores prereleases, so a CI-created release is invisible to existing installs until you manually edit it on GitHub and uncheck "pre-release". This is the intended promotion step after verifying the build. Exception: as long as the repo has no stable release at all, the updater falls back to the newest prerelease (bootstrap phase).

`build.bat` without `BUILD_VERSION` set (local dev builds) auto-generates the datetime suffix from the current time.

The `ct-` prefix on `open_ai_api_key` identifies a proxy key (issued by the CounterTranslate proxy). Plain OpenAI keys (`sk-...`) work for direct API access but are not sent to the proxy status endpoint.

## Internationalization

UI strings live in `app/lang/lang_en.json`, `lang_de.json`, `lang_fr.json`, `lang_pl.json`, and `lang_ru.json`. The `t` function is threaded through every module that needs it; add new keys to all language files when adding user-visible strings. The `_DEFAULTS` dict in `i18n.py` acts as a last-resort fallback for any missing key.
