from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse

app = FastAPI(title="Maid Dashboard")

TURSO_URL = (os.getenv("TURSO_DATABASE_URL") or "").replace("libsql://", "https://").rstrip("/")
TURSO_TOKEN = os.getenv("TURSO_AUTH_TOKEN") or ""
SECRET_KEY = os.getenv("SERVER_SECRET_KEY") or ""


async def _turso_exec(sql: str, args: List[Dict[str, Any]] = []) -> Optional[Dict[str, Any]]:
    if not TURSO_URL or not TURSO_TOKEN:
        return None
    payload = {
        "requests": [
            {"type": "execute", "stmt": {"sql": sql, "args": args}},
            {"type": "close"},
        ]
    }
    async with httpx.AsyncClient(timeout=8.0) as client:
        resp = await client.post(
            f"{TURSO_URL}/v2/pipeline",
            headers={"Authorization": f"Bearer {TURSO_TOKEN}", "Content-Type": "application/json"},
            json=payload,
        )
    return resp.json() if resp.status_code == 200 else None


async def _load_memory() -> Dict[str, Any]:
    res = await _turso_exec("SELECT data FROM maid_memory WHERE id = 1")
    try:
        rows = res["results"][0]["response"]["result"]["rows"]
        cell = rows[0][0]
        raw = cell.get("value") if isinstance(cell, dict) else cell
        return json.loads(raw) if raw else {}
    except Exception:
        return {}


async def _save_memory(data: Dict[str, Any]) -> bool:
    await _turso_exec("CREATE TABLE IF NOT EXISTS maid_memory (id INTEGER PRIMARY KEY, data TEXT)")
    json_str = json.dumps(data, ensure_ascii=False)
    res = await _turso_exec(
        "INSERT OR REPLACE INTO maid_memory (id, data) VALUES (1, ?)",
        [{"type": "text", "value": json_str}],
    )
    return res is not None


def _check_key(key: Optional[str]) -> bool:
    return bool(SECRET_KEY and key == SECRET_KEY)


@app.get("/dashboard/check")
async def check(key: Optional[str] = None) -> Dict[str, Any]:
    if _check_key(key):
        return {"ok": True}
    raise HTTPException(status_code=401, detail="Неверный пароль")


@app.get("/memory")
async def get_memory(key: Optional[str] = None) -> Dict[str, Any]:
    if not _check_key(key):
        raise HTTPException(status_code=401, detail="Неверный пароль")
    return await _load_memory()


@app.get("/", response_class=HTMLResponse)
@app.get("/dashboard", response_class=HTMLResponse)
async def dashboard() -> str:
    html_path = os.path.join(os.path.dirname(__file__), "dashboard.html")
    with open(html_path, "r", encoding="utf-8") as f:
        html = f.read()

    mem = await _load_memory()
    config = mem.get("config", {})
    profile = mem.get("user_profile", {})
    blocked = profile.get("blocked_apps", [])
    blocked_str = ", ".join(blocked) if isinstance(blocked, list) else str(blocked)

    replacements = {
        "{{gemini_api_key}}": config.get("gemini_api_keys") or config.get("gemini_api_key", ""),
        "{{server_secret_key}}": SECRET_KEY,
        "{{tg_api_id}}": config.get("tg_api_id", ""),
        "{{tg_api_hash}}": config.get("tg_api_hash", ""),
        "{{tg_session_string}}": config.get("tg_session_string", ""),
        "{{email_imap_host}}": config.get("email_imap_host", "https://gmail.com"),
        "{{email_smtp_host}}": config.get("email_smtp_host", "https://gmail.com"),
        "{{email_user}}": config.get("email_user", ""),
        "{{email_app_password}}": config.get("email_app_password", ""),
        "{{persona_prompt}}": mem.get("persona") or config.get("persona_prompt", ""),
        "{{blocked_apps}}": blocked_str,
        "{{tg_accounts_json}}": json.dumps(config.get("tg_accounts", []), ensure_ascii=False),
        "{{tg_digest_interval}}": str(config.get("tg_digest_interval_minutes", "20")),
        "{{google_calendar_ics_url}}": config.get("google_calendar_ics_url", ""),
        "{{contacts_json}}": json.dumps(mem.get("contacts", {}), ensure_ascii=False),
        "{{notes_json}}": json.dumps(mem.get("notes", []), ensure_ascii=False),
    }
    for k, v in replacements.items():
        html = html.replace(k, v or "")
    return html


@app.post("/dashboard/save")
async def save(request: Request) -> Dict[str, Any]:
    body = await request.json()
    if not _check_key(body.get("key")):
        raise HTTPException(status_code=401, detail="Неверный пароль")

    mem = await _load_memory()
    config = mem.get("config", {})

    for field in [
        "gemini_api_key", "server_secret_key", "email_imap_host",
        "email_smtp_host", "email_user", "email_app_password",
        "persona_prompt", "blocked_apps", "tg_digest_interval_minutes",
        "google_calendar_ics_url", "tg_accounts",
    ]:
        if body.get(field) is not None and body.get(field) != "":
            config[field] = body[field]
            if field == "gemini_api_key":
                config["gemini_api_keys"] = body[field]

    if "persona_prompt" in config:
        mem["persona"] = config["persona_prompt"]

    if "blocked_apps" in config:
        profile = mem.get("user_profile", {})
        profile["blocked_apps"] = [b.strip() for b in config["blocked_apps"].split(",") if b.strip()]
        mem["user_profile"] = profile

    mem["config"] = config
    ok = await _save_memory(mem)
    return {"ok": ok}
