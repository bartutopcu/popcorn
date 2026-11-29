import os
import re
import sys

# Konsolsuz (--noconsole) exe'de stdout/stderr None olur; print / uvicorn çökmesin
for _name in ("stdout", "stderr"):
    if getattr(sys, _name) is None:
        setattr(sys, _name, open(os.devnull, "w"))

import json
import time
import atexit
import shutil
import socket
import signal
import tarfile
import importlib.util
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


# ---------------------------------------------------------------------------
# Tünel (cloudflared) yönetimi
# ---------------------------------------------------------------------------
APP_VERSION = "1.1.0"
CF_BASE = "https://github.com/cloudflare/cloudflared/releases/latest/download/"
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0  # arka plan komutları siyah pencere açmasın

TUNNEL = {"state": "idle", "msg": ""}  # idle | download | starting | ready | error | closed
GUI_MODE = False
SHUTTING_DOWN = False
SERVER = None
SERVER_THREAD = None
_tunnel_proc = None
_job_handle = None


def set_state(state: str, msg: str = ""):
    TUNNEL["state"], TUNNEL["msg"] = state, msg


def cf_name():
    return "cloudflared.exe" if os.name == "nt" else "cloudflared"


def data_dirs():
    base = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else os.path.dirname(os.path.abspath(__file__))
    return [base, os.path.join(os.path.expanduser("~"), ".popcorn")]


def pid_file():
    d = data_dirs()[-1]
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "cloudflared.pid")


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
    set_state("download", "ilk açılışta bir kez indirilir (~40 MB)")
    for d in data_dirs():
        if SHUTTING_DOWN:
            break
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
                    if SHUTTING_DOWN:
                        raise RuntimeError("kapatıldı")
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    done += len(chunk)
                    if total:
                        pct = done * 100 // total
                        set_state("download", f"%{pct} indirildi")
                        if pct >= next_pct:
                            print(f"  %{pct}")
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

            check = subprocess.run([final, "--version"], capture_output=True, timeout=20, creationflags=NOWIN)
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
            subprocess.run("clip", input=text, text=True, creationflags=NOWIN)
        elif sys.platform == "darwin":
            subprocess.run("pbcopy", input=text, text=True)
    except Exception:
        pass


# ---- cloudflared'in arkada kalmaması için üç önlem:
# 1) Windows'ta "Job Object": popcorn her nasıl kapanırsa kapansın (cmd'yi kapatmak, görev yöneticisi...) cloudflared da kapanır
# 2) normal kapanışta stop_tunnel()
# 3) önceki çalışma çökmüşse, pid dosyasındaki eski cloudflared bir sonraki açılışta temizlenir
def bind_to_job(proc):
    global _job_handle
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class EXTENDED(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO_COUNTERS),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]

        job = k32.CreateJobObjectW(None, None)
        info = EXTENDED()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if job and k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            if k32.AssignProcessToJobObject(job, int(proc._handle)):
                _job_handle = job  # popcorn kapanınca Windows bu handle'ı kapatır ve cloudflared'i de sonlandırır
    except Exception:
        pass


def _is_cloudflared(pid: int) -> bool:
    try:
        if os.name == "nt":
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                                 capture_output=True, text=True, creationflags=NOWIN).stdout
        else:
            out = subprocess.run(["ps", "-p", str(pid), "-o", "comm="], capture_output=True, text=True).stdout
        return "cloudflared" in out.lower()
    except Exception:
        return False


def kill_stale_tunnel():
    """Önceki çalışmadan arkada kalmış cloudflared varsa kapat (sadece popcorn'un başlattığını)"""
    path = pid_file()
    try:
        pid = int(open(path).read().strip())
    except (OSError, ValueError):
        return
    if _is_cloudflared(pid):
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(pid), "/F", "/T"], capture_output=True, creationflags=NOWIN)
            else:
                os.kill(pid, signal.SIGTERM)
        except Exception:
            pass
    _remove(path)


def stop_tunnel():
    global _tunnel_proc
    proc, _tunnel_proc = _tunnel_proc, None
    globals()["PUBLIC_URL"] = ""
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    _remove(pid_file())


def shutdown_all():
    """Tüneli kapat, sunucuyu durdur. Birden fazla kez çağrılabilir."""
    global SHUTTING_DOWN
    SHUTTING_DOWN = True
    stop_tunnel()
    if SERVER is not None:
        SERVER.should_exit = True


atexit.register(shutdown_all)


def start_tunnel(port: int):
    global PUBLIC_URL, _tunnel_proc
    try:
        kill_stale_tunnel()
        set_state("starting", "")
        exe = find_cloudflared() or download_cloudflared()
        if SHUTTING_DOWN:
            return
        if not exe:
            set_state("error", "cloudflared indirilemedi (internet bağlantını kontrol et)")
            print("\n[HATA] cloudflared indirilemedi. Elle indirip programın yanına koy:")
            print("  https://github.com/cloudflare/cloudflared/releases/latest")
            print(f"  ({cf_asset()} dosyasını indirip adını {cf_name()} yap)")
            return

        set_state("starting", "")
        print("Cloudflare tüneli başlatılıyor, link bekleniyor...")
        proc = subprocess.Popen(
            [exe, "tunnel", "--url", f"http://localhost:{port}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="ignore",
            creationflags=NOWIN,
        )
        _tunnel_proc = proc
        bind_to_job(proc)
        try:
            with open(pid_file(), "w") as f:
                f.write(str(proc.pid))
        except OSError:
            pass
        if SHUTTING_DOWN:  # tam bu sırada kapatıldıysa
            stop_tunnel()
            return

        for line in proc.stderr:  # okumaya devam etmeliyiz: pipe dolarsa cloudflared donar
            if PUBLIC_URL:
                continue
            m = re.search(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com", line)
            if m and not m.group(0).startswith("https://api."):
                PUBLIC_URL = m.group(0)
                set_state("ready", "")
                print(f"\nSalon aktif! Davet linki:\n{PUBLIC_URL}\n")
                if not GUI_MODE:
                    copy_to_clipboard(PUBLIC_URL)

        _tunnel_proc = None  # süreç kendiliğinden bittiyse kaydı temizle
        _remove(pid_file())
        if not SHUTTING_DOWN:
            had_link = bool(PUBLIC_URL)
            PUBLIC_URL = ""
            set_state("closed" if had_link else "error", "" if had_link else "Cloudflare'e bağlanılamadı")
            print("\n[UYARI] Cloudflare tüneli kapandı.")
    except Exception as e:
        set_state("error", str(e)[:80])
        print(f"\n[HATA] Tünel başlatılamadı: {e}")


# ---------------------------------------------------------------------------
# Masaüstü penceresi (tkinter): başlat / durum / link kopyala / kapat
# ---------------------------------------------------------------------------
C_BG, C_PANEL, C_FIELD = "#070709", "#141318", "#09080b"
C_LINE, C_BTN, C_BTN_HOVER = "#26232d", "#1c1a22", "#26232d"
C_TEXT, C_HEAD, C_MUTE = "#e2dfe8", "#faf8ff", "#7b7688"
C_RED, C_RED_HOVER, C_GREEN, C_AMBER = "#d1242f", "#e32d39", "#2ea043", "#d97706"
FONT = "Segoe UI"


class ControlWindow:
    W, H = 400, 548

    def __init__(self):
        import tkinter as tk
        from tkinter import messagebox
        self.tk, self.mb = tk, messagebox
        self.buttons = []
        self.auto_copied = False
        self._stopped = False
        self._tick_id = None

        self.root = tk.Tk()
        self.root.title("popcorn")
        self.root.configure(bg=C_BG)
        self.root.resizable(False, False)
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        self.root.geometry(f"{self.W}x{self.H}+{max(0, (sw - self.W) // 2)}+{max(0, (sh - self.H) // 3)}")
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self._set_icon()

        self.c = tk.Canvas(self.root, width=self.W, height=self.H, bg=C_BG, highlightthickness=0, bd=0)
        self.c.pack()
        self._build()
        self._tick_id = self.root.after(300, self.tick)

    # ---------- çizim yardımcıları ----------
    def rrect(self, x1, y1, x2, y2, r, **kw):
        pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
               x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
        return self.c.create_polygon(pts, smooth=True, **kw)

    def _set_icon(self):
        try:
            img = self.tk.PhotoImage(width=32, height=32)
            for y in range(14, 31):  # kova
                hw = 8 + (y - 14) * 0.25
                img.put("#f4f1f8", to=(int(16 - hw), y, int(16 + hw), y + 1))
                for off in (-5, 0, 5):  # kırmızı çizgiler
                    img.put("#d1242f", to=(int(16 + off * hw / 8 - 1), y, int(16 + off * hw / 8 + 2), y + 1))
            for x, y in ((9, 6), (15, 3), (21, 6), (12, 9), (18, 9), (24, 10), (7, 11)):  # patlamış mısır
                img.put("#f2c94c", to=(x, y, x + 5, y + 5))
            self.root.iconphoto(True, img)
            self._icon = img
        except Exception:
            pass

    def draw_bucket(self, cx, top):
        c = self.c
        for dx, dy, r, col in ((-15, 12, 9, "#f7e7b4"), (0, 6, 10, "#f2c94c"), (15, 12, 9, "#f7e7b4"),
                               (-7, 2, 8, "#f2c94c"), (8, 3, 8, "#f7e7b4")):
            c.create_oval(cx + dx - r, top + dy - r, cx + dx + r, top + dy + r, fill=col, outline="")
        y1, y2, w1, w2 = top + 14, top + 52, 22, 16  # kova: üst/alt yarı genişlik
        c.create_polygon(cx - w1, y1, cx + w1, y1, cx + w2, y2, cx - w2, y2, fill="#f4f1f8", outline="")
        for f1, f2 in ((-0.9, -0.5), (-0.2, 0.2), (0.5, 0.9)):  # kırmızı şeritler
            c.create_polygon(cx + f1 * w1, y1, cx + f2 * w1, y1, cx + f2 * w2, y2, cx + f1 * w2, y2,
                             fill=C_RED, outline="")
        c.create_rectangle(cx - w1 - 3, y1 - 3, cx + w1 + 3, y1 + 3, fill=C_RED, outline="")

    def button(self, x1, y1, x2, y2, text, command, primary=False):
        tag = f"btn{len(self.buttons)}"
        fill, hover = (C_RED, C_RED_HOVER) if primary else (C_BTN, C_BTN_HOVER)
        shape = self.rrect(x1, y1, x2, y2, 8, fill=fill, outline=("" if primary else C_LINE), tags=(tag,))
        label = self.c.create_text((x1 + x2) // 2, (y1 + y2) // 2, text=text, fill=(C_HEAD if primary else C_TEXT),
                                   font=(FONT, 11, "bold"), tags=(tag,))
        b = {"shape": shape, "label": label, "cmd": command, "enabled": True, "primary": primary,
             "fill": fill, "hover": hover, "text": text}
        self.c.tag_bind(tag, "<Enter>", lambda e, b=b: self._hover(b, True))
        self.c.tag_bind(tag, "<Leave>", lambda e, b=b: self._hover(b, False))
        self.c.tag_bind(tag, "<Button-1>", lambda e, b=b: self._click(b))
        self.buttons.append(b)
        return b

    def _hover(self, b, inside):
        if not b["enabled"]:
            return
        self.c.itemconfigure(b["shape"], fill=b["hover"] if inside else b["fill"])
        self.c.configure(cursor="hand2" if inside else "")

    def _click(self, b):
        # Komutu hemen değil, tıklama olayı bittikten sonra çalıştır: kapatırken pencereyi
        # tıklama işlenirken yok etmek Tk'da bellek hatasına ("alloc: invalid block") yol açabiliyor
        if b["enabled"] and not self._stopped:
            self.root.after(15, b["cmd"])

    def set_enabled(self, b, enabled):
        if b["enabled"] == enabled:
            return
        b["enabled"] = enabled
        self.c.itemconfigure(b["shape"], fill=b["fill"] if enabled else C_PANEL)
        self.c.itemconfigure(b["label"], fill=(C_HEAD if b["primary"] else C_TEXT) if enabled else C_MUTE)
        if not enabled:
            self.c.configure(cursor="")

    # ---------- arayüz ----------
    def _build(self):
        c = self.c
        # bilet gövdesi
        self.rrect(16, 16, self.W - 16, self.H - 16, 16, fill=C_PANEL, outline=C_LINE)
        self.draw_bucket(self.W // 2, 30)
        c.create_text(self.W // 2, 108, text="popcorn", fill=C_HEAD, font=(FONT, 21, "bold"))
        c.create_text(self.W // 2, 131, text=f"v{APP_VERSION}", fill=C_MUTE, font=(FONT, 9))
        # yırtma çizgisi + yan çentikler (bilet gibi)
        c.create_line(36, 152, self.W - 36, 152, fill="#2c2933", dash=(5, 4))
        c.create_oval(6, 142, 26, 162, fill=C_BG, outline="")
        c.create_oval(self.W - 26, 142, self.W - 6, 162, fill=C_BG, outline="")

        # durum
        self.dot = c.create_oval(36, 182, 48, 194, fill=C_AMBER, outline="")
        self.st_main = c.create_text(60, 182, text="Hazırlanıyor…", fill=C_HEAD, font=(FONT, 13, "bold"), anchor="w")
        self.st_sub = c.create_text(60, 204, text="", fill=C_MUTE, font=(FONT, 10), anchor="w")

        # davet linki
        c.create_text(36, 240, text="DAVET LİNKİ", fill=C_MUTE, font=(FONT, 8, "bold"), anchor="w")
        self.rrect(32, 254, self.W - 32, 296, 8, fill=C_FIELD, outline=C_LINE)
        self.link_txt = c.create_text(46, 275, text="Link hazırlanıyor…", fill=C_MUTE, font=(FONT, 10), anchor="w")

        self.btn_copy = self.button(32, 310, self.W - 32, 352, "Linki kopyala", self.copy_link)
        self.btn_open = self.button(32, 362, self.W - 32, 404, "Salona gir", self.open_local)
        self.set_enabled(self.btn_copy, False)
        self.button(32, 434, self.W - 32, 482, "Salonu kapat", self.close, primary=True)
        c.create_text(self.W // 2, 506, text="Bu pencereyi kapatırsan salon da kapanır.", fill=C_MUTE, font=(FONT, 9))

    # ---------- davranış ----------
    def copy_link(self, auto=False):
        if not PUBLIC_URL:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(PUBLIC_URL)
        self.root.update()
        b = self.btn_copy
        self.c.itemconfigure(b["label"], text="Kopyalandı ✓")
        self.root.after(1600, lambda: None if self._stopped else self.c.itemconfigure(b["label"], text=b["text"]))

    def open_local(self):
        webbrowser.open(f"http://localhost:{PORT}")

    def close(self):
        n = len(ROOM["clients"])
        if n and not self.mb.askokcancel("popcorn", f"Salonda şu an {n} kişi var.\n\nKapatırsan herkesin bağlantısı kopar. Kapatılsın mı?"):
            return
        self.shutdown()

    def shutdown(self):
        if self._stopped:
            return
        self._stopped = True
        shutdown_all()  # önce tünel + sunucu
        if self._tick_id is not None:
            try:
                self.root.after_cancel(self._tick_id)
            except Exception:
                pass
        self.root.quit()  # mainloop'u bitirir; pencere run() içinde yok edilir

    def tick(self):
        if self._stopped:
            return
        st, url = TUNNEL["state"], PUBLIC_URL
        n = len(ROOM["clients"])
        if SERVER_THREAD is not None and not SERVER_THREAD.is_alive() and not SHUTTING_DOWN:
            color, main, sub = "#d1242f", "Sunucu durdu", f"{PORT} portu açılamadı olabilir"
        elif st == "ready" and url:
            color, main = C_GREEN, "Salon açık"
            sub = f"Salonda {n} kişi" if n else "Henüz kimse yok"
        elif st == "download":
            color, main, sub = C_AMBER, "cloudflared indiriliyor", TUNNEL["msg"]
        elif st == "error":
            color, main, sub = "#d1242f", "Tünel açılamadı", TUNNEL["msg"]
        elif st == "closed":
            color, main, sub = "#d1242f", "Tünel kapandı", "Salonu kapatıp yeniden aç"
        else:
            color, main, sub = C_AMBER, "Hazırlanıyor…", "Tünel açılıyor, birkaç saniye sürebilir"
        self.c.itemconfigure(self.dot, fill=color)
        self.c.itemconfigure(self.st_main, text=main)
        self.c.itemconfigure(self.st_sub, text=sub)

        if st == "ready" and url:
            shown = url.replace("https://", "")
            self.c.itemconfigure(self.link_txt, text=shown if len(shown) <= 42 else shown[:41] + "…", fill=C_TEXT)
            self.set_enabled(self.btn_copy, True)
            if not self.auto_copied:  # link hazır olunca bir kez kendiliğinden panoya kopyala
                self.auto_copied = True
                self.copy_link(auto=True)
        else:
            self.c.itemconfigure(self.link_txt, text="Link hazırlanıyor…", fill=C_MUTE)
            self.set_enabled(self.btn_copy, False)
        self._tick_id = self.root.after(600, self.tick)

    def run(self):
        try:
            self.root.mainloop()
        finally:
            shutdown_all()
            self._stopped = True
            try:
                self.root.destroy()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Başlatma
# ---------------------------------------------------------------------------
def fatal(msg: str):
    print(msg)
    shown = False
    try:
        import tkinter
        from tkinter import messagebox
        r = tkinter.Tk()
        r.withdraw()
        messagebox.showerror("popcorn", msg)
        r.destroy()
        shown = True
    except Exception:
        pass
    if not shown and os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, msg, "popcorn", 0x10)
        except Exception:
            pass
    shutdown_all()
    sys.exit(1)


def port_in_use(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def exit_now():
    """Pencere kapandıktan sonra çıkış: tünel ve sunucu zaten durduruldu; kalan arka plan
    thread'leriyle Tk'nın kapanışta çakışmaması için süreci doğrudan bitiriyoruz."""
    if SERVER_THREAD is not None:
        SERVER_THREAD.join(timeout=2)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:
            pass
    os._exit(0)


def run_console():
    print("popcorn çalışıyor. Kapatmak için bu pencerede Ctrl+C bas.")
    try:
        while not SHUTTING_DOWN and SERVER_THREAD.is_alive():
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        shutdown_all()


def main():
    global SERVER, SERVER_THREAD, GUI_MODE
    has_tk = importlib.util.find_spec("tkinter") is not None
    GUI_MODE = has_tk and "--nogui" not in sys.argv

    if port_in_use(PORT):
        fatal(f"{PORT} portu başka bir programda kullanılıyor.\npopcorn zaten açık olabilir; onu kapatıp tekrar dene.")

    SERVER = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=PORT, log_config=None))
    SERVER_THREAD = threading.Thread(target=SERVER.run, daemon=True)
    SERVER_THREAD.start()
    threading.Thread(target=start_tunnel, args=(PORT,), daemon=True).start()
    # Host kendi tarayıcısında localhost'tan girer (salon sahibi olarak tanınır)
    threading.Timer(1.5, lambda: webbrowser.open(f"http://localhost:{PORT}")).start()

    if GUI_MODE:
        try:
            win = ControlWindow()
        except Exception as e:
            if getattr(sys, "frozen", False) and os.name == "nt":
                fatal(f"Pencere açılamadı: {e}")
            print(f"Pencere açılamadı ({e}), konsol modunda devam ediliyor.")
            GUI_MODE = False
        else:
            win.run()
            exit_now()
            return
    run_console()


if __name__ == "__main__":
    main()
