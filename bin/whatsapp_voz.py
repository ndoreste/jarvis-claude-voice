"""[Nau] 27/11/2026: WhatsApp al momento para Jarvis («mándale un WhatsApp a Luis: …»).

Habla directamente con el servidor de WhatsApp de Nau (whatsapp-mcp-ts, MCP por HTTP en
127.0.0.1:8766), sin tarea de Claude Code: buscar y enviar tarda <1 s.
El destinatario sale primero de la nota de contactos de la bóveda (contactos_whatsapp en
data/usuario.toml: cómo lo dice Nau, variantes de la voz y su chat) y, si no está, de los
contactos de WhatsApp. Si hay varios parecidos, pregunta a cuál en vez de adivinar.
El envío lo confirma siempre Nau por voz (diario_acciones.set_pending).
Solo biblioteca estándar.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from pathlib import Path

from acciones_pc import SpeakError, _plain, _similarity

MCP_URL = "http://127.0.0.1:8766/mcp"
TIMEOUT_S = 15
NAME_MATCH = 0.8
COUNTRY_CODE = "34"  # números de 9 cifras de la nota (España)
_ids = [0]


def _call(tool: str, arguments: dict) -> str:
    """Llama a una herramienta del MCP de WhatsApp y devuelve su texto."""
    _ids[0] += 1
    body = {"jsonrpc": "2.0", "id": _ids[0], "method": "tools/call",
            "params": {"name": tool, "arguments": arguments}}
    request = urllib.request.Request(MCP_URL, data=json.dumps(body).encode(), method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as resp:
            raw = resp.read().decode()
    except (urllib.error.URLError, OSError) as exc:
        raise SpeakError("WhatsApp no está conectado en el ordenador ahora mismo.") from exc
    if raw.lstrip().startswith("event:") or "\ndata:" in raw or raw.startswith("data:"):
        raw = next((line[5:] for line in raw.splitlines() if line.startswith("data:")), "{}")
    reply = json.loads(raw)
    result = reply.get("result") or {}
    text = "".join(c.get("text", "") for c in result.get("content", []))
    if result.get("isError") or "error" in reply:
        raise SpeakError(f"WhatsApp no ha podido: {text or reply.get('error')}"[:200])
    return text


def _note_contacts() -> list[tuple[list[str], str, str]]:
    """(cómo lo dice Nau y variantes, nombre en WhatsApp, chat) de la nota de la bóveda."""
    try:
        from ajustes import CONTACTOS_WHATSAPP

        text = Path(CONTACTOS_WHATSAPP).read_text(encoding="utf-8") if CONTACTOS_WHATSAPP else ""
    except (ImportError, OSError):
        return []
    contacts = []
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 3 or not cells[0] or set(cells[0]) <= set("-: ") or cells[0].startswith("Cómo"):
            continue
        said = [s.strip() for s in cells[0].split(",") if s.strip()]
        chat = next(iter(re.findall(r"`([^`]+@(?:lid|s\.whatsapp\.net|g\.us))`", line)), "")
        if not chat:
            digits = re.sub(r"\D", "", cells[2])
            if len(digits) == 9:
                digits = COUNTRY_CODE + digits
            chat = f"{digits}@s.whatsapp.net" if len(digits) >= 10 else ""
        if said and chat:
            contacts.append((said + [cells[1]], cells[1] or said[0], chat))
    return contacts


def resolve(name: str) -> tuple[str, str]:
    """(nombre para decir, chat de WhatsApp) de a quién mandar. SpeakError si no está claro."""
    name = name.strip().strip("«»\"'")
    if not name:
        raise SpeakError("¿A quién se lo mando, señor?")
    best = max(((max(_similarity(name, s) for s in said), shown, chat)
                for said, shown, chat in _note_contacts()), default=(0.0, "", ""))
    if best[0] >= NAME_MATCH:
        return best[1], best[2]
    try:
        found = json.loads(_call("search_contacts", {"query": name}) or "[]")
    except ValueError:
        found = []
    if not found and " " in name:  # «Luis García» → prueba con el nombre de pila
        found = json.loads(_call("search_contacts", {"query": name.split()[0]}) or "[]")
    scored = sorted(((_similarity(name, c.get("name", "")), c) for c in found),
                    key=lambda t: t[0], reverse=True)
    if not scored or scored[0][0] < 0.5:
        raise SpeakError(f"No tengo a «{name}» en WhatsApp.")
    top = scored[0][0]
    names = sorted({_plain(c.get("name", "")): c.get("name", "") for s, c in scored if s >= top - 0.05}.values())
    if len(names) > 1:
        raise SpeakError(f"Tengo a varios: {', '.join(names[:4])}. ¿A cuál?")
    same = [c for s, c in scored if s >= top - 0.05]
    chat = next((c["jid"] for c in same if c["jid"].endswith("@s.whatsapp.net")), same[0]["jid"])
    return names[0], chat


READ_COUNT = 3
READ_MAX_CHARS = 160  # de cada mensaje, lo que se lee en voz alta


def _ago(stamp: str) -> str:
    """'2026-11-28T15:00:00.000Z' → «hace 20 minutos», «ayer a las 18:30»…"""
    from datetime import datetime, timezone

    try:
        moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return ""
    seconds = (datetime.now(timezone.utc) - moment).total_seconds()
    local = moment.astimezone()
    if seconds < 90:
        return "hace un momento"
    if seconds < 3600:
        return f"hace {round(seconds / 60)} minutos"
    if seconds < 6 * 3600:
        hours = round(seconds / 3600)
        return "hace una hora" if hours == 1 else f"hace {hours} horas"
    days = (datetime.now().astimezone().date() - local.date()).days
    if days == 0:
        return f"hoy a las {local:%H:%M}"
    if days == 1:
        return f"ayer a las {local:%H:%M}"
    return f"el {local.day}/{local.month} a las {local:%H:%M}"


def _clip(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= READ_MAX_CHARS else text[:READ_MAX_CHARS].rsplit(" ", 1)[0] + "…"


def read(name: str, count: int = READ_COUNT) -> str:
    """[Nau] 28/11/2026: «¿qué me ha dicho Luis?» al momento (antes, tareas de 11–40 s).
    Los últimos mensajes de ese chat, del más antiguo al más nuevo, para decirlos en voz alta."""
    who, chat = resolve(name)
    raw = _call("list_messages", {"chat_jid": chat, "limit": max(1, min(count, 10))})
    try:
        messages = json.loads(raw) if raw.lstrip().startswith("[") else []
    except ValueError:
        messages = []
    if not messages:  # el servidor no tiene el historial de ese chat: queda el último mensaje
        try:
            chats = json.loads(_call("list_chats", {"query": chat, "limit": 1}) or "[]")
        except ValueError:
            chats = []
        last = chats[0] if chats else {}
        if not last.get("last_message_preview"):
            return f"No tengo mensajes de {who}."
        sender = "Tú le dijiste" if last.get("last_is_from_me") else f"{who} te dijo"
        return f"{sender} {_ago(last.get('last_message_time', ''))}: «{_clip(last['last_message_preview'])}»."
    lines = []
    for message in reversed(messages):
        shown = str(message.get("sender_display") or "")
        # en un chat suelto el remitente es él; en un grupo, su nombre (un número no se dice)
        if not chat.endswith("@g.us"):
            shown = who
        elif not shown or re.fullmatch(r"[\d+ ]+", shown):
            shown = "Alguien"
        sender = "Tú" if message.get("is_from_me") else shown
        lines.append(f"{sender}, {_ago(message.get('timestamp', ''))}: «{_clip(message.get('content', ''))}»")
    return f"Lo último con {who}. " + ". ".join(lines) + "."


def send(chat: str, text: str) -> None:
    if not text.strip():
        raise SpeakError("¿Qué le digo?")
    _call("send_message", {"recipient": chat, "message": text.replace("\\n", "\n")})


SEND_FILE_TIMEOUT_S = 120  # un vídeo de 50 MB tarda en subir


def send_file(chat: str, path: Path, caption: str = "") -> None:
    """[Nau] 01/12/2026: manda un archivo (vídeo, foto, audio o documento) por la herramienta
    send_file del servidor de WhatsApp. Fotos y vídeos van como multimedia; el resto, documento."""
    global TIMEOUT_S
    arguments = {"recipient": chat, "path": str(path)}
    if caption.strip():
        arguments["caption"] = caption.replace("\\n", "\n")
    previous, TIMEOUT_S = TIMEOUT_S, SEND_FILE_TIMEOUT_S
    try:
        _call("send_file", arguments)
    finally:
        TIMEOUT_S = previous
