"""Terminal Hub — Personal cross-device fleet monitor, command drop, and quick-launch PWA."""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import asyncio
import json
import math
import os
from pathlib import Path
import platform
import secrets
import shutil
import sqlite3
import ssl
import subprocess
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
import httpx
from pydantic import BaseModel, Field, field_validator


BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

load_dotenv(BASE_DIR / ".env")

PORT = int(os.getenv("PORT", "8080"))
HOST = os.getenv("HOST", "0.0.0.0")
MAC_AGENT_URL = os.getenv("MAC_AGENT_URL", "http://127.0.0.1:8765/stats").strip()
SURFACE_AGENT_URL = os.getenv(
    "SURFACE_AGENT_URL", "http://<surface-tailscale-ip>:8765/stats"
).strip()
PIXEL_AGENT_URL = os.getenv(
    "PIXEL_AGENT_URL", "http://<pixel-tailscale-ip>:8765/stats"
).strip()
PIXEL_TAILSCALE_HOST = os.getenv("PIXEL_TAILSCALE_HOST", "pixel").strip().lower()
PIXEL_PUSH_TOKEN = os.getenv("PIXEL_PUSH_TOKEN", "").strip()
CODA_TOKEN = os.getenv("CODA_TOKEN", "").strip()
PIXEL_FRESH_SECONDS = int(os.getenv("PIXEL_FRESH_SECONDS", "1800"))
OPENXBL_API_KEY = os.getenv("OPENXBL_API_KEY", "").strip()
OPENXBL_BASE_URL = os.getenv("OPENXBL_BASE_URL", "https://xbl.io/api/v2").strip().rstrip("/")
DB_PATH_RAW = os.getenv("DB_PATH", "data/terminal_hub.db").strip()
DB_PATH = Path(DB_PATH_RAW) if Path(DB_PATH_RAW).is_absolute() else (BASE_DIR / DB_PATH_RAW)

AGENT_TIMEOUT_SECONDS = 2.5
TAILSCALE_TIMEOUT_SECONDS = 2.0
OPENXBL_TIMEOUT_SECONDS = 12.0

XBOX_ACCOUNT_TTL = int(os.getenv("XBOX_ACCOUNT_TTL", "3600"))
XBOX_PRESENCE_TTL = int(os.getenv("XBOX_PRESENCE_TTL", "120"))
XBOX_TITLES_TTL = int(os.getenv("XBOX_TITLES_TTL", "600"))
XBOX_ACHIEVEMENTS_TTL = int(os.getenv("XBOX_ACHIEVEMENTS_TTL", "900"))
XBOX_REFRESH_COOLDOWN = 20.0

DEFAULT_LINKS = [
    ("GitHub", "https://github.com", "Dev", 10),
    ("Tailscale Admin", "https://login.tailscale.com/admin/machines", "Network", 20),
]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_db_connection() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db() -> None:
    with get_db_connection() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS drops (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT NOT NULL,
                tag TEXT NOT NULL DEFAULT '',
                pinned INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_drops_pinned_created
                ON drops (pinned DESC, created_at DESC, id DESC);

            CREATE TABLE IF NOT EXISTS links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                url TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'General',
                sort_order INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS xbox_cache (
                cache_key TEXT PRIMARY KEY,
                payload TEXT NOT NULL,
                fetched_at REAL NOT NULL,
                expires_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS fleet_cache (
                host_id TEXT PRIMARY KEY,
                payload TEXT NOT NULL,
                fetched_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS pixel_telemetry (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                battery_pct REAL,
                charging INTEGER,
                temp_c REAL,
                ram_used_gb REAL,
                ram_total_gb REAL,
                uptime_s INTEGER,
                os_version TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS coda_session (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                active_device_id TEXT NOT NULL DEFAULT '',
                active_device_name TEXT NOT NULL DEFAULT '',
                track_id TEXT,
                title TEXT,
                artist TEXT,
                album TEXT,
                artist_id TEXT,
                album_id TEXT,
                queue_ids_json TEXT NOT NULL DEFAULT '[]',
                position_ms INTEGER NOT NULL DEFAULT 0,
                duration_ms INTEGER NOT NULL DEFAULT 0,
                is_playing INTEGER NOT NULL DEFAULT 0,
                volume REAL NOT NULL DEFAULT 0.85,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS coda_commands (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                target_device_id TEXT NOT NULL,
                action TEXT NOT NULL,
                payload_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_coda_commands_target
                ON coda_commands (target_device_id, id ASC);
            """
        )

        # Safe startup migration for older databases lacking sort_order
        link_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(links)").fetchall()
        }
        if "sort_order" not in link_columns:
            conn.execute(
                "ALTER TABLE links ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0"
            )
            existing_rows = conn.execute(
                "SELECT id FROM links ORDER BY id ASC"
            ).fetchall()
            conn.executemany(
                "UPDATE links SET sort_order = ? WHERE id = ?",
                [(idx, r["id"]) for idx, r in enumerate(existing_rows, start=1)],
            )

        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_links_sort ON links (sort_order ASC, id ASC)"
        )

        row = conn.execute("SELECT COUNT(*) AS count FROM links").fetchone()
        if row and row["count"] == 0:
            conn.executemany(
                "INSERT INTO links (title, url, category, sort_order) VALUES (?, ?, ?, ?)",
                DEFAULT_LINKS,
            )


def _row_to_drop(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "text": row["text"],
        "tag": row["tag"],
        "pinned": bool(row["pinned"]),
        "created_at": row["created_at"],
    }


def _row_to_link(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "url": row["url"],
        "category": row["category"],
        "sort_order": row["sort_order"],
    }


# ---------------------------------------------------------------------------
# Request Schemas
# ---------------------------------------------------------------------------


class DropCreate(BaseModel):
    text: str = Field(..., min_length=1, max_length=10000)
    tag: str = Field(default="", max_length=48)
    pinned: bool = False

    @field_validator("text")
    @classmethod
    def validate_text(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Drop text cannot be empty.")
        return cleaned

    @field_validator("tag")
    @classmethod
    def validate_tag(cls, value: str) -> str:
        return value.strip().lower().replace(" ", "-")


class DropUpdate(BaseModel):
    text: Optional[str] = Field(default=None, min_length=1, max_length=10000)
    tag: Optional[str] = Field(default=None, max_length=48)
    pinned: Optional[bool] = None

    @field_validator("text")
    @classmethod
    def validate_text(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Drop text cannot be empty.")
        return cleaned

    @field_validator("tag")
    @classmethod
    def validate_tag(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return value.strip().lower().replace(" ", "-")


class LinkCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=80)
    url: str = Field(..., min_length=1, max_length=2048)
    category: str = Field(default="General", max_length=40)
    sort_order: Optional[int] = Field(default=None, ge=0, le=99999)

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Title cannot be empty.")
        return cleaned

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        cleaned = value.strip()
        parsed = urlparse(cleaned)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("URL must start with http:// or https:// and include a valid host.")
        return cleaned

    @field_validator("category")
    @classmethod
    def validate_category(cls, value: str) -> str:
        cleaned = value.strip()
        return cleaned if cleaned else "General"


class LinkReorder(BaseModel):
    ids: List[int] = Field(..., min_length=1)

    @field_validator("ids")
    @classmethod
    def validate_ids(cls, value: List[int]) -> List[int]:
        if any(item <= 0 for item in value):
            raise ValueError("Link IDs must be positive integers.")
        if len(set(value)) != len(value):
            raise ValueError("Link IDs must not contain duplicates.")
        return value


class PixelTelemetryPush(BaseModel):
    battery_pct: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    charging: Optional[bool] = None
    temp_c: Optional[float] = Field(default=None, ge=-20.0, le=120.0)
    ram_used_gb: Optional[float] = Field(default=None, ge=0.0, le=256.0)
    ram_total_gb: Optional[float] = Field(default=None, gt=0.0, le=256.0)
    uptime_s: Optional[int] = Field(default=None, ge=0)
    os_version: Optional[str] = Field(default=None, max_length=64)

    @field_validator("os_version")
    @classmethod
    def validate_os_version(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned if cleaned else None


CODA_ALLOWED_ACTIONS = {
    "play",
    "pause",
    "toggle",
    "next",
    "prev",
    "seek",
    "volume",
    "load_queue",
}


class CodaSessionUpdate(BaseModel):
    device_id: str = Field(..., min_length=1, max_length=128)
    device_name: str = Field(..., min_length=1, max_length=128)
    claim: bool = False
    track_id: Optional[str] = Field(default=None, max_length=256)
    title: Optional[str] = Field(default=None, max_length=512)
    artist: Optional[str] = Field(default=None, max_length=512)
    album: Optional[str] = Field(default=None, max_length=512)
    artist_id: Optional[str] = Field(default=None, max_length=256)
    album_id: Optional[str] = Field(default=None, max_length=256)
    queue_ids: Optional[List[str]] = None
    position_ms: Optional[int] = Field(default=None, ge=0)
    duration_ms: Optional[int] = Field(default=None, ge=0)
    is_playing: Optional[bool] = None
    volume: Optional[float] = Field(default=None, ge=0.0, le=1.0)

    @field_validator("device_id", "device_name")
    @classmethod
    def validate_device_fields(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Device identifier and name cannot be empty.")
        return cleaned


class CodaCommandCreate(BaseModel):
    action: str = Field(..., min_length=1, max_length=32)
    payload: Optional[Dict[str, Any]] = None
    target_device_id: Optional[str] = Field(default=None, max_length=128)

    @field_validator("action")
    @classmethod
    def validate_action(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if cleaned not in CODA_ALLOWED_ACTIONS:
            raise ValueError(f"Unsupported action '{cleaned}'.")
        return cleaned


# ---------------------------------------------------------------------------
# Fleet Telemetry Proxy Helpers
# ---------------------------------------------------------------------------


def _to_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def _bytes_to_gb(value: Optional[float]) -> Optional[float]:
    if value is None:
        return None
    return round(value / (1024.0 ** 3), 2)


def _format_uptime(raw_uptime: Any) -> Optional[str]:
    if raw_uptime is None:
        return None
    if isinstance(raw_uptime, str):
        cleaned = raw_uptime.strip()
        return cleaned or None
    seconds = _to_float(raw_uptime)
    if seconds is None or seconds < 0:
        return None
    total_minutes = int(seconds // 60)
    days, rem_minutes = divmod(total_minutes, 1440)
    hours, minutes = divmod(rem_minutes, 60)
    parts: List[str] = []
    if days:
        parts.append(f"{days}d")
    if hours or days:
        parts.append(f"{hours}h")
    parts.append(f"{minutes}m")
    return " ".join(parts)


def _extract_ram_gb(payload: Dict[str, Any]) -> tuple:
    """Normalize RAM used/total in GB across flat or nested stats agent schemas."""
    ram_used_gb = _to_float(payload.get("ram_used_gb"))
    ram_total_gb = _to_float(payload.get("ram_total_gb"))

    if ram_used_gb is None and payload.get("ram_used_bytes") is not None:
        ram_used_gb = _bytes_to_gb(_to_float(payload.get("ram_used_bytes")))
    if ram_total_gb is None and payload.get("ram_total_bytes") is not None:
        ram_total_gb = _bytes_to_gb(_to_float(payload.get("ram_total_bytes")))

    if ram_used_gb is None and payload.get("ram_used_mb") is not None:
        val = _to_float(payload.get("ram_used_mb"))
        ram_used_gb = round(val / 1024.0, 2) if val is not None else None
    if ram_total_gb is None and payload.get("ram_total_mb") is not None:
        val = _to_float(payload.get("ram_total_mb"))
        ram_total_gb = round(val / 1024.0, 2) if val is not None else None

    if ram_used_gb is None and payload.get("ram_used") is not None:
        val = _to_float(payload.get("ram_used"))
        ram_used_gb = _bytes_to_gb(val) if (val is not None and val > 1024) else val
    if ram_total_gb is None and payload.get("ram_total") is not None:
        val = _to_float(payload.get("ram_total"))
        ram_total_gb = _bytes_to_gb(val) if (val is not None and val > 1024) else val

    nested = payload.get("ram") or payload.get("memory")
    if isinstance(nested, dict):
        if ram_used_gb is None:
            if nested.get("used_gb") is not None:
                ram_used_gb = _to_float(nested.get("used_gb"))
            elif nested.get("used_bytes") is not None:
                ram_used_gb = _bytes_to_gb(_to_float(nested.get("used_bytes")))
            elif nested.get("used") is not None:
                val = _to_float(nested.get("used"))
                ram_used_gb = _bytes_to_gb(val) if (val is not None and val > 1024) else val
        if ram_total_gb is None:
            if nested.get("total_gb") is not None:
                ram_total_gb = _to_float(nested.get("total_gb"))
            elif nested.get("total_bytes") is not None:
                ram_total_gb = _bytes_to_gb(_to_float(nested.get("total_bytes")))
            elif nested.get("total") is not None:
                val = _to_float(nested.get("total"))
                ram_total_gb = _bytes_to_gb(val) if (val is not None and val > 1024) else val

    ram_percent = _to_float(payload.get("ram_percent"))
    if ram_percent is None and isinstance(nested, dict):
        ram_percent = _to_float(nested.get("percent"))
    if ram_percent is None and ram_used_gb is not None and ram_total_gb and ram_total_gb > 0:
        ram_percent = round((ram_used_gb / ram_total_gb) * 100.0, 1)

    return (
        round(ram_used_gb, 2) if ram_used_gb is not None else None,
        round(ram_total_gb, 2) if ram_total_gb is not None else None,
        round(ram_percent, 1) if ram_percent is not None else None,
    )


def _extract_temps(payload: Dict[str, Any]) -> tuple:
    """Extract optional CPU/GPU temperatures in °C across flat or nested stats schemas."""
    cpu_raw = payload.get("cpuTempC")
    if cpu_raw is None:
        cpu_raw = payload.get("cpu_temp_c")
    if cpu_raw is None and isinstance(payload.get("cpu"), dict):
        cpu_obj = payload["cpu"]
        cpu_raw = (
            cpu_obj.get("tempC")
            if cpu_obj.get("tempC") is not None
            else cpu_obj.get("temp_c")
        )
    if cpu_raw is None and isinstance(payload.get("temps"), dict):
        temps_obj = payload["temps"]
        cpu_raw = (
            temps_obj.get("cpu")
            if temps_obj.get("cpu") is not None
            else temps_obj.get("cpu_c")
        )

    gpu_raw = payload.get("gpuTempC")
    if gpu_raw is None:
        gpu_raw = payload.get("gpu_temp_c")
    if gpu_raw is None and isinstance(payload.get("gpu"), dict):
        gpu_obj = payload["gpu"]
        gpu_raw = (
            gpu_obj.get("tempC")
            if gpu_obj.get("tempC") is not None
            else gpu_obj.get("temp_c")
        )
    if gpu_raw is None and isinstance(payload.get("temps"), dict):
        temps_obj = payload["temps"]
        gpu_raw = (
            temps_obj.get("gpu")
            if temps_obj.get("gpu") is not None
            else temps_obj.get("gpu_c")
        )

    cpu_temp = _to_float(cpu_raw)
    gpu_temp = _to_float(gpu_raw)
    return (
        round(cpu_temp, 1) if cpu_temp is not None else None,
        round(gpu_temp, 1) if gpu_temp is not None else None,
    )


def _detect_local_macos_version() -> Optional[str]:
    if platform.system() != "Darwin":
        return None
    try:
        out = subprocess.check_output(
            ["sw_vers", "-productVersion"], timeout=2.0, text=True
        ).strip()
        if out:
            return f"macOS {out}"
    except Exception:
        pass
    mac_ver = platform.mac_ver()[0]
    return f"macOS {mac_ver}" if mac_ver else None


LOCAL_MACOS_VERSION = _detect_local_macos_version()


def _format_friendly_os(
    raw_os: Optional[str], platform_hint: str, url: str = ""
) -> Optional[str]:
    if platform_hint == "macos":
        parsed = urlparse(url) if url else None
        is_local = parsed is not None and parsed.hostname in ("127.0.0.1", "localhost", "::1")
        if is_local and LOCAL_MACOS_VERSION:
            return LOCAL_MACOS_VERSION
        if raw_os and raw_os.lower().startswith("darwin"):
            parts = raw_os.split()
            if len(parts) >= 2:
                ver_parts = parts[1].split(".")
                try:
                    major = int(ver_parts[0])
                    minor = ver_parts[1] if len(ver_parts) > 1 else "0"
                    if major >= 26:
                        return f"macOS {major}.{minor}"
                    if major == 25:
                        return f"macOS 26.{minor}"
                    if major >= 20:
                        return f"macOS {major - 9}.{minor}"
                except ValueError:
                    pass
            return "macOS"
    return str(raw_os) if raw_os is not None else None


def _is_placeholder_url(url: str) -> bool:
    if not url:
        return True
    if "<" in url or ">" in url:
        return True
    parsed = urlparse(url)
    return parsed.scheme not in ("http", "https") or not parsed.netloc


async def _poll_agent(
    client: httpx.AsyncClient,
    host_id: str,
    label: str,
    platform_hint: str,
    url: str,
) -> Dict[str, Any]:
    base_result: Dict[str, Any] = {
        "id": host_id,
        "label": label,
        "platform": platform_hint,
        "online": False,
        "latency_ms": None,
        "hostname": None,
        "os": None,
        "uptime": None,
        "cpu_percent": None,
        "ram_used_gb": None,
        "ram_total_gb": None,
        "ram_percent": None,
        "cpuTempC": None,
        "gpuTempC": None,
        "error": None,
    }

    if _is_placeholder_url(url):
        base_result["error"] = "Agent URL not configured"
        return base_result

    started = time.perf_counter()
    try:
        response = await client.get(url)
        latency_ms = round((time.perf_counter() - started) * 1000.0, 1)
        base_result["latency_ms"] = latency_ms

        if response.status_code != 200:
            base_result["error"] = f"HTTP {response.status_code}"
            return base_result

        payload = response.json()
        if not isinstance(payload, dict):
            base_result["error"] = "Unexpected payload format"
            return base_result

        cpu_raw = (
            payload.get("cpu_percent")
            if payload.get("cpu_percent") is not None
            else payload.get("cpu_pct", payload.get("cpu"))
        )
        if isinstance(cpu_raw, dict):
            cpu_raw = (
                cpu_raw.get("usage_percent")
                if cpu_raw.get("usage_percent") is not None
                else cpu_raw.get("percent", cpu_raw.get("usage"))
            )
        cpu_percent = _to_float(cpu_raw)

        ram_used_gb, ram_total_gb, ram_percent = _extract_ram_gb(payload)
        cpu_temp_c, gpu_temp_c = _extract_temps(payload)

        sys_info = payload.get("system") if isinstance(payload.get("system"), dict) else {}

        uptime_raw = (
            payload.get("uptime")
            if payload.get("uptime") is not None
            else payload.get("uptime_seconds", payload.get("uptime_sec", sys_info.get("uptime_sec")))
        )

        os_name = (
            payload.get("os")
            or payload.get("platform")
            or sys_info.get("os")
            or (payload.get("system") if isinstance(payload.get("system"), str) else None)
        )
        friendly_os = _format_friendly_os(
            str(os_name) if os_name is not None else None, platform_hint, url
        )
        hostname = payload.get("hostname") or payload.get("host") or sys_info.get("hostname") or label

        base_result.update(
            {
                "online": True,
                "hostname": str(hostname),
                "os": friendly_os,
                "uptime": _format_uptime(uptime_raw),
                "cpu_percent": round(cpu_percent, 1) if cpu_percent is not None else None,
                "ram_used_gb": ram_used_gb,
                "ram_total_gb": ram_total_gb,
                "ram_percent": ram_percent,
                "cpuTempC": cpu_temp_c,
                "gpuTempC": gpu_temp_c,
                "error": None,
            }
        )
        return base_result
    except httpx.TimeoutException:
        base_result["latency_ms"] = round((time.perf_counter() - started) * 1000.0, 1)
        base_result["error"] = "Timed out"
        return base_result
    except httpx.RequestError:
        base_result["error"] = "Unreachable"
        return base_result
    except ValueError:
        base_result["error"] = "Invalid JSON response"
        return base_result
    except Exception:
        base_result["error"] = "Agent error"
        return base_result


def _extract_battery(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Extract battery percentage, charging status, and battery temp from RigPulse payloads."""
    battery_obj = payload.get("battery") if isinstance(payload.get("battery"), dict) else {}

    pct_raw = payload.get("battery_percent")
    if pct_raw is None:
        pct_raw = payload.get("battery_pct")
    if pct_raw is None:
        pct_raw = payload.get("batteryLevel")
    if pct_raw is None:
        pct_raw = battery_obj.get("percent")
    if pct_raw is None:
        pct_raw = battery_obj.get("level")
    if pct_raw is None:
        pct_raw = battery_obj.get("pct")

    pct = _to_float(pct_raw)
    if pct is not None:
        pct = max(0.0, min(100.0, round(pct, 1)))

    charging_raw = payload.get("charging")
    if charging_raw is None:
        charging_raw = payload.get("is_charging")
    if charging_raw is None:
        charging_raw = payload.get("isCharging")
    if charging_raw is None:
        charging_raw = battery_obj.get("charging")
    if charging_raw is None:
        charging_raw = battery_obj.get("is_charging")
    if charging_raw is None:
        charging_raw = battery_obj.get("isCharging")

    status_raw = (
        payload.get("battery_status")
        or payload.get("batteryStatus")
        or battery_obj.get("status")
        or battery_obj.get("state")
    )

    charging: Optional[bool] = None
    if isinstance(charging_raw, bool):
        charging = charging_raw
    elif isinstance(charging_raw, (int, float)):
        charging = bool(charging_raw)
    elif isinstance(status_raw, str):
        lowered = status_raw.strip().lower()
        if lowered in ("charging", "ac", "usb", "wireless", "plugged"):
            charging = True
        elif lowered in ("discharging", "not_charging", "not charging", "unplugged"):
            charging = False
        elif lowered == "full":
            charging = False

    status_label: Optional[str] = None
    if isinstance(status_raw, str) and status_raw.strip():
        status_label = status_raw.strip().replace("_", " ").title()
    elif charging is True:
        status_label = "Charging"
    elif charging is False:
        status_label = "Full" if (pct is not None and pct >= 99.5) else "Discharging"

    temp_raw = payload.get("batteryTempC")
    if temp_raw is None:
        temp_raw = payload.get("battery_temp_c")
    if temp_raw is None:
        temp_raw = battery_obj.get("temp_c")
    if temp_raw is None:
        temp_raw = battery_obj.get("tempC")
    if temp_raw is None:
        temp_raw = battery_obj.get("temperature_c")
    temp_c = _to_float(temp_raw)

    return {
        "battery_percent": pct,
        "battery_charging": charging,
        "battery_status": status_label,
        "battery_temp_c": round(temp_c, 1) if temp_c is not None else None,
    }


def _save_fleet_cache(host_id: str, data: Dict[str, Any]) -> None:
    try:
        with get_db_connection() as conn:
            conn.execute(
                """
                INSERT INTO fleet_cache (host_id, payload, fetched_at)
                VALUES (?, ?, ?)
                ON CONFLICT(host_id) DO UPDATE SET
                    payload = excluded.payload,
                    fetched_at = excluded.fetched_at
                """,
                (host_id, json.dumps(data), utc_now_iso()),
            )
    except Exception:
        pass


def _load_fleet_cache(host_id: str) -> Optional[Tuple[Dict[str, Any], str]]:
    try:
        with get_db_connection() as conn:
            row = conn.execute(
                "SELECT payload, fetched_at FROM fleet_cache WHERE host_id = ?",
                (host_id,),
            ).fetchone()
        if not row:
            return None
        parsed = json.loads(row["payload"])
        if isinstance(parsed, dict):
            return parsed, str(row["fetched_at"])
    except Exception:
        pass
    return None


def _find_tailscale_bin() -> Optional[str]:
    for candidate in (
        "/opt/homebrew/bin/tailscale",
        "/usr/local/bin/tailscale",
        "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
    ):
        if Path(candidate).is_file():
            return candidate
    return shutil.which("tailscale")


async def _check_tailscale_peer(host_hint: str) -> Dict[str, Any]:
    """Query local Tailscale status for peer reachability without exposing IPs or domains."""
    result: Dict[str, Any] = {
        "tailscale_online": None,
        "tailscale_status": "Unknown",
        "tailscale_last_seen": None,
        "tailscale_os": None,
        "tailscale_hostname": None,
    }
    ts_bin = _find_tailscale_bin()
    if not ts_bin or not host_hint:
        return result

    try:
        proc = await asyncio.create_subprocess_exec(
            ts_bin,
            "status",
            "--json",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(
            proc.communicate(), timeout=TAILSCALE_TIMEOUT_SECONDS
        )
        if proc.returncode != 0 or not stdout:
            return result
        data = json.loads(stdout.decode("utf-8", errors="replace"))
        peers = data.get("Peer") if isinstance(data, dict) else None
        if not isinstance(peers, dict):
            return result

        target = host_hint.strip().lower()
        matched: Optional[Dict[str, Any]] = None
        for peer in peers.values():
            if not isinstance(peer, dict):
                continue
            hn = str(peer.get("HostName") or "").strip().lower()
            os_val = str(peer.get("OS") or "").strip().lower()
            if hn == target or target in hn or (target == "pixel" and os_val == "android"):
                matched = peer
                if hn == target:
                    break

        if not matched:
            result["tailscale_online"] = False
            result["tailscale_status"] = "Not Found"
            return result

        online = bool(matched.get("Online"))
        active = bool(matched.get("Active"))
        last_seen = matched.get("LastSeen")
        if last_seen == "0001-01-01T00:00:00Z":
            last_seen = None

        if online and active:
            ts_status = "Direct / Active"
        elif online:
            ts_status = "Reachable"
        else:
            ts_status = "Offline"

        os_name = matched.get("OS")
        if isinstance(os_name, str) and os_name.lower() == "android":
            os_name = "Android"

        result.update(
            {
                "tailscale_online": online,
                "tailscale_status": ts_status,
                "tailscale_last_seen": last_seen,
                "tailscale_os": os_name,
                "tailscale_hostname": matched.get("HostName") or host_hint,
            }
        )
        return result
    except Exception:
        return result


def _format_age_ago(age_seconds: float) -> str:
    secs = max(0, int(age_seconds))
    if secs < 60:
        return "just now"
    mins = secs // 60
    if mins < 60:
        return f"{mins}m ago"
    hours = mins // 60
    rem_mins = mins % 60
    if hours < 24:
        return f"{hours}h {rem_mins}m ago" if rem_mins else f"{hours}h ago"
    days = hours // 24
    return f"{days}d ago"


def _parse_iso_utc(iso_str: Optional[str]) -> Optional[datetime]:
    if not iso_str:
        return None
    try:
        cleaned = iso_str.strip()
        if cleaned.endswith("Z"):
            cleaned = cleaned[:-1] + "+00:00"
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _save_pixel_telemetry(payload: PixelTelemetryPush) -> Dict[str, Any]:
    updated_at = utc_now_iso()
    charging_int = None if payload.charging is None else int(bool(payload.charging))
    with get_db_connection() as conn:
        conn.execute(
            """
            INSERT INTO pixel_telemetry (
                id, battery_pct, charging, temp_c, ram_used_gb,
                ram_total_gb, uptime_s, os_version, updated_at
            )
            VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                battery_pct = excluded.battery_pct,
                charging = excluded.charging,
                temp_c = excluded.temp_c,
                ram_used_gb = excluded.ram_used_gb,
                ram_total_gb = excluded.ram_total_gb,
                uptime_s = excluded.uptime_s,
                os_version = excluded.os_version,
                updated_at = excluded.updated_at
            """,
            (
                round(payload.battery_pct, 1) if payload.battery_pct is not None else None,
                charging_int,
                round(payload.temp_c, 1) if payload.temp_c is not None else None,
                round(payload.ram_used_gb, 2) if payload.ram_used_gb is not None else None,
                round(payload.ram_total_gb, 2) if payload.ram_total_gb is not None else None,
                payload.uptime_s,
                payload.os_version,
                updated_at,
            ),
        )
    return {
        "ok": True,
        "updated_at": updated_at,
        "battery_pct": round(payload.battery_pct, 1) if payload.battery_pct is not None else None,
        "charging": payload.charging,
        "temp_c": round(payload.temp_c, 1) if payload.temp_c is not None else None,
        "ram_used_gb": round(payload.ram_used_gb, 2) if payload.ram_used_gb is not None else None,
        "ram_total_gb": round(payload.ram_total_gb, 2) if payload.ram_total_gb is not None else None,
        "uptime_s": payload.uptime_s,
        "os_version": payload.os_version,
    }


def _load_pixel_telemetry() -> Optional[Dict[str, Any]]:
    try:
        with get_db_connection() as conn:
            row = conn.execute(
                """
                SELECT battery_pct, charging, temp_c, ram_used_gb,
                       ram_total_gb, uptime_s, os_version, updated_at
                FROM pixel_telemetry
                WHERE id = 1
                """
            ).fetchone()
        if not row:
            return None
        return {
            "battery_pct": row["battery_pct"],
            "charging": None if row["charging"] is None else bool(row["charging"]),
            "temp_c": row["temp_c"],
            "ram_used_gb": row["ram_used_gb"],
            "ram_total_gb": row["ram_total_gb"],
            "uptime_s": row["uptime_s"],
            "os_version": row["os_version"],
            "updated_at": row["updated_at"],
        }
    except Exception:
        return None


async def _poll_pixel_agent(
    client: httpx.AsyncClient,
    host_id: str,
    label: str,
    url: str,
    tailscale_host: str,
) -> Dict[str, Any]:
    """Assemble Pixel 10 Pro status from RigPulse push telemetry + Tailscale reachability."""
    ts_info = await _check_tailscale_peer(tailscale_host)
    pushed = _load_pixel_telemetry()

    base_result: Dict[str, Any] = {
        "id": host_id,
        "label": label,
        "platform": "android",
        "online": False,
        "latency_ms": None,
        "hostname": ts_info.get("tailscale_hostname") or "pixel",
        "os": ts_info.get("tailscale_os") or "Android",
        "uptime": None,
        "cpu_percent": None,
        "ram_used_gb": None,
        "ram_total_gb": None,
        "ram_percent": None,
        "cpuTempC": None,
        "gpuTempC": None,
        "error": None,
        "battery_percent": None,
        "battery_charging": None,
        "battery_status": None,
        "battery_temp_c": None,
        "freshness": "standby",
        "freshness_label": "Standby",
        "age_seconds": None,
        "updated_at": None,
        "stale": False,
        "stale_at": None,
    }
    base_result.update(ts_info)
    base_result["tailscale_reachable"] = bool(ts_info.get("tailscale_online") is True)

    if pushed is not None:
        updated_at = pushed.get("updated_at")
        dt = _parse_iso_utc(updated_at)
        age_secs = (
            max(0.0, (datetime.now(timezone.utc) - dt).total_seconds())
            if dt is not None
            else float(PIXEL_FRESH_SECONDS + 1)
        )
        is_fresh = age_secs <= PIXEL_FRESH_SECONDS
        age_label = _format_age_ago(age_secs)

        ram_used = _to_float(pushed.get("ram_used_gb"))
        ram_total = _to_float(pushed.get("ram_total_gb"))
        ram_pct = (
            round((ram_used / ram_total) * 100.0, 1)
            if (ram_used is not None and ram_total and ram_total > 0)
            else None
        )
        bat_pct = _to_float(pushed.get("battery_pct"))
        charging = pushed.get("charging")
        if charging is True:
            bat_status = "Charging"
        elif charging is False:
            bat_status = "Full" if (bat_pct is not None and bat_pct >= 99.5) else "Discharging"
        else:
            bat_status = None

        base_result.update(
            {
                "online": is_fresh,
                "os": pushed.get("os_version") or base_result["os"],
                "uptime": _format_uptime(pushed.get("uptime_s")),
                "ram_used_gb": round(ram_used, 2) if ram_used is not None else None,
                "ram_total_gb": round(ram_total, 2) if ram_total is not None else None,
                "ram_percent": ram_pct,
                "battery_percent": round(bat_pct, 1) if bat_pct is not None else None,
                "battery_charging": charging,
                "battery_status": bat_status,
                "battery_temp_c": _to_float(pushed.get("temp_c")),
                "freshness": "fresh" if is_fresh else "stale",
                "freshness_label": (
                    f"Updated {age_label}" if age_label != "just now" else "Updated just now"
                ),
                "age_seconds": int(age_secs),
                "updated_at": updated_at,
                "stale": not is_fresh,
                "stale_at": updated_at if not is_fresh else None,
            }
        )
        if is_fresh:
            base_result["tailscale_reachable"] = True
        return base_result

    # No pushed telemetry yet: keep standby state (optionally check legacy pull agent only if configured & fast)
    return base_result


# ---------------------------------------------------------------------------
# OpenXBL (xbl.io) Xbox Live Integration & SQLite Cache
# ---------------------------------------------------------------------------


def _upgrade_https_url(url: Optional[str]) -> Optional[str]:
    if not url or not isinstance(url, str):
        return None
    cleaned = url.strip()
    if cleaned.startswith("http://store-images.s-microsoft.com") or cleaned.startswith(
        "http://images-eds.xboxlive.com"
    ):
        return "https://" + cleaned[len("http://") :]
    return cleaned


def _format_playtime_minutes(minutes: Optional[int]) -> Optional[str]:
    if minutes is None or minutes < 0:
        return None
    if minutes < 60:
        return f"{minutes}m"
    hours, rem = divmod(minutes, 60)
    if hours >= 100:
        return f"{hours}h {rem}m" if rem else f"{hours}h"
    return f"{hours}h {rem}m"


def _read_xbox_cache(cache_key: str) -> Optional[Tuple[Any, float, float]]:
    with get_db_connection() as conn:
        row = conn.execute(
            "SELECT payload, fetched_at, expires_at FROM xbox_cache WHERE cache_key = ?",
            (cache_key,),
        ).fetchone()
    if not row:
        return None
    try:
        return json.loads(row["payload"]), float(row["fetched_at"]), float(row["expires_at"])
    except Exception:
        return None


def _write_xbox_cache(cache_key: str, data: Any, ttl_seconds: int) -> float:
    now = time.time()
    expires_at = now + max(10, ttl_seconds)
    with get_db_connection() as conn:
        conn.execute(
            """
            INSERT INTO xbox_cache (cache_key, payload, fetched_at, expires_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(cache_key) DO UPDATE SET
                payload = excluded.payload,
                fetched_at = excluded.fetched_at,
                expires_at = excluded.expires_at
            """,
            (cache_key, json.dumps(data), now, expires_at),
        )
    return now


def _epoch_to_iso(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


async def _openxbl_get_via_curl(url: str, api_key: str) -> Tuple[int, str]:
    """Fallback using system curl when Python's LibreSSL lacks TLS 1.3 support."""
    curl_bin = shutil.which("curl") or "/usr/bin/curl"
    proc = await asyncio.create_subprocess_exec(
        curl_bin,
        "-sS",
        "--max-time",
        str(int(OPENXBL_TIMEOUT_SECONDS)),
        "-H",
        f"X-Authorization: {api_key}",
        "-H",
        "Accept: application/json",
        "-H",
        "Accept-Language: en-US",
        "-w",
        "\n%{http_code}",
        url,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await asyncio.wait_for(
        proc.communicate(), timeout=OPENXBL_TIMEOUT_SECONDS + 2.0
    )
    if proc.returncode != 0:
        err_msg = stderr.decode("utf-8", errors="replace").strip() or "Network error"
        raise RuntimeError(err_msg)
    raw = stdout.decode("utf-8", errors="replace")
    body, _, code_str = raw.rpartition("\n")
    try:
        status_code = int(code_str.strip())
    except ValueError:
        status_code = 502
    return status_code, body


async def _openxbl_request(path: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    api_key = os.getenv("OPENXBL_API_KEY", OPENXBL_API_KEY).strip()
    if not api_key:
        return None, "OPENXBL_API_KEY not configured"

    url = f"{OPENXBL_BASE_URL}/{path.lstrip('/')}"
    headers = {
        "X-Authorization": api_key,
        "Accept": "application/json",
        "Accept-Language": "en-US",
    }

    status_code = 0
    body_text = ""

    # macOS CommandLineTools Python 3.9 ships LibreSSL 2.8.3 which cannot negotiate
    # TLS 1.3 with Cloudflare/xbl.io; use system curl directly on LibreSSL 2.x.
    use_curl_directly = ssl.OPENSSL_VERSION.startswith("LibreSSL 2.")

    if use_curl_directly:
        try:
            status_code, body_text = await _openxbl_get_via_curl(url, api_key)
        except Exception:
            return None, "OpenXBL request failed"
    else:
        try:
            timeout = httpx.Timeout(OPENXBL_TIMEOUT_SECONDS, connect=8.0)
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
                resp = await client.get(url, headers=headers)
                status_code = resp.status_code
                body_text = resp.text
        except (httpx.ConnectError, ssl.SSLError) as exc:
            if "TLS" in str(exc).upper() or "SSL" in str(exc).upper():
                try:
                    status_code, body_text = await _openxbl_get_via_curl(url, api_key)
                except Exception:
                    return None, "OpenXBL TLS connection failed"
            else:
                return None, "OpenXBL unreachable"
        except httpx.TimeoutException:
            return None, "OpenXBL request timed out"
        except httpx.RequestError:
            return None, "OpenXBL unreachable"
        except Exception:
            return None, "OpenXBL request failed"

    if status_code == 401 or status_code == 403:
        return None, "OpenXBL API key rejected"
    if status_code == 429:
        return None, "OpenXBL rate limit reached"
    if status_code < 200 or status_code >= 300:
        return None, f"OpenXBL HTTP {status_code}"

    try:
        parsed = json.loads(body_text)
        if not isinstance(parsed, dict):
            return None, "Unexpected OpenXBL response"
        return parsed, None
    except ValueError:
        return None, "Invalid OpenXBL JSON response"


async def _get_openxbl_cached(
    cache_key: str,
    path: str,
    ttl_seconds: int,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """Fetch OpenXBL endpoint with SQLite caching and stale-on-error fallback."""
    cached_row = _read_xbox_cache(cache_key)
    now = time.time()

    if cached_row is not None:
        cached_data, fetched_at, expires_at = cached_row
        # Protect rate limits even when force_refresh is requested rapidly
        within_cooldown = force_refresh and (now - fetched_at) < XBOX_REFRESH_COOLDOWN
        if (not force_refresh and now < expires_at) or within_cooldown:
            return {
                "data": cached_data,
                "cached": True,
                "stale": False,
                "fetched_at": _epoch_to_iso(fetched_at),
                "error": None,
            }

    data, error = await _openxbl_request(path)
    if data is not None:
        fetched_at = _write_xbox_cache(cache_key, data, ttl_seconds)
        return {
            "data": data,
            "cached": False,
            "stale": False,
            "fetched_at": _epoch_to_iso(fetched_at),
            "error": None,
        }

    # Graceful stale fallback on API error or rate limit
    if cached_row is not None:
        cached_data, fetched_at, _ = cached_row
        return {
            "data": cached_data,
            "cached": True,
            "stale": True,
            "fetched_at": _epoch_to_iso(fetched_at),
            "error": error,
        }

    return {
        "data": None,
        "cached": False,
        "stale": False,
        "fetched_at": None,
        "error": error,
    }


def _unwrap_openxbl_content(payload: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    content = payload.get("content")
    if isinstance(content, dict):
        return content
    return payload


def _parse_xbox_account(payload: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    content = _unwrap_openxbl_content(payload)
    users = content.get("profileUsers")
    if not isinstance(users, list) or not users:
        return {"gamertag": None, "gamerscore": None, "avatar_url": None, "xuid": None}

    user = users[0] if isinstance(users[0], dict) else {}
    settings_map: Dict[str, str] = {}
    for item in user.get("settings") or []:
        if isinstance(item, dict) and item.get("id"):
            settings_map[str(item["id"])] = str(item.get("value") or "")

    gamertag = (
        settings_map.get("ModernGamertag")
        or settings_map.get("Gamertag")
        or settings_map.get("UniqueModernGamertag")
        or None
    )
    gs_raw = settings_map.get("Gamerscore")
    gamerscore = int(gs_raw) if (gs_raw and gs_raw.isdigit()) else None
    avatar_url = _upgrade_https_url(settings_map.get("GameDisplayPicRaw"))

    return {
        "xuid": user.get("id"),
        "gamertag": gamertag,
        "gamerscore": gamerscore,
        "avatar_url": avatar_url,
    }


def _parse_xbox_presence(payload: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    content = _unwrap_openxbl_content(payload)
    state_str = str(content.get("state") or "Offline")
    online = state_str.lower() == "online"

    active_title_id: Optional[str] = None
    active_title_name: Optional[str] = None
    active_device: Optional[str] = None

    devices = content.get("devices")
    if isinstance(devices, list):
        # Prefer Xbox console active full-screen titles over background/system apps
        for dev in devices:
            if not isinstance(dev, dict):
                continue
            dev_type = str(dev.get("type") or "")
            titles = dev.get("titles") or []
            for t in titles:
                if not isinstance(t, dict):
                    continue
                t_name = str(t.get("name") or "").strip()
                t_state = str(t.get("state") or "").lower()
                t_place = str(t.get("placement") or "").lower()
                if not t_name or t_name.lower() in ("home", "online", "xbox app", "dashboard"):
                    continue
                if t_state == "active" and t_place in ("full", "fill", ""):
                    active_title_id = str(t.get("id") or "") or None
                    active_title_name = t_name
                    active_device = dev_type
                    break
            if active_title_name:
                break

    return {
        "online": online,
        "presence_state": state_str,
        "active_title_id": active_title_id,
        "active_title_name": active_title_name,
        "active_device": active_device,
    }


def _pick_cover_art(title_obj: Dict[str, Any]) -> Optional[str]:
    images = title_obj.get("images")
    if isinstance(images, list):
        preferred_types = (
            "BoxArt",
            "FeaturePromotionalSquareArt",
            "BrandedKeyArt",
            "Poster",
            "TitledHeroArt",
        )
        for ptype in preferred_types:
            for img in images:
                if isinstance(img, dict) and img.get("type") == ptype and img.get("url"):
                    return _upgrade_https_url(img["url"])
    return _upgrade_https_url(title_obj.get("displayImage"))


def _parse_xbox_titles(payload: Optional[Dict[str, Any]], limit: int = 10) -> List[Dict[str, Any]]:
    content = _unwrap_openxbl_content(payload)
    titles = content.get("titles")
    if not isinstance(titles, list):
        return []

    parsed: List[Dict[str, Any]] = []
    for t in titles:
        if not isinstance(t, dict):
            continue
        if str(t.get("type") or "").lower() not in ("game", ""):
            continue
        title_id = str(t.get("titleId") or "").strip()
        name = str(t.get("name") or "").strip()
        if not title_id or not name:
            continue

        ach = t.get("achievement") if isinstance(t.get("achievement"), dict) else {}
        cur_gs = int(ach.get("currentGamerscore") or 0)
        tot_gs = int(ach.get("totalGamerscore") or 0)
        cur_ach = int(ach.get("currentAchievements") or 0)
        tot_ach = int(ach.get("totalAchievements") or 0)
        progress = ach.get("progressPercentage")
        if progress is None and tot_gs > 0:
            progress = round((cur_gs / tot_gs) * 100)
        completion_pct = max(0, min(100, int(round(float(progress or 0)))))

        parsed.append(
            {
                "title_id": title_id,
                "name": name,
                "cover_url": _pick_cover_art(t),
                "current_gamerscore": cur_gs,
                "total_gamerscore": tot_gs,
                "current_achievements": cur_ach,
                "total_achievements": tot_ach,
                "completion_percent": completion_pct,
                "devices": t.get("devices") if isinstance(t.get("devices"), list) else [],
            }
        )
        if len(parsed) >= limit:
            break
    return parsed


def _parse_xbox_playtime(payload: Optional[Dict[str, Any]]) -> Optional[int]:
    content = _unwrap_openxbl_content(payload)
    groups = content.get("groups")
    if isinstance(groups, list):
        for group in groups:
            if not isinstance(group, dict):
                continue
            for col in group.get("statlistscollection") or []:
                if not isinstance(col, dict):
                    continue
                for stat in col.get("stats") or []:
                    if not isinstance(stat, dict):
                        continue
                    if str(stat.get("name") or "").lower() == "minutesplayed":
                        val = _to_float(stat.get("value"))
                        if val is not None and val >= 0:
                            return int(round(val))
    # Also check top-level statlistscollection if returned directly
    for col in content.get("statlistscollection") or []:
        if not isinstance(col, dict):
            continue
        for stat in col.get("stats") or []:
            if not isinstance(stat, dict):
                continue
            if str(stat.get("name") or "").lower() == "minutesplayed":
                val = _to_float(stat.get("value"))
                if val is not None and val >= 0:
                    return int(round(val))
    return None


def _parse_xbox_achievements(payload: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    content = _unwrap_openxbl_content(payload)
    raw_list = content.get("achievements")
    if not isinstance(raw_list, list):
        return []

    items: List[Dict[str, Any]] = []
    for a in raw_list:
        if not isinstance(a, dict):
            continue
        progress_state = str(a.get("progressState") or "NotStarted")
        if progress_state == "Achieved":
            state = "unlocked"
        elif progress_state == "InProgress":
            state = "in_progress"
        else:
            state = "locked"

        gamerscore = 0
        for reward in a.get("rewards") or []:
            if isinstance(reward, dict) and str(reward.get("type") or "").lower() == "gamerscore":
                try:
                    gamerscore = int(reward.get("value") or 0)
                except (TypeError, ValueError):
                    gamerscore = 0
                break

        icon_url = None
        for asset in a.get("mediaAssets") or []:
            if isinstance(asset, dict) and asset.get("url"):
                icon_url = _upgrade_https_url(asset["url"])
                break

        progression = a.get("progression") if isinstance(a.get("progression"), dict) else {}
        unlocked_at = progression.get("timeUnlocked")
        if unlocked_at and str(unlocked_at).startswith("0001-01-01"):
            unlocked_at = None

        progress_percent: Optional[int] = None
        progress_text: Optional[str] = None
        reqs = progression.get("requirements")
        if isinstance(reqs, list) and reqs:
            req = reqs[0] if isinstance(reqs[0], dict) else {}
            cur_val = _to_float(req.get("current"))
            tgt_val = _to_float(req.get("target"))
            if cur_val is not None and tgt_val and tgt_val > 0:
                progress_percent = max(0, min(100, int(round((cur_val / tgt_val) * 100))))
                cur_fmt = int(cur_val) if cur_val.is_integer() else round(cur_val, 1)
                tgt_fmt = int(tgt_val) if tgt_val.is_integer() else round(tgt_val, 1)
                progress_text = f"{cur_fmt} / {tgt_fmt}"

        rarity = a.get("rarity") if isinstance(a.get("rarity"), dict) else {}
        rarity_pct = _to_float(rarity.get("currentPercentage"))
        if rarity_pct is not None:
            rarity_pct = round(rarity_pct, 2)
        is_rare = rarity_pct is not None and rarity_pct < 10.0

        items.append(
            {
                "id": str(a.get("id") or ""),
                "name": str(a.get("name") or "Achievement"),
                "description": str(a.get("description") or ""),
                "locked_description": str(a.get("lockedDescription") or a.get("description") or ""),
                "gamerscore": gamerscore,
                "icon_url": icon_url,
                "state": state,
                "progress_percent": progress_percent,
                "progress_text": progress_text,
                "unlocked_at": unlocked_at,
                "is_secret": bool(a.get("isSecret")),
                "rarity_percent": rarity_pct,
                "is_rare": is_rare,
            }
        )

    # Sort: unlocked by most recent first, in_progress by highest progress, locked by highest rarity
    def _sort_key(item: Dict[str, Any]) -> Tuple[int, str, float]:
        if item["state"] == "unlocked":
            return (0, str(item.get("unlocked_at") or ""), 0.0)
        if item["state"] == "in_progress":
            return (1, "", -(item.get("progress_percent") or 0.0))
        return (2, "", item.get("rarity_percent") if item.get("rarity_percent") is not None else 999.0)

    items.sort(key=_sort_key)
    # Reverse unlocked order so newest unlocks appear first
    unlocked_items = sorted(
        [x for x in items if x["state"] == "unlocked"],
        key=lambda x: str(x.get("unlocked_at") or ""),
        reverse=True,
    )
    in_progress_items = sorted(
        [x for x in items if x["state"] == "in_progress"],
        key=lambda x: (x.get("progress_percent") or 0),
        reverse=True,
    )
    locked_items = [x for x in items if x["state"] == "locked"]
    return in_progress_items + locked_items + unlocked_items


# ---------------------------------------------------------------------------
# FastAPI Application
# ---------------------------------------------------------------------------


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="Terminal Hub",
    version="1.1.0",
    lifespan=lifespan,
)


@app.get("/api/health")
async def health() -> Dict[str, str]:
    return {"status": "ok", "timestamp": utc_now_iso()}


@app.get("/api/fleet")
async def get_fleet() -> Dict[str, Any]:
    timeout = httpx.Timeout(AGENT_TIMEOUT_SECONDS, connect=AGENT_TIMEOUT_SECONDS)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        mac_host, surface_host, pixel_host = await asyncio.gather(
            _poll_agent(client, "mac", "Mac mini M4", "macos", MAC_AGENT_URL),
            _poll_agent(client, "surface", "Surface Pro 11", "windows", SURFACE_AGENT_URL),
            _poll_pixel_agent(
                client,
                "pixel",
                "Pixel 10 Pro",
                PIXEL_AGENT_URL,
                PIXEL_TAILSCALE_HOST,
            ),
        )
    return {
        "checked_at": utc_now_iso(),
        "hosts": [mac_host, surface_host, pixel_host],
    }


@app.post("/api/fleet/pixel")
async def push_pixel_telemetry(
    payload: PixelTelemetryPush,
    x_push_token: Optional[str] = Header(default=None, alias="X-Push-Token"),
) -> Dict[str, Any]:
    expected_token = os.getenv("PIXEL_PUSH_TOKEN", PIXEL_PUSH_TOKEN).strip()
    if expected_token:
        provided = (x_push_token or "").strip()
        if not provided or not secrets.compare_digest(provided, expected_token):
            raise HTTPException(status_code=401, detail="Invalid or missing push token")

    if (
        payload.ram_used_gb is not None
        and payload.ram_total_gb is not None
        and payload.ram_used_gb > payload.ram_total_gb + 0.5
    ):
        raise HTTPException(
            status_code=422, detail="ram_used_gb cannot exceed ram_total_gb"
        )

    return _save_pixel_telemetry(payload)


# --- CodaPulse Single-Session Relay & Remote Control ---


def _verify_coda_token(x_push_token: Optional[str]) -> None:
    expected = (
        os.getenv("CODA_TOKEN", CODA_TOKEN).strip()
        or os.getenv("PIXEL_PUSH_TOKEN", PIXEL_PUSH_TOKEN).strip()
    )
    if expected:
        provided = (x_push_token or "").strip()
        if not provided or not secrets.compare_digest(provided, expected):
            raise HTTPException(status_code=401, detail="Invalid or missing session token")


def _row_to_coda_session(row: Optional[sqlite3.Row]) -> Dict[str, Any]:
    if not row or not row["active_device_id"]:
        return {
            "active": False,
            "active_device_id": "",
            "active_device_name": "",
            "track_id": None,
            "title": None,
            "artist": None,
            "album": None,
            "artist_id": None,
            "album_id": None,
            "queue_ids": [],
            "queue_ids_json": "[]",
            "position_ms": 0,
            "duration_ms": 0,
            "is_playing": False,
            "volume": 0.85,
            "updated_at": None,
        }

    raw_queue = row["queue_ids_json"] or "[]"
    try:
        parsed_queue = json.loads(raw_queue)
        if not isinstance(parsed_queue, list):
            parsed_queue = []
    except Exception:
        parsed_queue = []

    return {
        "active": True,
        "active_device_id": row["active_device_id"],
        "active_device_name": row["active_device_name"],
        "track_id": row["track_id"],
        "title": row["title"],
        "artist": row["artist"],
        "album": row["album"],
        "artist_id": row["artist_id"],
        "album_id": row["album_id"],
        "queue_ids": [str(x) for x in parsed_queue],
        "queue_ids_json": raw_queue,
        "position_ms": int(row["position_ms"] or 0),
        "duration_ms": int(row["duration_ms"] or 0),
        "is_playing": bool(row["is_playing"]),
        "volume": float(row["volume"] if row["volume"] is not None else 0.85),
        "updated_at": row["updated_at"],
    }


@app.get("/api/coda/session")
async def get_coda_session(
    x_push_token: Optional[str] = Header(default=None, alias="X-Push-Token"),
) -> Dict[str, Any]:
    _verify_coda_token(x_push_token)
    with get_db_connection() as conn:
        row = conn.execute("SELECT * FROM coda_session WHERE id = 1").fetchone()
    return _row_to_coda_session(row)


@app.post("/api/coda/session")
async def update_coda_session(
    payload: CodaSessionUpdate,
    x_push_token: Optional[str] = Header(default=None, alias="X-Push-Token"),
) -> Dict[str, Any]:
    _verify_coda_token(x_push_token)
    now = utc_now_iso()

    with get_db_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute("SELECT * FROM coda_session WHERE id = 1").fetchone()
        prev_device_id = existing["active_device_id"] if existing else ""

        if prev_device_id and prev_device_id != payload.device_id:
            if not payload.claim:
                conn.rollback()
                return {
                    "ok": False,
                    "claimed_by_other": True,
                    "session": _row_to_coda_session(existing),
                }
            # Handoff: queue a pause command for the previously active device
            conn.execute(
                """
                INSERT INTO coda_commands (target_device_id, action, payload_json, created_at)
                VALUES (?, 'pause', '{}', ?)
                """,
                (prev_device_id, now),
            )

        # Preserve existing metadata when claiming without overriding track fields
        track_id = payload.track_id if payload.track_id is not None else (existing["track_id"] if existing else None)
        title = payload.title if payload.title is not None else (existing["title"] if existing else None)
        artist = payload.artist if payload.artist is not None else (existing["artist"] if existing else None)
        album = payload.album if payload.album is not None else (existing["album"] if existing else None)
        artist_id = payload.artist_id if payload.artist_id is not None else (existing["artist_id"] if existing else None)
        album_id = payload.album_id if payload.album_id is not None else (existing["album_id"] if existing else None)
        queue_ids_json = (
            json.dumps(payload.queue_ids[:200])
            if payload.queue_ids is not None
            else (existing["queue_ids_json"] if existing else "[]")
        )
        position_ms = (
            payload.position_ms
            if payload.position_ms is not None
            else (int(existing["position_ms"] or 0) if existing else 0)
        )
        duration_ms = (
            payload.duration_ms
            if payload.duration_ms is not None
            else (int(existing["duration_ms"] or 0) if existing else 0)
        )
        is_playing = (
            int(bool(payload.is_playing))
            if payload.is_playing is not None
            else (int(existing["is_playing"] or 0) if existing else 0)
        )
        volume = (
            round(float(payload.volume), 3)
            if payload.volume is not None
            else (float(existing["volume"]) if (existing and existing["volume"] is not None) else 0.85)
        )

        conn.execute(
            """
            INSERT INTO coda_session (
                id, active_device_id, active_device_name, track_id, title, artist,
                album, artist_id, album_id, queue_ids_json, position_ms,
                duration_ms, is_playing, volume, updated_at
            )
            VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                active_device_id = excluded.active_device_id,
                active_device_name = excluded.active_device_name,
                track_id = excluded.track_id,
                title = excluded.title,
                artist = excluded.artist,
                album = excluded.album,
                artist_id = excluded.artist_id,
                album_id = excluded.album_id,
                queue_ids_json = excluded.queue_ids_json,
                position_ms = excluded.position_ms,
                duration_ms = excluded.duration_ms,
                is_playing = excluded.is_playing,
                volume = excluded.volume,
                updated_at = excluded.updated_at
            """,
            (
                payload.device_id,
                payload.device_name,
                track_id,
                title,
                artist,
                album,
                artist_id,
                album_id,
                queue_ids_json,
                position_ms,
                duration_ms,
                is_playing,
                volume,
                now,
            ),
        )
        updated = conn.execute("SELECT * FROM coda_session WHERE id = 1").fetchone()
        conn.commit()

    return {
        "ok": True,
        "claimed_by_other": False,
        "session": _row_to_coda_session(updated),
    }


@app.post("/api/coda/command")
async def enqueue_coda_command(
    payload: CodaCommandCreate,
    x_push_token: Optional[str] = Header(default=None, alias="X-Push-Token"),
) -> Dict[str, Any]:
    _verify_coda_token(x_push_token)
    now = utc_now_iso()
    payload_dict = payload.payload if isinstance(payload.payload, dict) else {}
    payload_json = json.dumps(payload_dict)

    with get_db_connection() as conn:
        target = (payload.target_device_id or "").strip()
        if not target:
            row = conn.execute("SELECT active_device_id FROM coda_session WHERE id = 1").fetchone()
            target = (row["active_device_id"] or "").strip() if row else ""
        if not target:
            raise HTTPException(status_code=409, detail="No active CodaPulse device")

        cursor = conn.execute(
            """
            INSERT INTO coda_commands (target_device_id, action, payload_json, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (target, payload.action, payload_json, now),
        )
        cmd_id = cursor.lastrowid

    return {
        "ok": True,
        "id": cmd_id,
        "target_device_id": target,
        "action": payload.action,
        "payload": payload_dict,
        "created_at": now,
    }


@app.get("/api/coda/commands")
async def poll_coda_commands(
    device_id: str = Query(..., min_length=1, max_length=128),
    x_push_token: Optional[str] = Header(default=None, alias="X-Push-Token"),
) -> Dict[str, Any]:
    _verify_coda_token(x_push_token)
    cleaned_id = device_id.strip()
    if not cleaned_id:
        raise HTTPException(status_code=400, detail="device_id is required")

    commands: List[Dict[str, Any]] = []
    with get_db_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            """
            SELECT id, target_device_id, action, payload_json, created_at
            FROM coda_commands
            WHERE target_device_id = ?
            ORDER BY id ASC
            """,
            (cleaned_id,),
        ).fetchall()
        if rows:
            ids = [int(r["id"]) for r in rows]
            placeholders = ",".join("?" for _ in ids)
            conn.execute(f"DELETE FROM coda_commands WHERE id IN ({placeholders})", ids)
        conn.commit()

    for r in rows:
        raw_payload = r["payload_json"] or "{}"
        try:
            parsed_payload = json.loads(raw_payload)
            if not isinstance(parsed_payload, dict):
                parsed_payload = {}
        except Exception:
            parsed_payload = {}
        commands.append(
            {
                "id": int(r["id"]),
                "target_device_id": r["target_device_id"],
                "action": r["action"],
                "payload": parsed_payload,
                "payload_json": raw_payload,
                "created_at": r["created_at"],
            }
        )

    return {"device_id": cleaned_id, "commands": commands}


# --- Xbox Series X (OpenXBL) ---


@app.get("/api/xbox/summary")
async def get_xbox_summary(refresh: bool = Query(default=False)) -> Dict[str, Any]:
    api_key = os.getenv("OPENXBL_API_KEY", OPENXBL_API_KEY).strip()
    if not api_key:
        return {
            "configured": False,
            "online": False,
            "presence_state": "Unconfigured",
            "gamertag": None,
            "gamerscore": None,
            "avatar_url": None,
            "current_game": None,
            "recent_games": [],
            "cached": False,
            "stale": False,
            "fetched_at": None,
            "error": "Set OPENXBL_API_KEY in .env to enable Xbox tracking.",
        }

    account_res, presence_res, titles_res = await asyncio.gather(
        _get_openxbl_cached("account", "account", XBOX_ACCOUNT_TTL, force_refresh=refresh),
        _get_openxbl_cached("presence", "presence", XBOX_PRESENCE_TTL, force_refresh=refresh),
        _get_openxbl_cached("titles", "achievements", XBOX_TITLES_TTL, force_refresh=refresh),
    )

    account = _parse_xbox_account(account_res["data"])
    presence = _parse_xbox_presence(presence_res["data"])
    recent_games = _parse_xbox_titles(titles_res["data"], limit=10)

    current_game: Optional[Dict[str, Any]] = None
    is_playing_now = False

    if presence.get("active_title_id"):
        for g in recent_games:
            if g["title_id"] == presence["active_title_id"]:
                current_game = dict(g)
                is_playing_now = True
                break
        if current_game is None and presence.get("active_title_name"):
            current_game = {
                "title_id": presence["active_title_id"],
                "name": presence["active_title_name"],
                "cover_url": None,
                "current_gamerscore": 0,
                "total_gamerscore": 0,
                "current_achievements": 0,
                "total_achievements": 0,
                "completion_percent": 0,
                "devices": [],
            }
            is_playing_now = True

    if current_game is None and recent_games:
        current_game = dict(recent_games[0])

    if current_game and current_game.get("title_id"):
        stats_res = await _get_openxbl_cached(
            f"stats:{current_game['title_id']}",
            f"achievements/stats/{current_game['title_id']}",
            XBOX_ACHIEVEMENTS_TTL,
            force_refresh=refresh,
        )
        playtime_min = _parse_xbox_playtime(stats_res["data"])
        current_game["playtime_minutes"] = playtime_min
        current_game["playtime_display"] = _format_playtime_minutes(playtime_min)
        current_game["is_playing_now"] = is_playing_now

    errors = [
        res["error"]
        for res in (account_res, presence_res, titles_res)
        if res.get("error")
    ]
    any_stale = any(res.get("stale") for res in (account_res, presence_res, titles_res))
    all_cached = all(res.get("cached") for res in (account_res, presence_res, titles_res))
    fetched_at = (
        titles_res.get("fetched_at")
        or presence_res.get("fetched_at")
        or account_res.get("fetched_at")
    )

    return {
        "configured": True,
        "online": bool(presence.get("online")),
        "presence_state": presence.get("presence_state") or "Offline",
        "gamertag": account.get("gamertag"),
        "gamerscore": account.get("gamerscore"),
        "avatar_url": account.get("avatar_url"),
        "current_game": current_game,
        "recent_games": recent_games,
        "cached": all_cached,
        "stale": any_stale,
        "fetched_at": fetched_at,
        "error": errors[0] if errors else None,
    }


@app.get("/api/xbox/achievements/{title_id}")
async def get_xbox_achievements(
    title_id: str,
    refresh: bool = Query(default=False),
) -> Dict[str, Any]:
    cleaned_id = title_id.strip()
    if not cleaned_id.isdigit():
        raise HTTPException(status_code=400, detail="Invalid Xbox title ID")

    api_key = os.getenv("OPENXBL_API_KEY", OPENXBL_API_KEY).strip()
    if not api_key:
        return {
            "configured": False,
            "title_id": cleaned_id,
            "achievements": [],
            "counts": {"in_progress": 0, "locked": 0, "unlocked": 0, "total": 0, "rare": 0},
            "playtime_minutes": None,
            "playtime_display": None,
            "cached": False,
            "stale": False,
            "fetched_at": None,
            "error": "OPENXBL_API_KEY not configured",
        }

    ach_res, stats_res = await asyncio.gather(
        _get_openxbl_cached(
            f"ach:{cleaned_id}",
            f"achievements/title/{cleaned_id}",
            XBOX_ACHIEVEMENTS_TTL,
            force_refresh=refresh,
        ),
        _get_openxbl_cached(
            f"stats:{cleaned_id}",
            f"achievements/stats/{cleaned_id}",
            XBOX_ACHIEVEMENTS_TTL,
            force_refresh=refresh,
        ),
    )

    achievements = _parse_xbox_achievements(ach_res["data"])
    playtime_min = _parse_xbox_playtime(stats_res["data"])

    in_progress_count = sum(1 for a in achievements if a["state"] == "in_progress")
    locked_count = sum(1 for a in achievements if a["state"] == "locked")
    unlocked_count = sum(1 for a in achievements if a["state"] == "unlocked")
    rare_count = sum(1 for a in achievements if a["is_rare"])
    current_gs = sum(a["gamerscore"] for a in achievements if a["state"] == "unlocked")
    total_gs = sum(a["gamerscore"] for a in achievements)
    completion_pct = round((current_gs / total_gs) * 100) if total_gs > 0 else 0

    return {
        "configured": True,
        "title_id": cleaned_id,
        "achievements": achievements,
        "counts": {
            "in_progress": in_progress_count,
            "locked": locked_count,
            "unlocked": unlocked_count,
            "total": len(achievements),
            "rare": rare_count,
        },
        "current_gamerscore": current_gs,
        "total_gamerscore": total_gs,
        "completion_percent": completion_pct,
        "playtime_minutes": playtime_min,
        "playtime_display": _format_playtime_minutes(playtime_min),
        "cached": bool(ach_res.get("cached")),
        "stale": bool(ach_res.get("stale")),
        "fetched_at": ach_res.get("fetched_at"),
        "error": ach_res.get("error"),
    }


# --- Command Drops ---


@app.get("/api/drops")
async def list_drops(
    tag: Optional[str] = Query(default=None, max_length=48),
    q: Optional[str] = Query(default=None, max_length=120),
) -> List[Dict[str, Any]]:
    clauses: List[str] = []
    params: List[Any] = []

    if tag:
        clauses.append("tag = ?")
        params.append(tag.strip().lower())
    if q:
        clauses.append("(text LIKE ? OR tag LIKE ?)")
        like = f"%{q.strip()}%"
        params.extend([like, like])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"""
        SELECT id, text, tag, pinned, created_at
        FROM drops
        {where_sql}
        ORDER BY pinned DESC, created_at DESC, id DESC
    """
    with get_db_connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_row_to_drop(row) for row in rows]


@app.post("/api/drops", status_code=201)
async def create_drop(payload: DropCreate) -> Dict[str, Any]:
    created_at = utc_now_iso()
    with get_db_connection() as conn:
        cursor = conn.execute(
            "INSERT INTO drops (text, tag, pinned, created_at) VALUES (?, ?, ?, ?)",
            (payload.text, payload.tag, int(payload.pinned), created_at),
        )
        row = conn.execute(
            "SELECT id, text, tag, pinned, created_at FROM drops WHERE id = ?",
            (cursor.lastrowid,),
        ).fetchone()
    return _row_to_drop(row)


@app.patch("/api/drops/{drop_id}")
async def update_drop(drop_id: int, payload: DropUpdate) -> Dict[str, Any]:
    updates: List[str] = []
    params: List[Any] = []

    if payload.text is not None:
        updates.append("text = ?")
        params.append(payload.text)
    if payload.tag is not None:
        updates.append("tag = ?")
        params.append(payload.tag)
    if payload.pinned is not None:
        updates.append("pinned = ?")
        params.append(int(payload.pinned))

    with get_db_connection() as conn:
        existing = conn.execute(
            "SELECT id, text, tag, pinned, created_at FROM drops WHERE id = ?",
            (drop_id,),
        ).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Drop not found")

        if updates:
            params.append(drop_id)
            conn.execute(
                f"UPDATE drops SET {', '.join(updates)} WHERE id = ?",
                params,
            )

        updated = conn.execute(
            "SELECT id, text, tag, pinned, created_at FROM drops WHERE id = ?",
            (drop_id,),
        ).fetchone()
    return _row_to_drop(updated)


@app.delete("/api/drops/{drop_id}")
async def delete_drop(drop_id: int) -> Dict[str, Any]:
    with get_db_connection() as conn:
        cursor = conn.execute("DELETE FROM drops WHERE id = ?", (drop_id,))
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="Drop not found")
    return {"deleted": True, "id": drop_id}


# --- Quick Launch Links ---


@app.get("/api/links")
async def list_links() -> List[Dict[str, Any]]:
    with get_db_connection() as conn:
        rows = conn.execute(
            "SELECT id, title, url, category, sort_order FROM links ORDER BY sort_order ASC, id ASC"
        ).fetchall()
    return [_row_to_link(row) for row in rows]


@app.post("/api/links", status_code=201)
async def create_link(payload: LinkCreate) -> Dict[str, Any]:
    with get_db_connection() as conn:
        sort_order = payload.sort_order
        if sort_order is None:
            max_row = conn.execute(
                "SELECT COALESCE(MAX(sort_order), 0) AS max_order FROM links"
            ).fetchone()
            sort_order = int(max_row["max_order"]) + 1

        cursor = conn.execute(
            "INSERT INTO links (title, url, category, sort_order) VALUES (?, ?, ?, ?)",
            (payload.title, payload.url, payload.category, sort_order),
        )
        row = conn.execute(
            "SELECT id, title, url, category, sort_order FROM links WHERE id = ?",
            (cursor.lastrowid,),
        ).fetchone()
    return _row_to_link(row)


@app.put("/api/links/reorder")
async def reorder_links(payload: LinkReorder) -> List[Dict[str, Any]]:
    with get_db_connection() as conn:
        existing_rows = conn.execute(
            "SELECT id FROM links ORDER BY sort_order ASC, id ASC"
        ).fetchall()
        existing_ids = [row["id"] for row in existing_rows]
        existing_set = set(existing_ids)

        unknown_ids = [link_id for link_id in payload.ids if link_id not in existing_set]
        if unknown_ids:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown link ID(s): {', '.join(str(i) for i in unknown_ids)}",
            )

        # Preserve any concurrently added links not in the submitted list at the end
        provided_set = set(payload.ids)
        final_order = list(payload.ids) + [
            link_id for link_id in existing_ids if link_id not in provided_set
        ]

        conn.executemany(
            "UPDATE links SET sort_order = ? WHERE id = ?",
            [(index, link_id) for index, link_id in enumerate(final_order, start=1)],
        )

        rows = conn.execute(
            "SELECT id, title, url, category, sort_order FROM links ORDER BY sort_order ASC, id ASC"
        ).fetchall()
    return [_row_to_link(row) for row in rows]


@app.delete("/api/links/{link_id}")
async def delete_link(link_id: int) -> Dict[str, Any]:
    with get_db_connection() as conn:
        cursor = conn.execute("DELETE FROM links WHERE id = ?", (link_id,))
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="Link not found")
    return {"deleted": True, "id": link_id}


# ---------------------------------------------------------------------------
# Static PWA Routes
# ---------------------------------------------------------------------------


@app.get("/", include_in_schema=False)
async def serve_index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html", media_type="text/html; charset=utf-8")


@app.get("/manifest.json", include_in_schema=False)
async def serve_manifest() -> FileResponse:
    return FileResponse(
        STATIC_DIR / "manifest.json",
        media_type="application/manifest+json; charset=utf-8",
    )


@app.get("/sw.js", include_in_schema=False)
async def serve_sw() -> FileResponse:
    return FileResponse(
        STATIC_DIR / "sw.js",
        media_type="application/javascript; charset=utf-8",
        headers={
            "Cache-Control": "no-cache",
            "Service-Worker-Allowed": "/",
        },
    )


@app.get("/icon.svg", include_in_schema=False)
async def serve_icon() -> FileResponse:
    return FileResponse(STATIC_DIR / "icon.svg", media_type="image/svg+xml")


@app.get("/styles.css", include_in_schema=False)
async def serve_styles() -> FileResponse:
    return FileResponse(STATIC_DIR / "styles.css", media_type="text/css; charset=utf-8")


@app.get("/app.js", include_in_schema=False)
async def serve_app_js() -> FileResponse:
    return FileResponse(
        STATIC_DIR / "app.js",
        media_type="application/javascript; charset=utf-8",
    )


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host=HOST, port=PORT, reload=False)
