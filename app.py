"""Terminal Hub — Personal cross-device fleet monitor, command drop, and quick-launch PWA."""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import asyncio
import math
import os
from pathlib import Path
import sqlite3
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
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
DB_PATH_RAW = os.getenv("DB_PATH", "data/terminal_hub.db").strip()
DB_PATH = Path(DB_PATH_RAW) if Path(DB_PATH_RAW).is_absolute() else (BASE_DIR / DB_PATH_RAW)

AGENT_TIMEOUT_SECONDS = 2.5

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
        hostname = payload.get("hostname") or payload.get("host") or sys_info.get("hostname") or label

        base_result.update(
            {
                "online": True,
                "hostname": str(hostname),
                "os": str(os_name) if os_name is not None else None,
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


# ---------------------------------------------------------------------------
# FastAPI Application
# ---------------------------------------------------------------------------


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="Terminal Hub",
    version="1.0.0",
    lifespan=lifespan,
)


@app.get("/api/health")
async def health() -> Dict[str, str]:
    return {"status": "ok", "timestamp": utc_now_iso()}


@app.get("/api/fleet")
async def get_fleet() -> Dict[str, Any]:
    timeout = httpx.Timeout(AGENT_TIMEOUT_SECONDS, connect=AGENT_TIMEOUT_SECONDS)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        mac_host, surface_host = await asyncio.gather(
            _poll_agent(client, "mac", "Mac mini M4", "macos", MAC_AGENT_URL),
            _poll_agent(client, "surface", "Surface Pro 11", "windows", SURFACE_AGENT_URL),
        )
    return {
        "checked_at": utc_now_iso(),
        "hosts": [mac_host, surface_host],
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
