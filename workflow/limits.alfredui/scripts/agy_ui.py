#!/usr/bin/env python3
"""Collect Antigravity (`agy`) usage limits & credits and emit Alfred UI JSON actions."""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

BUNDLE_ID = "local.igor.antigravity-limits"
DEFAULT_AGY_BIN = os.path.expanduser("~/.local/bin/agy")
DEFAULT_CACHE_TTL = 180
LOCK_REUSE_WINDOW_SECS = 5.0


def get_cache_dir() -> Path:
    """Return the workflow cache directory, creating it if needed."""
    env_dir = os.environ.get("alfred_workflow_cache", "").strip()
    if env_dir:
        path = Path(os.path.expanduser(env_dir))
    else:
        path = (
            Path.home()
            / "Library"
            / "Caches"
            / "com.runningwithcrayons.Alfred"
            / "Workflow Data"
            / BUNDLE_ID
        )
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_cache_ttl() -> int:
    """Parse cache_ttl from environment with a safe non-negative fallback."""
    raw = os.environ.get("cache_ttl", "").strip()
    if not raw:
        return DEFAULT_CACHE_TTL
    try:
        return max(0, int(float(raw)))
    except ValueError:
        return DEFAULT_CACHE_TTL


def resolve_agy_binary() -> str:
    """Locate an executable `agy` binary without relying on interactive shell PATH."""
    candidates: list[str] = []
    configured = os.environ.get("agy_bin", "").strip()
    if configured:
        candidates.append(os.path.expanduser(configured))

    which_path = shutil.which("agy")
    if which_path:
        candidates.append(which_path)

    candidates.extend([
        DEFAULT_AGY_BIN,
        os.path.expanduser("~/.local/bin/agy"),
        "/opt/homebrew/bin/agy",
        "/usr/local/bin/agy",
    ])

    seen: set[str] = set()
    for candidate in candidates:
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate

    raise FileNotFoundError(
        f"agy binary not found (checked {configured or DEFAULT_AGY_BIN} and standard paths)"
    )


def parse_json_output(stdout: str, label: str) -> dict[str, Any]:
    """Parse JSON from `agy --output-format json`, stripping any leading spinner/text."""
    text = stdout.strip()
    if not text:
        raise ValueError(f"agy {label} returned empty output")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        idx = text.find("{")
        if idx == -1:
            raise ValueError(f"agy {label} returned non-JSON output")
        data = json.loads(text[idx:])

    if not isinstance(data, dict):
        raise ValueError(f"agy {label} returned unexpected JSON type")
    if data.get("status") != "SUCCESS":
        msg = data.get("error") or data.get("response") or data.get("status") or "unknown error"
        raise RuntimeError(f"agy {label} failed: {msg}")
    return data


def _exec_agy_json(cmd: list[str], label: str, proc_timeout: int) -> dict[str, Any]:
    res = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=proc_timeout,
        check=False,
    )
    if res.returncode != 0 and not res.stdout.strip():
        err = res.stderr.strip() or f"exit code {res.returncode}"
        raise RuntimeError(f"agy {label} failed: {err}")
    return parse_json_output(res.stdout, label)


def run_agy_usage(agy_bin: str, proc_timeout: int) -> dict[str, Any]:
    cmd = [
        agy_bin,
        "--log-file",
        "/dev/null",
        "usage",
        "--json",
    ]
    return _exec_agy_json(cmd, "usage", proc_timeout)


def run_agy_command(agy_bin: str, slash_cmd: str, print_timeout: str, proc_timeout: int) -> dict[str, Any]:
    cmd = [
        agy_bin,
        "--log-file",
        "/dev/null",
        "--print",
        slash_cmd,
        "--output-format",
        "json",
        "--print-timeout",
        print_timeout,
    ]
    return _exec_agy_json(cmd, slash_cmd, proc_timeout)


def fetch_live_snapshot(agy_bin: str) -> dict[str, Any]:
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        usage_future = pool.submit(run_agy_usage, agy_bin, 25)
        credits_future = pool.submit(run_agy_command, agy_bin, "/credits", "15s", 20)

        usage_payload = usage_future.result()
        remaining_credits: float | int | None = None
        upgrade_uri: str | None = None
        try:
            credits_payload = credits_future.result()
            cdata = credits_payload.get("command", {}).get("data", {})
            if isinstance(cdata, dict) and "remaining_credits" in cdata:
                remaining_credits = cdata["remaining_credits"]
                upgrade_uri = cdata.get("upgrade_uri")
        except Exception:
            remaining_credits = None

    udata = usage_payload.get("command", {}).get("data", {})
    groups = udata.get("groups")
    if not isinstance(groups, list):
        raise ValueError("agy usage payload missing command.data.groups")

    return {
        "fetched_at": time.time(),
        "groups": groups,
        "remaining_credits": remaining_credits,
        "upgrade_uri": upgrade_uri,
    }


def read_cache(cache_file: Path) -> dict[str, Any] | None:
    """Load cached snapshot if valid."""
    if not cache_file.is_file():
        return None
    try:
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("groups"), list):
            return data
    except Exception:
        return None
    return None


def write_cache(cache_file: Path, snapshot: dict[str, Any]) -> None:
    """Atomically write snapshot to disk."""
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".agy_limits_", suffix=".tmp", dir=str(cache_file.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(snapshot, fh, indent=2)
        os.replace(tmp_path, cache_file)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def clamp_fraction(value: Any) -> float:
    """Clamp numeric fraction to [0.0, 1.0]."""
    try:
        num = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, num))


def progress_colour(used_fraction: float) -> str:
    """Map used fraction to semantic macOS colour constant."""
    if used_fraction >= 0.80:
        return "systemRedColor"
    if used_fraction >= 0.50:
        return "systemOrangeColor"
    return "systemGreenColor"


def parse_iso_utc(value: str) -> dt.datetime | None:
    """Parse ISO-8601 timestamp string into timezone-aware datetime."""
    if not value or not isinstance(value, str):
        return None
    try:
        normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
        parsed = dt.datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed
    except ValueError:
        return None


def format_relative_duration(seconds: float) -> str:
    """Format positive duration in seconds concisely (e.g. '2h 37m' or '6d 11h')."""
    total_mins = max(0, int(seconds // 60))
    days, rem_mins = divmod(total_mins, 24 * 60)
    hours, mins = divmod(rem_mins, 60)
    if days > 0:
        return f"{days}d {hours}h" if hours > 0 else f"{days}d"
    if hours > 0:
        return f"{hours}h {mins}m" if mins > 0 else f"{hours}h"
    if mins > 0:
        return f"{mins}m"
    return "<1m"


def format_bucket_label(bucket: dict[str, Any], default_label: str = "Limit") -> str:
    """Return a clean bucket display label independent of remaining/used phrasing."""
    window = str(bucket.get("window", "")).lower()
    if window == "5h":
        return "5-Hour Limit"
    if window == "weekly":
        return "Weekly Limit"
    raw = str(bucket.get("name") or "").strip()
    if raw.lower().endswith(" remaining"):
        raw = raw[: -len(" remaining")].strip()
    return raw or str(bucket.get("window") or bucket.get("id") or default_label)


def format_bucket_meta(bucket: dict[str, Any], now_utc: dt.datetime) -> tuple[float, int, str]:
    """Return (used_fraction, rounded_used_pct, formatted_meta_text) for a quota bucket."""
    remaining_frac = clamp_fraction(bucket.get("remaining_fraction"))
    used_frac = clamp_fraction(1.0 - remaining_frac)
    pct = round(used_frac * 100)
    if used_frac <= 0.0001:
        return used_frac, pct, f"{pct}% used"

    reset_dt = parse_iso_utc(bucket.get("reset_time", ""))
    if reset_dt is None:
        return used_frac, pct, f"{pct}% used"

    delta_secs = (reset_dt - now_utc).total_seconds()
    if delta_secs <= 0:
        return used_frac, pct, f"{pct}% used · resetting soon"

    rel = format_relative_duration(delta_secs)
    local_dt = reset_dt.astimezone()
    window = str(bucket.get("window", "")).lower()
    if window == "weekly":
        when_str = local_dt.strftime("%b %-d, %H:%M")
    else:
        when_str = local_dt.strftime("%H:%M")
    return used_frac, pct, f"{pct}% used · resets in {rel} ({when_str})"


def format_hint(description: str, fallback: str) -> str:
    """Shorten group model descriptions so they fit cleanly inside card headers."""
    text = (description or "").strip()
    prefix = "Models within this group:"
    if text.startswith(prefix):
        text = text[len(prefix) :].strip()
    if not text:
        return fallback
    max_len = 52
    if len(text) <= max_len:
        return text
    parts = [p.strip() for p in text.split(",") if p.strip()]
    kept: list[str] = []
    for idx, part in enumerate(parts):
        candidate = ", ".join(kept + [part])
        remaining = len(parts) - (idx + 1)
        suffix = f" +{remaining} more" if remaining > 0 else ""
        if kept and len(candidate + suffix) > max_len:
            return ", ".join(kept) + f" +{len(parts) - len(kept)} more"
        kept.append(part)
    return text[: max_len - 1].rstrip() + "…"


def format_credits(value: float | int | None) -> str:
    """Format credits cleanly without trailing '.0' on whole numbers."""
    if value is None:
        return "—"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return str(value)
    if num.is_integer():
        return str(int(num))
    return f"{num:.2f}".rstrip("0").rstrip(".")


def format_age(seconds: float) -> str:
    """Format cache age cleanly for footer status text."""
    secs = max(0, int(seconds))
    if secs < 45:
        return "just now"
    mins = secs // 60
    if mins < 60:
        return f"{mins}m ago"
    hours = mins // 60
    if hours < 24:
        return f"{hours}h ago"
    days = hours // 24
    return f"{days}d ago"


def match_slots(groups: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Map `agy` groups/buckets onto the fixed UI card slots plus any extra groups."""
    slot_map: dict[str, dict[str, Any]] = {}
    group_slots: dict[str, dict[str, Any]] = {}
    extra_groups: list[dict[str, Any]] = []

    known_bucket_ids = {
        "gemini-5h": "gemini5h",
        "gemini-weekly": "geminiWeekly",
        "3p-5h": "tp5h",
        "3p-weekly": "tpWeekly",
    }

    for group in groups:
        if not isinstance(group, dict):
            continue
        g_name = str(group.get("name", ""))
        is_gemini = "gemini" in g_name.lower()
        buckets = group.get("buckets") or []
        group_matched = False
        unmatched_buckets: list[dict[str, Any]] = []

        for bucket in buckets:
            if not isinstance(bucket, dict):
                continue
            bid = str(bucket.get("id", ""))
            window = str(bucket.get("window", "")).lower()
            slot = known_bucket_ids.get(bid)
            if slot is None:
                if is_gemini and window == "5h" and "gemini5h" not in slot_map:
                    slot = "gemini5h"
                elif is_gemini and window == "weekly" and "geminiWeekly" not in slot_map:
                    slot = "geminiWeekly"
                elif not is_gemini and window == "5h" and "tp5h" not in slot_map:
                    slot = "tp5h"
                elif not is_gemini and window == "weekly" and "tpWeekly" not in slot_map:
                    slot = "tpWeekly"

            if slot is not None and slot not in slot_map:
                slot_map[slot] = bucket
                group_matched = True
            else:
                unmatched_buckets.append(bucket)

        if group_matched:
            target_key = "gemini" if is_gemini else "tp"
            if target_key not in group_slots:
                group_slots[target_key] = group
            if unmatched_buckets:
                extra_groups.append({**group, "buckets": unmatched_buckets})
        else:
            extra_groups.append(group)

    return slot_map, group_slots, extra_groups


def build_copy_summary(snapshot: dict[str, Any], now_utc: dt.datetime) -> str:
    """Render a clean plain-text summary for ⌘C clipboard copying."""
    lines = ["Antigravity Limits"]
    credits_str = format_credits(snapshot.get("remaining_credits"))
    lines.append(f"AI Credits: {credits_str}")

    for group in snapshot.get("groups", []):
        if not isinstance(group, dict):
            continue
        lines.append("")
        lines.append(str(group.get("name", "Models")))
        for bucket in group.get("buckets", []):
            if not isinstance(bucket, dict):
                continue
            _, _, meta = format_bucket_meta(bucket, now_utc)
            bname = format_bucket_label(bucket)
            lines.append(f"  {bname}: {meta}")

    fetched_at = snapshot.get("fetched_at")
    if isinstance(fetched_at, (int, float)):
        local_ts = dt.datetime.fromtimestamp(fetched_at).astimezone().strftime("%Y-%m-%d %H:%M:%S")
        lines.append("")
        lines.append(f"Updated: {local_ts}")
    return "\n".join(lines)


def build_ui_action(
    snapshot: dict[str, Any] | None,
    status_text: str,
    status_colour: str = "secondaryLabelColor",
) -> dict[str, Any]:
    """Build an Alfred UI JSON Action updating all components and variables."""
    now_utc = dt.datetime.now(dt.timezone.utc)
    ids: dict[str, dict[str, Any]] = {
        "refreshBtn": {"enabled": True},
        "statusLabel": {"text": status_text, "colour": status_colour},
    }
    copy_summary = "Antigravity Limits: no data loaded yet."

    if snapshot is not None:
        ids["creditsLabel"] = {
            "text": f"Credits: {format_credits(snapshot.get('remaining_credits'))}"
        }
        slot_map, group_slots, extra_groups = match_slots(snapshot.get("groups", []))

        if "gemini" in group_slots:
            g = group_slots["gemini"]
            ids["geminiTitle"] = {"text": str(g.get("name") or "Gemini Models")}
            ids["geminiHint"] = {
                "text": format_hint(str(g.get("description", "")), "Gemini 4 · Orchestrator · Flash")
            }
        if "tp" in group_slots:
            g = group_slots["tp"]
            ids["tpTitle"] = {"text": str(g.get("name") or "Claude & GPT Models")}
            ids["tpHint"] = {
                "text": format_hint(str(g.get("description", "")), "Claude Opus / Sonnet · GPT-OSS")
            }

        slot_ui_ids = {
            "gemini5h": ("gemini5hName", "gemini5hMeta", "gemini5hBar", "5-Hour Limit"),
            "geminiWeekly": ("geminiWeeklyName", "geminiWeeklyMeta", "geminiWeeklyBar", "Weekly Limit"),
            "tp5h": ("tp5hName", "tp5hMeta", "tp5hBar", "5-Hour Limit"),
            "tpWeekly": ("tpWeeklyName", "tpWeeklyMeta", "tpWeeklyBar", "Weekly Limit"),
        }
        for slot_key, (name_id, meta_id, bar_id, default_label) in slot_ui_ids.items():
            bucket = slot_map.get(slot_key)
            if bucket is None:
                ids[meta_id] = {"text": "—"}
                ids[bar_id] = {"progress": 0.0, "colour": "systemGreenColor"}
                continue
            used_frac, _, meta = format_bucket_meta(bucket, now_utc)
            label = format_bucket_label(bucket, default_label)
            ids[name_id] = {"text": label}
            ids[meta_id] = {"text": meta}
            ids[bar_id] = {"progress": used_frac, "colour": progress_colour(used_frac)}

        if extra_groups:
            extra_lines: list[str] = []
            for eg in extra_groups:
                gname = eg.get("name") or "Other Models"
                for b in eg.get("buckets") or []:
                    _, _, meta = format_bucket_meta(b, now_utc)
                    bname = format_bucket_label(b)
                    extra_lines.append(f"{gname} · {bname}: {meta}")
            if extra_lines:
                ids["extraLabel"] = {"text": "\n".join(extra_lines), "hidden": False}
            else:
                ids["extraLabel"] = {"text": "", "hidden": True}
        else:
            ids["extraLabel"] = {"text": "", "hidden": True}

        copy_summary = build_copy_summary(snapshot, now_utc)

    return {
        "variables": {"copy_summary": copy_summary},
        "update": {
            "relayout": True,
            "ids": ids,
        },
    }


def refresh_with_lock(cache_file: Path, lock_file: Path, force: bool) -> dict[str, Any]:
    """Fetch live data under a single-flight file lock, reusing very recent updates."""
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    with lock_file.open("w", encoding="utf-8") as lfh:
        fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
        try:
            existing = read_cache(cache_file)
            if existing is not None:
                age = time.time() - float(existing.get("fetched_at", 0))
                if age < LOCK_REUSE_WINDOW_SECS:
                    return existing
                if not force and age < get_cache_ttl():
                    return existing

            agy_bin = resolve_agy_binary()
            snapshot = fetch_live_snapshot(agy_bin)
            write_cache(cache_file, snapshot)
            return snapshot
        finally:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)


def main() -> int:
    args = sys.argv[1:]
    raw_mode = "--raw" in args
    pos_args = [a for a in args if a != "--raw"]
    mode = pos_args[0] if pos_args else "auto"

    cache_dir = get_cache_dir()
    cache_file = cache_dir / "agy_limits.json"
    lock_file = cache_dir / "refresh.lock"
    ttl = get_cache_ttl()

    cached = read_cache(cache_file)
    now = time.time()
    cache_age = (now - float(cached.get("fetched_at", 0))) if cached else None

    if mode == "cached":
        if cached is not None and cache_age is not None:
            age_str = format_age(cache_age)
            status = f"Updated {age_str}" if (ttl > 0 and cache_age < ttl) else f"Cached ({age_str}) · checking…"
            out = cached if raw_mode else build_ui_action(cached, status)
        else:
            out = {} if raw_mode else build_ui_action(None, "Fetching live limits from agy…")
        print(json.dumps(out))
        return 0

    if mode == "auto" and cached is not None and cache_age is not None and ttl > 0 and cache_age < ttl:
        out = cached if raw_mode else build_ui_action(cached, f"Updated {format_age(cache_age)}")
        print(json.dumps(out))
        return 0

    try:
        snapshot = refresh_with_lock(cache_file, lock_file, force=(mode == "refresh"))
        age_str = format_age(time.time() - float(snapshot.get("fetched_at", time.time())))
        out = snapshot if raw_mode else build_ui_action(snapshot, f"Updated {age_str}")
    except Exception as exc:
        err_msg = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        if raw_mode:
            out = {"error": err_msg, "cached": cached}
        else:
            out = build_ui_action(cached, f"Error: {err_msg}", status_colour="systemRedColor")

    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
