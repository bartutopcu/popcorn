import os
import re
import sys
import json
import time
import atexit
import shutil
import tarfile
import platform
import urllib.request
import secrets
import subprocess
import threading
import webbrowser

import uvicorn
from fastapi import FastAPI, WebSocket
from fastapi.responses import HTMLResponse, JSONResponse

app = FastAPI()
PORT = 3000
MAX_HISTORY = 200
PUBLIC_URL = ""  # cloudflared linki hazır olunca dolar


def get_resource_path(relative_path):
    if hasattr(sys, "_MEIPASS"):
        return os.path.join(sys._MEIPASS, relative_path)
    return os.path.join(os.path.abspath("."), relative_path)


ROOM: dict = {}


def reset_room():
    ROOM.clear()
    ROOM.update({
        "clients": {},  # websocket -> kullanıcı adı
        "cids": {},     # websocket -> tarayıcı kimliği
        "host": None,
        "history": [],
        "muted": set(),
        "deaf": set(),
        "cam": set(),
        "screen": set(),
    })


reset_room()


def owner_of(r: dict):
    names = list(r["clients"].values())
    if r["host"] in names:
        return r["host"]
    return names[0] if names else None


def is_local_host(ws: WebSocket) -> bool:
    host = ws.client.host if ws.client else ""
    if host not in ("127.0.0.1", "::1", "localhost"):
        return False
    return not any(h in ws.headers for h in ("cf-connecting-ip", "cf-ray", "x-forwarded-for", "cf-visitor"))


def snapshot(r: dict) -> dict:
    return {
        "owner": owner_of(r),
        "users": list(r["clients"].values()),
        "muted": sorted(r["muted"]),
        "deaf": sorted(r["deaf"]),
        "cam": sorted(r["cam"]),
        "screen": sorted(r["screen"]),
    }


async def send(ws: WebSocket, payload: dict):
    try:
        await ws.send_text(json.dumps(payload))
    except Exception:
        pass


async def broadcast(r: dict, payload: dict, exclude: WebSocket = None):
    for ws in list(r["clients"].keys()):
        if ws is not exclude:
            await send(ws, payload)


async def broadcast_state(r: dict):
    await broadcast(r, {"event": "state", **snapshot(r)})


def ws_of(r: dict, name: str):
    for ws, n in r["clients"].items():
        if n == name:
            return ws
    return None


def add_message(r: dict, sender: str, text: str, system: bool = False) -> dict:
    msg = {
        "id": secrets.token_hex(4),
        "sender": sender,
        "text": text,
        "system": system,
        "ts": int(time.time() * 1000),
    }
    r["history"].append(msg)
    del r["history"][:-MAX_HISTORY]
    return msg


async def system_message(r: dict, text: str):
    await broadcast(r, {"event": "chat_message", **add_message(r, "", text, system=True)})


def forget_user(r: dict, name: str):
    for key in ("muted", "deaf", "cam", "screen"):
        r[key].discard(name)


async def leave_room(ws: WebSocket, name: str):
    r = ROOM
    if ws not in r["clients"]:
        return
    r["clients"].pop(ws, None)
    r["cids"].pop(ws, None)
    forget_user(r, name)
    if r["host"] == name:
        r["host"] = None
    if not r["clients"]:
        reset_room()
        return
    await system_message(r, f"{name} salondan ayrıldı.")
    await broadcast_state(r)


@app.get("/")
async def get_index():
    html_path = get_resource_path(os.path.join("public", "index.html"))
    with open(html_path, "r", encoding="utf-8") as f:
        return HTMLResponse(content=f.read())


@app.get("/api/info")
async def info():
    return JSONResponse({"publicUrl": PUBLIC_URL}, headers={"Cache-Control": "no-store"})


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    user = None
    r = ROOM
    last_chat_ts = 0.0
    last_type_ts = 0.0

    try:
        while True:
            try:
                data = json.loads(await websocket.receive_text())
            except json.JSONDecodeError:
                continue
            if not isinstance(data, dict):
                continue
            event = data.get("event")

            if event == "join_room":
                if user:
                    continue
                name = str(data.get("username", "")).strip()[:20]
                cid = str(data.get("cid", ""))[:64]
                if not name:
                    await send(websocket, {"event": "error_msg", "msg": "Kullanıcı adı zorunlu."})
                    continue

                dup = ws_of(r, name)
                if dup is not None:
                    if cid and r["cids"].get(dup) == cid:
                        r["clients"].pop(dup, None)
                        r["cids"].pop(dup, None)
                        forget_user(r, name)
                        await send(dup, {"event": "replaced"})
                        try:
                            await dup.close()
                        except Exception:
                            pass
                    else:
                        await send(websocket, {"event": "error_msg", "msg": "Bu kullanıcı adı salonda zaten var."})
                        continue

                user = name
                r["clients"][websocket] = name
                r["cids"][websocket] = cid
                if is_local_host(websocket):
                    r["host"] = name

                await send(websocket, {"event": "room_joined", "you": name, "history": r["history"], **snapshot(r)})
                await system_message(r, f"{name} salona katıldı 🍿")
                await broadcast_state(r)
                continue

            if not user:
                continue

            now = time.monotonic()

            if event == "chat":
                if now - last_chat_ts < 0.25:
                    continue
                last_chat_ts = now
                text = str(data.get("text", "")).strip()[:2000]
                if text:
                    await broadcast(r, {"event": "chat_message", **add_message(r, user, text)})

            elif event == "chat_delete":
                mid = data.get("id")
                for m in r["history"]:
                    if m["id"] == mid and not m["system"] and (m["sender"] == user or owner_of(r) == user):
                        r["history"].remove(m)
                        await broadcast(r, {"event": "chat_deleted", "id": mid})
                        break

            elif event == "typing":
                if now - last_type_ts < 2.0:
                    continue
                last_type_ts = now
                await broadcast(r, {"event": "typing", "user": user}, exclude=websocket)

            elif event == "media_status":
                key = {"mic": "muted", "deaf": "deaf", "cam": "cam", "screen": "screen"}.get(data.get("mediaType"))
                if key:
                    active = bool(data.get("active"))
                    if key == "muted":
                        active = not active
                    (r[key].add if active else r[key].discard)(user)
                    await broadcast_state(r)

            elif event == "speaking":
                await broadcast(r, {"event": "speaking", "user": user, "speaking": bool(data.get("speaking"))},
                                exclude=websocket)

            elif event == "kick" and owner_of(r) == user:
                target = ws_of(r, data.get("user"))
                if target and target is not websocket:
                    await send(target, {"event": "kicked"})
                    try:
                        await target.close()
                    except Exception:
                        pass

            elif event in ("rtc_offer", "rtc_answer", "rtc_ice", "rtc_request"):
                target = ws_of(r, data.get("target"))
                if target:
                    await send(target, {**data, "sender": user})

    except Exception:
        pass
    finally:
        if user:
            await leave_room(websocket, user)


CF_BASE = "https://github.com/cloudflare/cloudflared/releases/latest/download/"


def cf_name():
    return "cloudflared.exe" if os.name == "nt" else "cloudflared"


def data_dirs():
    base = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else os.path.dirname(os.path.abspath(__file__))
    return [base, os.path.join(os.path.expanduser("~"), ".popcorn")]


def find_cloudflared():
    name = cf_name()
    candidates = [get_resource_path(name)] + [os.path.join(d, name) for d in data_dirs()]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return shutil.which("cloudflared")


def cf_asset():
    m = platform.machine().lower()
    arm = m in ("arm64", "aarch64")
    x86_64 = m in ("amd64", "x86_64", "x64")
    if os.name == "nt":
        return "cloudflared-windows-amd64.exe" if (x86_64 or arm) else "cloudflared-windows-386.exe"
    if sys.platform == "darwin":
        return "cloudflared-darwin-arm64.tgz" if arm else "cloudflared-darwin-amd64.tgz"
    if arm:
        return "cloudflared-linux-arm64"
    if x86_64:
        return "cloudflared-linux-amd64"
    return "cloudflared-linux-arm" if "arm" in m else "cloudflared-linux-386"


def _remove(path):
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def download_cloudflared():
    url = CF_BASE + cf_asset()
    print(f"cloudflared bulunamadı, indiriliyor (sadece ilk açılışta, ~40 MB)...\n  {url}")
    for d in data_dirs():
        tmp = extracted = None
        try:
            os.makedirs(d, exist_ok=True)
            target = os.path.join(d, cf_name())
            tmp = target + ".part"
            req = urllib.request.Request(url, headers={"User-Agent": "popcorn"})
            with urllib.request.urlopen(req, timeout=30) as resp, open(tmp, "wb") as out:
                total = int(resp.headers.get("Content-Length") or 0)
                done, next_pct = 0, 10
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    done += len(chunk)
                    if total and done * 100 // total >= next_pct:
                        print(f"  %{done * 100 // total}")
                        next_pct += 10

            final = tmp
            if url.endswith(".tgz"):
                extracted = target + ".new"
                with tarfile.open(tmp) as tf:
                    member = next(m for m in tf.getmembers() if os.path.basename(m.name) == "cloudflared" and m.isfile())
                    with tf.extractfile(member) as src, open(extracted, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                final = extracted
            if os.path.getsize(final) < 1_000_000:
                raise RuntimeError("indirilen dosya beklenenden küçük")
            if os.name != "nt":
                os.chmod(final, 0o755)

            check = subprocess.run([final, "--version"], capture_output=True, timeout=20,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0)
            if check.returncode != 0:
                raise RuntimeError("indirilen dosya çalıştırılamadı")

            os.replace(final, target)
            _remove(tmp)
            print(f"  cloudflared hazır: {target}")
            return target
        except Exception as e:
            print(f"  [!] {d} klasörüne indirilemedi: {e}")
            _remove(tmp)
            _remove(extracted)
    return None


def copy_to_clipboard(text: str):
    try:
        if os.name == "nt":
            subprocess.run("clip", input=text, text=True)
        elif sys.platform == "darwin":
            subprocess.run("pbcopy", input=text, text=True)
    except Exception:
        pass


def start_tunnel(port: int):
    global PUBLIC_URL
    exe = find_cloudflared() or download_cloudflared()
    if not exe:
        print("\n[HATA] cloudflared indirilemedi. Elle indirip programın yanına koy:")
        print("  https://github.com/cloudflare/cloudflared/releases/latest")
        print(f"  ({cf_asset()} dosyasını indirip adını {cf_name()} yap)")
        return
    print("Cloudflare tüneli başlatılıyor, link bekleniyor...")
    proc = subprocess.Popen(
        [exe, "tunnel", "--url", f"http://localhost:{port}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="ignore",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
    )
    atexit.register(lambda: proc.poll() is None and proc.terminate())

    for line in proc.stderr:
        if PUBLIC_URL:
            continue
        m = re.search(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com", line)
        if m and not m.group(0).startswith("https://api."):
            PUBLIC_URL = m.group(0)
            print(f"\nSalon aktif! Davet linki panoya kopyalandı:\n{PUBLIC_URL}\n")
            copy_to_clipboard(PUBLIC_URL)
    PUBLIC_URL = ""
    print("\n[UYARI] Cloudflare tüneli kapandı.")


if __name__ == "__main__":
    threading.Thread(target=start_tunnel, args=(PORT,), daemon=True).start()
    threading.Timer(1.5, lambda: webbrowser.open(f"http://localhost:{PORT}")).start()
    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="warning")