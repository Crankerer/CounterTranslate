import os, json, tempfile, threading, time
from datetime import date
from urllib.parse import urlsplit

from . import log_setup as _log_setup

DEFAULT_API_URL = "https://idiotshavefun.de/v1/chat/completions"

# Former homes of the proxy. A gpt_api naming one of them is the proxy, not a
# custom API: load_config clears it so DEFAULT_API_URL applies (green status
# dot, Fast tier, status checks) before the old host's redirect is shut down.
_OLD_PROXY_HOSTS = ("crimson-dog-44043.zap.cloud",)

# Run without reasoning (llm.py sends reasoning_effort "none") and, via the
# proxy, on the Fast tier. Measured on 2026-10-25 against the proxy
# (old host):
#   gpt-6-luna + Fast  0.95 s  99 %  $0.11 per 1000 messages  <- default
#   gpt-4.1-mini       0.87 s  97 %  $0.21  (shut down 2027-01-14)
#   gpt-5.6-terra      1.10 s 100 %  $1.09  (same quality, 10x the price)
#   gpt-5-nano         1.14 s  87 %  $0.03  (echoed/mistranslated; 2026-12-11)
# Re-measured on 2026-12-14 after the proxy moved to idiotshavefun.de
# (HTTP/1.1 keep-alive, 60 s idle timeout): gpt-6-luna + Fast 0.97 s median
# on a reused connection, 1.39 s on a new one; same quality.
# Check _RETIRED_MODELS and the price per message before picking a new one.
DEFAULT_MODEL = "gpt-6-luna"

# OpenAI shutdown dates (developers.openai.com/api/docs/deprecations). From
# its date on, a config still naming one of these is moved to DEFAULT_MODEL
# on load — otherwise every request would fail. Announced shutdowns can be
# listed ahead of time; they only take effect once the date has passed.
_RETIRED_MODELS = {
    "chatgpt-4o-latest": date(2026, 2, 17),
    "gpt-5-chat-latest": date(2026, 7, 23),
    "gpt-5.1-chat-latest": date(2026, 7, 23),
    "gpt-5.1-codex-mini": date(2026, 7, 23),
    "gpt-5.2-chat-latest": date(2026, 8, 10),
    "gpt-5.3-chat-latest": date(2026, 8, 10),
    "gpt-4o-2024-05-13": date(2026, 10, 23),
    "gpt-4.1-nano": date(2026, 10, 23),
    "gpt-4.1-nano-2025-04-14": date(2026, 10, 23),
    "gpt-5": date(2026, 12, 11),
    "gpt-5-2025-08-07": date(2026, 12, 11),
    "gpt-5-mini": date(2026, 12, 11),
    "gpt-5-mini-2025-08-07": date(2026, 12, 11),
    "gpt-5-nano": date(2026, 12, 11),
    "gpt-5-nano-2025-08-07": date(2026, 12, 11),
    "gpt-4o": date(2027, 1, 14),
    "gpt-4o-2024-08-06": date(2027, 1, 14),
    "gpt-4o-2024-11-20": date(2027, 1, 14),
    "gpt-4o-mini": date(2027, 1, 14),
    "gpt-4o-mini-2024-07-18": date(2027, 1, 14),
    "gpt-4.1": date(2027, 1, 14),
    "gpt-4.1-2025-04-14": date(2027, 1, 14),
    "gpt-4.1-mini": date(2027, 1, 14),
    "gpt-4.1-mini-2025-04-14": date(2027, 1, 14),
    "gpt-5.1": date(2027, 4, 1),
    "gpt-5.1-2025-11-13": date(2027, 4, 1),
    "gpt-5.4-nano": date(2027, 4, 1),
    "gpt-5.4-nano-2026-03-17": date(2027, 4, 1),
}


def is_retired(model: str, today: date | None = None) -> bool:
    shutdown = _RETIRED_MODELS.get((model or "").strip().lower())
    return shutdown is not None and (today or date.today()) >= shutdown


def is_old_proxy_url(url: str) -> bool:
    """True if url points at a former proxy host (any scheme, case or path)."""
    try:
        host = (urlsplit((url or "").strip()).hostname or "").rstrip(".")
    except ValueError:
        return False
    return host in _OLD_PROXY_HOSTS

# Guards save_config so two writers can never interleave.
_SAVE_LOCK = threading.Lock()

# A parse failure is almost always a torn read (the file was being replaced
# while we read it), which resolves within milliseconds — retry before
# declaring the file corrupt.
_READ_RETRIES = 3
_READ_RETRY_DELAY = 0.05

# On Windows os.replace fails with PermissionError while any reader still has
# the destination file open. Readers hold it for a moment only, so retry rather
# than let the save fail (callers deliberately swallow save errors).
_REPLACE_RETRIES = 6
_REPLACE_RETRY_DELAY = 0.05

# Keys that no longer mean anything; load_config drops them from old files.
# temperature: GPT-5+ models only accept the default, so it was never sent.
_REMOVED_KEYS = ("temperature",)

DEFAULTS = {
    "log_path": "",
    "ignore_names": [],
    "poll_interval_ms": 100,
    "llm_api": "http://localhost:1234/v1/chat/completions",
    "llm_model": "local-model",
    "gpt_api": "",
    "gpt_model": DEFAULT_MODEL,
    "no_translate_langs": ["de"],
    "target_lang": "German",
    "open_ai_api_key": os.environ.get("OPENAI_API_KEY", ""),
    "lang": "en",
    "compact_mode": False,
    "ticker_speed": 2,
    "hud_alpha": 0.72,
    "show_status_dot": True,
    "always_on_top": True,
    "hud_font": "Consolas 11",
}


def _merge_defaults(cfg: dict) -> tuple[dict, bool]:
    """Merge DEFAULTS into the existing config (used for backward compatibility)."""
    changed = False
    for k, v in DEFAULTS.items():
        if k not in cfg:
            cfg[k] = v
            changed = True
    return cfg, changed


def _read_config_file(path: str) -> dict:
    """Read and parse the config file. Raises if it exists but is unusable."""
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("config root is not a JSON object")
    return data


def _backup_unreadable(path: str, err: Exception | None) -> None:
    """Move an unparseable config aside so it is never silently overwritten."""
    bak = path + ".bak"
    try:
        os.replace(path, bak)
        _log_setup.get().error(
            "[config] %s is unreadable (%s) — moved to %s, continuing with defaults",
            path, err, bak,
        )
    except Exception as e:
        _log_setup.get().error(
            "[config] %s is unreadable (%s) and could not be preserved (%s) — "
            "continuing with defaults", path, err, e,
        )


def load_config(path: str, write_back: bool = True) -> dict:
    """Load config.json, merging defaults and applying migrations.

    write_back=False is for the tailer's hot-reload: it never touches the file
    (config.json has a single writer, the Tk thread) and raises on an
    unreadable file so the caller keeps its current config.
    """
    # 1) Read the file. Retry a parse failure briefly: a truncated read means
    #    another thread was mid-save, not that the config is broken. Only a
    #    file that stays unreadable is treated as corrupt — and then it is
    #    moved aside rather than overwritten by the defaults below.
    cfg = None
    last_err: Exception | None = None
    for attempt in range(_READ_RETRIES):
        try:
            cfg = _read_config_file(path)
            break
        except FileNotFoundError:
            cfg = {}
            break
        except Exception as e:
            last_err = e
            if attempt + 1 < _READ_RETRIES:
                time.sleep(_READ_RETRY_DELAY)

    if cfg is None:
        if not write_back:
            raise ValueError(f"config unreadable: {last_err}")
        _backup_unreadable(path, last_err)
        cfg = {}

    # 2) Merge in defaults (for migrating older files)
    cfg, changed = _merge_defaults(cfg)

    # 3) Load API key from an external file if defined
    key_file = (cfg.get("open_ai_api_key_file") or "").strip()
    if not (cfg.get("open_ai_api_key") or "").strip() and key_file:
        try:
            with open(key_file, "r", encoding="utf-8") as fh:
                cfg["open_ai_api_key"] = fh.read().strip()
                changed = True
        except Exception:
            pass

    # 4) Normalize the log_path (prevents mixed slash formats)
    lp = cfg.get("log_path", "")
    if isinstance(lp, str) and lp:
        norm_lp = os.path.normpath(lp)
        if norm_lp != lp:
            cfg["log_path"] = norm_lp
            changed = True

    # 5) Clear a former proxy URL, so it counts as the proxy again. Must run
    #    before step 6, which treats an empty gpt_api as the proxy.
    if is_old_proxy_url(cfg.get("gpt_api") or ""):
        cfg["gpt_api"] = ""
        changed = True

    # 6) Replace a retired model
    #    The proxy's model isn't user-selectable (the settings hide the field
    #    when no custom URL is set), so keep proxy configs on DEFAULT_MODEL —
    #    this is also how a default-model change reaches existing installs.
    model = (cfg.get("gpt_model") or "").strip()
    proxy = not (cfg.get("gpt_api") or "").strip()
    if is_retired(model) or (proxy and model != DEFAULT_MODEL):
        cfg["gpt_model"] = DEFAULT_MODEL
        changed = True

    # 7) Drop keys that are no longer used
    for key in _REMOVED_KEYS:
        if key in cfg:
            del cfg[key]
            changed = True

    # 8) Write back the migrated config if anything changed
    if changed and write_back:
        try:
            save_config(path, cfg)
        except Exception:
            pass

    return cfg


def save_config(path: str, cfg: dict) -> None:
    """Save configuration as a formatted JSON file.

    Writes a temp file in the same directory and swaps it in via os.replace
    (atomic on Windows and POSIX), so a concurrent reader — e.g. the tailer's
    5-second config reload — can never observe a truncated file.
    """
    directory = os.path.dirname(os.path.abspath(path))
    with _SAVE_LOCK:
        fd, tmp = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(cfg, f, indent=2, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            for attempt in range(_REPLACE_RETRIES):
                try:
                    os.replace(tmp, path)
                    break
                except PermissionError:
                    if attempt + 1 >= _REPLACE_RETRIES:
                        raise
                    time.sleep(_REPLACE_RETRY_DELAY)
        except Exception:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
