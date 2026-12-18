from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import queue
import re
import sys
import shutil
import threading
import tkinter as tk
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from urllib.parse import urlparse

import aiohttp

# PyInstaller --windowed starts without stdout/stderr. PyMax's logger expects
# a valid stream during initialization. Give it a harmless stream so the GUI
# does not crash with "No logging stream is available".
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")

try:
    from pymax import Client
    from pymax.types.domain import (
        AudioAttachment,
        FileAttachment,
        PhotoAttachment,
        VideoAttachment,
    )
except Exception as exc:
    raise RuntimeError(
        "Не удалось загрузить PyMax. Переустановите программу или запустите BUILD_EXE.bat."
    ) from exc


from media_checks import *
APP_NAME = "MAX Media Downloader 3.0"
INVALID_WIN = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
MAX_NAME = 120


def app_base_dir() -> Path:
    # Для portable EXE храним state рядом с exe.
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


APP_DIR = app_base_dir()
STATE_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "MaxMediaDownloader" / "state"
STATE_DIR.mkdir(parents=True,exist_ok=True)
SESSION_DIR = STATE_DIR / "session"
CONFIG_FILE = STATE_DIR / "config.json"
SESSION_DB = SESSION_DIR / "max_account.db"


def safe_name(value: str, fallback: str = "unnamed") -> str:
    value = (value or "").strip()
    value = INVALID_WIN.sub("_", value)
    value = re.sub(r"\s+", " ", value).strip(" .")
    return (value or fallback)[:MAX_NAME]


def load_config() -> dict:
    try:
        return json.loads(CONFIG_FILE.read_text("utf-8"))
    except Exception:
        return {}


def save_config(data: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")


def ms_to_stamp(ms: int | None) -> str:
    if not ms:
        return "unknown-date"
    try:
        return datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d_%H-%M-%S")
    except Exception:
        return str(ms)


def ext_from_url(url: str, default: str) -> str:
    suffix = Path(urlparse(url).path).suffix
    if suffix and len(suffix) <= 10:
        return suffix
    return default


def format_size(n: int | None) -> str:
    if not n:
        return "0 B"
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}"
        size /= 1024
    return str(n)


@dataclass
class Stats:
    messages: int = 0
    found: int = 0
    downloaded: int = 0
    skipped: int = 0
    failed: int = 0
    bytes: int = 0


class Manifest:
    def __init__(self, path: Path):
        self.path = path
        self.done: set[str] = set()
        self.records={}
        if path.exists():
            for line in path.read_text("utf-8", errors="ignore").splitlines():
                try:
                    row = json.loads(line)
                    if row.get("status") == "ok":
                        self.done.add(row["key"])
                        self.records[row["key"]]=row
                except Exception:
                    pass

    def has(self, key: str) -> bool:
        return key in self.done

    def append(self, row: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        if row.get("status") == "ok":
            self.done.add(row["key"])
            self.records[row["key"]]=row


class GuiSmsCodeProvider:
    def __init__(self, ui):
        self.ui = ui

    async def get_code(self, phone: str) -> str:
        return await asyncio.to_thread(
            self.ui.ask_secret_sync,
            "Код подтверждения",
            f"Введите код, который MAX отправил на номер\n{phone}",
            False,
        )


class GuiPasswordProvider:
    def __init__(self, ui):
        self.ui = ui

    async def get_password(self, hint: str | None = None) -> str:
        msg = "Введите пароль двухфакторной аутентификации MAX."
        if hint:
            msg += f"\n\nПодсказка: {hint}"
        return await asyncio.to_thread(
            self.ui.ask_secret_sync,
            "Пароль 2FA",
            msg,
            True,
        )


class WizardApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        self.geometry("790x620")
        self.minsize(720, 520)
        self.protocol("WM_DELETE_WINDOW", self.on_close)

        self.cfg = load_config()
        self.worker_events: queue.Queue = queue.Queue()
        self.client = None
        self.chats = []
        self.filtered_chats = []
        self.selected_chat = None
        self.stats = Stats()
        self.output_dir: Path | None = None
        self._closing = False

        self.style = ttk.Style(self)
        try:
            self.style.theme_use("vista")
        except Exception:
            pass

        self.container = ttk.Frame(self, padding=24)
        self.container.pack(fill="both", expand=True)

        self.header = ttk.Label(
            self.container,
            text="MAX Media Downloader",
            font=("Segoe UI", 20, "bold"),
        )
        self.header.pack(anchor="w")

        self.subheader = ttk.Label(
            self.container,
            text="Скачивание фото, видео, аудио и файлов из выбранного чата MAX",
            font=("Segoe UI", 10),
        )
        self.subheader.pack(anchor="w", pady=(2, 18))

        self.content = ttk.Frame(self.container)
        self.content.pack(fill="both", expand=True)

        self.footer = ttk.Frame(self.container)
        self.footer.pack(fill="x", pady=(18, 0))

        self.back_btn = ttk.Button(self.footer, text="Назад", command=self.go_back)
        self.back_btn.pack(side="left")

        self.account_btn = ttk.Button(
            self.footer, text="Сменить аккаунт", command=self.change_account
        )
        self.account_btn.pack(side="left", padx=(8, 0))

        self.next_btn = ttk.Button(self.footer, text="Далее", command=self.go_next)
        self.next_btn.pack(side="right")

        self.cancel_btn = ttk.Button(self.footer, text="Закрыть", command=self.on_close)
        self.cancel_btn.pack(side="right", padx=(0, 8))

        self.step = "welcome"
        self.after(100, self.process_events)
        self.show_welcome()

    # ---------- generic UI ----------
    def clear_content(self):
        for child in self.content.winfo_children():
            child.destroy()

    def set_busy(self, busy: bool):
        state = "disabled" if busy else "normal"
        self.next_btn.configure(state=state)
        self.back_btn.configure(state=state)
        self.account_btn.configure(state=state)

    def show_status(self, text: str):
        for child in self.content.winfo_children():
            if getattr(child, "_status_label", False):
                child.configure(text=text)
                return

    def ask_secret_sync(self, title: str, message: str, masked: bool) -> str:
        event = threading.Event()
        box = {"value": None}

        def open_dialog():
            dialog = tk.Toplevel(self)
            dialog.title(title)
            dialog.transient(self)
            dialog.grab_set()
            dialog.resizable(False, False)

            frm = ttk.Frame(dialog, padding=20)
            frm.pack(fill="both", expand=True)

            ttk.Label(frm, text=message, justify="left", wraplength=420).pack(
                anchor="w", pady=(0, 12)
            )

            value = tk.StringVar()
            entry = ttk.Entry(frm, textvariable=value, width=36, show="•" if masked else "")
            entry.pack(fill="x")
            entry.focus_set()

            buttons = ttk.Frame(frm)
            buttons.pack(fill="x", pady=(16, 0))

            def ok():
                box["value"] = value.get().strip()
                dialog.destroy()
                event.set()

            def cancel():
                box["value"] = ""
                dialog.destroy()
                event.set()

            ttk.Button(buttons, text="Отмена", command=cancel).pack(side="right")
            ttk.Button(buttons, text="Продолжить", command=ok).pack(
                side="right", padx=(0, 8)
            )
            dialog.bind("<Return>", lambda e: ok())
            dialog.bind("<Escape>", lambda e: cancel())
            dialog.protocol("WM_DELETE_WINDOW", cancel)

            dialog.update_idletasks()
            x = self.winfo_x() + (self.winfo_width() - dialog.winfo_width()) // 2
            y = self.winfo_y() + (self.winfo_height() - dialog.winfo_height()) // 2
            dialog.geometry(f"+{max(0,x)}+{max(0,y)}")

        self.after(0, open_dialog)
        event.wait()
        return box["value"] or ""

    def run_async_task(self, coro_factory, success_event: str):
        def worker():
            try:
                result = asyncio.run(coro_factory())
                self.worker_events.put((success_event, result))
            except Exception as exc:
                self.worker_events.put(("error", exc))

        threading.Thread(target=worker, daemon=True).start()

    def process_events(self):
        try:
            while True:
                kind, payload = self.worker_events.get_nowait()
                if kind == "login_ok":
                    self.set_busy(False)
                    self.chats = payload
                    self.show_chat_select()
                elif kind == "download_progress":
                    self.update_progress_ui(payload)
                elif kind == "download_done":
                    self.set_busy(False)
                    self.stats, self.output_dir = payload
                    self.show_done()
                elif kind == "error":
                    self.set_busy(False)
                    self.handle_error(payload)
        except queue.Empty:
            pass

        if not self._closing:
            self.after(100, self.process_events)

    def handle_error(self, exc: Exception):
        text = str(exc) or exc.__class__.__name__
        if "SMS" in text.upper() or "CODE" in text.upper():
            friendly = "Не удалось подтвердить код входа. Проверьте код и попробуйте ещё раз."
        elif "timeout" in text.lower():
            friendly = "MAX не ответил вовремя. Проверьте интернет и попробуйте ещё раз."
        else:
            friendly = text
        messagebox.showerror("Ошибка", friendly, parent=self)

    # ---------- steps ----------
    def show_welcome(self):
        self.step = "welcome"
        self.clear_content()
        self.back_btn.configure(state="disabled")
        self.account_btn.configure(state="normal" if SESSION_DB.exists() else "disabled")
        self.next_btn.configure(text="Начать", state="normal")

        card = ttk.Frame(self.content, padding=20, relief="ridge")
        card.pack(fill="x", pady=(14, 0))

        if SESSION_DB.exists():
            title = "Сессия MAX уже сохранена"
            body = (
                "Повторная авторизация обычно не потребуется.\n"
                "Нажмите «Начать», чтобы сразу загрузить список чатов."
            )
        else:
            title = "Первый запуск"
            body = (
                "Нужно один раз войти в MAX по номеру телефона.\n"
                "После успешного входа программа сохранит локальную сессию,\n"
                "и при следующих запусках код обычно спрашиваться не будет."
            )

        ttk.Label(card, text=title, font=("Segoe UI", 14, "bold")).pack(anchor="w")
        ttk.Label(card, text=body, justify="left").pack(anchor="w", pady=(8, 0))

        note = ttk.Label(
            self.content,
            text=(
                "Сессия хранится только на этом компьютере в профиле Windows. "
                "Не передавайте папку state другим людям."
            ),
            wraplength=650,
            justify="left",
        )
        note.pack(anchor="w", pady=(18, 0))

    def show_login(self):
        self.step = "login"
        self.clear_content()
        self.back_btn.configure(state="normal")
        self.account_btn.configure(state="disabled")
        self.next_btn.configure(text="Войти")

        ttk.Label(
            self.content,
            text="Вход в MAX",
            font=("Segoe UI", 15, "bold"),
        ).pack(anchor="w", pady=(8, 8))

        ttk.Label(
            self.content,
            text="Введите номер, который используется в MAX.",
        ).pack(anchor="w")

        self.phone_var = tk.StringVar(value=self.cfg.get("phone", ""))
        phone = ttk.Entry(self.content, textvariable=self.phone_var, width=32)
        phone.pack(anchor="w", pady=(10, 6))
        phone.focus_set()

        status = ttk.Label(self.content, text="")
        status._status_label = True
        status.pack(anchor="w", pady=(10, 0))

    def show_chat_select(self):
        self.step = "chat"
        self.clear_content()
        self.back_btn.configure(state="disabled")
        self.account_btn.configure(state="normal")
        self.next_btn.configure(text="Далее", state="normal")

        ttk.Label(
            self.content,
            text="Выберите чат",
            font=("Segoe UI", 15, "bold"),
        ).pack(anchor="w", pady=(4, 8))

        ttk.Label(
            self.content,
            text="Можно начать печатать название — список отфильтруется автоматически.",
        ).pack(anchor="w")

        search_frame = ttk.Frame(self.content)
        search_frame.pack(fill="x", pady=(12, 8))

        self.search_var = tk.StringVar()
        search_entry = ttk.Entry(search_frame, textvariable=self.search_var)
        search_entry.pack(side="left", fill="x", expand=True)
        search_entry.focus_set()
        self.search_var.trace_add("write", lambda *_: self.refresh_chat_list())

        list_frame = ttk.Frame(self.content)
        list_frame.pack(fill="both", expand=True)

        self.chat_list = tk.Listbox(
            list_frame,
            font=("Segoe UI", 10),
            activestyle="dotbox",
            exportselection=False,
        )
        self.chat_list.pack(side="left", fill="both", expand=True)

        scroll = ttk.Scrollbar(list_frame, orient="vertical", command=self.chat_list.yview)
        scroll.pack(side="right", fill="y")
        self.chat_list.configure(yscrollcommand=scroll.set)
        self.chat_list.bind("<Double-Button-1>", lambda e: self.go_next())

        self.refresh_chat_list()

    def refresh_chat_list(self):
        q = self.search_var.get().strip().casefold() if hasattr(self, "search_var") else ""
        self.filtered_chats = []
        for chat in self.chats:
            title = chat.title or "Личный чат"
            if not q or q in title.casefold():
                self.filtered_chats.append(chat)

        self.chat_list.delete(0, tk.END)
        for chat in self.filtered_chats:
            title = chat.title or "Личный чат"
            self.chat_list.insert(tk.END, title)

        if self.filtered_chats:
            self.chat_list.selection_set(0)
            self.chat_list.activate(0)

    def show_folder_select(self):
        self.step = "folder"
        self.clear_content()
        self.back_btn.configure(state="normal")
        self.account_btn.configure(state="normal")
        self.next_btn.configure(text="Далее")

        ttk.Label(
            self.content,
            text="Куда сохранить файлы?",
            font=("Segoe UI", 15, "bold"),
        ).pack(anchor="w", pady=(4, 8))

        default = self.cfg.get("download_dir") or str(Path.home() / "Downloads" / "MAX")
        self.folder_var = tk.StringVar(value=default)

        row = ttk.Frame(self.content)
        row.pack(fill="x", pady=(12, 8))

        ttk.Entry(row, textvariable=self.folder_var).pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="Обзор…", command=self.browse_folder).pack(side="left", padx=(8, 0))

        ttk.Label(
            self.content,
            text=(
                "Для каждого чата будет создана отдельная папка. "
                "Уже скачанные ранее файлы программа пропустит."
            ),
            wraplength=650,
            justify="left",
        ).pack(anchor="w", pady=(10, 0))

    def show_confirm(self):
        self.step = "confirm"
        self.clear_content()
        self.back_btn.configure(state="normal")
        self.account_btn.configure(state="normal")
        self.next_btn.configure(text="Скачать")

        chat_title = self.selected_chat.title or "Личный чат"

        ttk.Label(
            self.content,
            text="Всё готово",
            font=("Segoe UI", 15, "bold"),
        ).pack(anchor="w", pady=(4, 14))

        info = ttk.Frame(self.content, padding=18, relief="ridge")
        info.pack(fill="x")

        ttk.Label(info, text="Чат:", font=("Segoe UI", 10, "bold")).grid(
            row=0, column=0, sticky="nw", padx=(0, 10), pady=4
        )
        ttk.Label(info, text=chat_title, wraplength=500).grid(
            row=0, column=1, sticky="nw", pady=4
        )

        ttk.Label(info, text="Папка:", font=("Segoe UI", 10, "bold")).grid(
            row=1, column=0, sticky="nw", padx=(0, 10), pady=4
        )
        ttk.Label(info, text=self.folder_var.get(), wraplength=500).grid(
            row=1, column=1, sticky="nw", pady=4
        )

        self.period=tk.StringVar(value=PERIODS[0])
        box=ttk.Frame(self.content)
        box.pack(fill="x",pady=8)
        ttk.Label(box,text="Период отправки").pack(side="left")
        choice=ttk.Combobox(box,textvariable=self.period,values=PERIODS,state="readonly",width=23)
        choice.pack(side="left",padx=10)
        self.photos=tk.BooleanVar(value=True)
        ttk.Checkbutton(box,text="Только фотографии",variable=self.photos).pack(side="left")
        dates=ttk.Frame(self.content)
        dates.pack(fill="x")
        self.bounds=[]
        for label in ("С","По"):
            ttk.Label(dates,text=label).pack(side="left")
            v=tk.StringVar(value=date.today().strftime("%d.%m.%Y"))
            self.bounds.append(v)
            e=ttk.Entry(dates,width=13,textvariable=v)
            e.pack(side="left",padx=6)
            e.configure(state="disabled")
        ttk.Label(dates,text="ДД.ММ.ГГГГ · обе даты включены").pack(side="left")
        def toggle(event):
            for widget in dates.winfo_children():
                if isinstance(widget,ttk.Entry):
                    widget.configure(state="normal" if self.period.get()==PERIODS[4] else "disabled")
        choice.bind("<<ComboboxSelected>>",toggle)










    def show_progress(self):
        self.step = "progress"
        self.clear_content()
        self.set_busy(True)
        self.cancel_btn.configure(text="Закрыть")

        ttk.Label(
            self.content,
            text="Скачивание",
            font=("Segoe UI", 15, "bold"),
        ).pack(anchor="w", pady=(4, 8))

        self.progress_text = ttk.Label(
            self.content,
            text="Подключение к MAX…",
            wraplength=650,
            justify="left",
        )
        self.progress_text.pack(anchor="w", pady=(0, 12))

        self.progress = ttk.Progressbar(self.content, mode="indeterminate")
        self.progress.pack(fill="x")
        self.progress.start(10)

        self.stats_text = ttk.Label(self.content, text="", justify="left")
        self.stats_text.pack(anchor="w", pady=(18, 0))

    def update_progress_ui(self, p: dict):
        if self.step != "progress":
            return
        self.progress_text.configure(text=p.get("status", "Скачивание…"))
        stats = p.get("stats")
        if stats:
            self.stats_text.configure(
                text=(
                    f"Просмотрено сообщений: {stats.messages}\n"
                    f"Найдено медиа: {stats.found}\n"
                    f"Скачано: {stats.downloaded}\n"
                    f"Уже было: {stats.skipped}\n"
                    f"Ошибок: {stats.failed}"
                )
            )

    def show_done(self):
        self.step = "done"
        self.clear_content()
        self.progress = None
        self.back_btn.configure(state="disabled")
        self.account_btn.configure(state="normal")
        self.next_btn.configure(text="Открыть папку", state="normal")
        self.cancel_btn.configure(text="Закрыть")

        ttk.Label(
            self.content,
            text="Готово",
            font=("Segoe UI", 18, "bold"),
        ).pack(anchor="w", pady=(4, 8))

        ttk.Label(
            self.content,
            text=(
                f"Скачано новых файлов: {self.stats.downloaded}\n"
                f"Пропущено уже скачанных: {self.stats.skipped}\n"
                f"Ошибок: {self.stats.failed}\n"
                f"Новых данных: {format_size(self.stats.bytes)}"
            ),
            justify="left",
        ).pack(anchor="w", pady=(4, 12))

        ttk.Label(
            self.content,
            text=str(self.output_dir or ""),
            wraplength=650,
            justify="left",
        ).pack(anchor="w")

        ttk.Button(self.content,text="Открыть фотографии",command=lambda: os.startfile(str(self.output_dir / "Photos"))).pack(anchor="w",pady=4)
        ttk.Button(
            self.content,
            text="Скачать другой чат",
            command=self.show_chat_select,
        ).pack(anchor="w", pady=(18, 0))

    # ---------- navigation ----------
    def go_next(self):
        if self.step == "welcome":
            if SESSION_DB.exists() and self.cfg.get("phone"):
                self.login_and_load(self.cfg["phone"])
            else:
                self.show_login()

        elif self.step == "login":
            phone = self.phone_var.get().strip()
            if not phone:
                messagebox.showwarning("Номер телефона", "Введите номер MAX.", parent=self)
                return
            self.login_and_load(phone)

        elif self.step == "chat":
            sel = self.chat_list.curselection()
            if not sel:
                messagebox.showwarning("Выбор чата", "Выберите чат.", parent=self)
                return
            self.selected_chat = self.filtered_chats[sel[0]]
            self.show_folder_select()

        elif self.step == "folder":
            folder = self.folder_var.get().strip()
            if not folder:
                messagebox.showwarning("Папка", "Выберите папку для сохранения.", parent=self)
                return
            try:
                Path(folder).expanduser().mkdir(parents=True, exist_ok=True)
            except Exception as exc:
                messagebox.showerror("Папка", f"Не удалось создать папку:\n{exc}", parent=self)
                return
            self.cfg["download_dir"] = folder
            save_config(self.cfg)
            self.show_confirm()

        elif self.step == "confirm":
            self.start_download()

        elif self.step == "done":
            self.open_output_folder()

    def go_back(self):
        if self.step == "login":
            self.show_welcome()
        elif self.step == "folder":
            self.show_chat_select()
        elif self.step == "confirm":
            self.show_folder_select()

    def browse_folder(self):
        initial = self.folder_var.get().strip() or str(Path.home())
        chosen = filedialog.askdirectory(parent=self, initialdir=initial)
        if chosen:
            self.folder_var.set(chosen)

    # ---------- auth / client ----------
    def login_and_load(self, phone: str):
        self.set_busy(True)
        self.clear_content()
        self.step = "loading"
        self.back_btn.configure(state="disabled")
        self.account_btn.configure(state="disabled")
        self.next_btn.configure(state="disabled")

        ttk.Label(
            self.content,
            text="Подключение к MAX",
            font=("Segoe UI", 15, "bold"),
        ).pack(anchor="w", pady=(4, 8))

        status = ttk.Label(
            self.content,
            text="Проверяю сохранённую сессию…",
            wraplength=650,
        )
        status._status_label = True
        status.pack(anchor="w")

        self.cfg["phone"] = phone
        save_config(self.cfg)

        async def task():
            SESSION_DIR.mkdir(parents=True, exist_ok=True)

            client = Client(
                phone=phone,
                work_dir=str(SESSION_DIR),
                session_name="max_account.db",
                sms_code_provider=GuiSmsCodeProvider(self),
                password_provider=GuiPasswordProvider(self),
            )
            await client.connect()
            try:
                chats = await named_chats(client)
                if not chats:
                    chats = list(client.chats or [])
                if not chats:
                    raise RuntimeError("MAX не вернул список чатов.")
                return chats
            finally:
                await client.stop()

        self.run_async_task(task, "login_ok")

    def change_account(self):
        if not messagebox.askyesno(
            "Сменить аккаунт",
            "Удалить сохранённую сессию MAX и войти заново?\n\nСкачанные файлы не будут удалены.",
            parent=self,
        ):
            return

        try:
            if SESSION_DIR.exists():
                shutil.rmtree(SESSION_DIR)
        except Exception as exc:
            messagebox.showerror("Ошибка", f"Не удалось удалить сессию:\n{exc}", parent=self)
            return

        self.client = None
        self.chats = []
        self.selected_chat = None
        self.show_login()

    # ---------- download ----------
    def start_download(self):
        try:
            self.lo,self.hi=interval(self.period.get(),*(v.get() for v in self.bounds))
        except (ValueError,OverflowError,OSError):
            messagebox.showwarning("Период","Проверь даты и их порядок. Формат ДД.ММ.ГГГГ",parent=self)
            return
        self.only_photo=self.photos.get()
        folder=Path(self.folder_var.get().strip()).expanduser().resolve()
        self.show_progress()

        async def task():
            phone = self.cfg.get("phone")
            if not phone:
                raise RuntimeError("Нет сохранённого аккаунта MAX.")

            client = Client(
                phone=phone,
                work_dir=str(SESSION_DIR),
                session_name="max_account.db",
                sms_code_provider=GuiSmsCodeProvider(self),
                password_provider=GuiPasswordProvider(self),
            )
            await client.connect()
            try:
                stats, out_dir = await self.download_chat(
                    client, self.selected_chat, folder
                )
                return stats, out_dir
            finally:
                await client.stop()

        self.run_async_task(task, "download_done")

    http_download = staticmethod(save_media)
































    def walk_message_attachments(self, message):
        for attach in getattr(message, "attaches", []) or []:
            yield attach, "message"

        link = getattr(message, "link", None)
        linked_message = getattr(link, "message", None) if link is not None else None
        if linked_message is not None:
            for attach in getattr(linked_message, "attaches", []) or []:
                yield attach, "forwarded"

    async def download_chat(self, client: Client, chat, base_dir: Path):
        stats = Stats()
        chat_name = safe_name(chat.title or f"chat_{chat.id}", f"chat_{chat.id}")
        out_dir = base_dir / f"{chat_name} [{chat.id}]"
        out_dir.mkdir(parents=True, exist_ok=True)

        dirs = {
            "photo": out_dir / "Photos",
            "video": out_dir / "Videos",
            "file": out_dir / "Files",
            "audio": out_dir / "Audio",
        }
        for d in dirs.values():
            d.mkdir(exist_ok=True)

        manifest = Manifest(out_dir / "_download_manifest.jsonl")
        errors_file = out_dir / "_errors.log"

        connector = aiohttp.TCPConnector(limit=4)
        async with aiohttp.ClientSession(connector=connector) as http:
            from_time = self.hi-1 if self.hi else None
            seen_message_ids: set[int] = set()

            while True:
                history = await client.fetch_history(
                    chat_id=chat.id,
                    backward=100,
                    forward=0,
                    from_time=from_time,
                )
                if not history:
                    break

                new_messages = [m for m in history if m.id not in seen_message_ids]
                if not new_messages:
                    break

                for message in new_messages:
                    seen_message_ids.add(message.id)

                stats.messages += sum(in_period(m.time,self.lo,self.hi) for m in new_messages)
                self.worker_events.put(
                    (
                        "download_progress",
                        {
                            "status": "Просматриваю историю чата и скачиваю вложения…",
                            "stats": stats,
                        },
                    )
                )

                for message in new_messages:
                    if not in_period(message.time,self.lo,self.hi): continue
                    for n, (attach, origin) in enumerate(
                        self.walk_message_attachments(message), 1
                    ):
                        if self.only_photo and not isinstance(attach,PhotoAttachment): continue
                        if not isinstance(attach,(PhotoAttachment,VideoAttachment,FileAttachment,AudioAttachment)): continue
                        stats.found += 1
                        kind = None
                        url = None
                        filename = None
                        expected_size = None
                        attach_id = None

                        try:
                            if isinstance(attach, PhotoAttachment):
                                kind = "photo"
                                url = str(attach.base_url).strip()
                                attach_id = attach.photo_id
                                ext = ".jpg"
                                filename = (
                                    f"{ms_to_stamp(message.time)}_"
                                    f"msg-{message.id}_photo-{attach.photo_id}{ext}"
                                )

                            elif isinstance(attach, VideoAttachment):
                                kind = "video"
                                attach_id = attach.video_id
                                info = await client.get_video_by_id(
                                    chat_id=chat.id,
                                    message_id=message.id,
                                    video_id=attach.video_id,
                                )
                                if info is None or not info.url:
                                    raise RuntimeError("MAX не вернул ссылку на видео.")
                                url = info.url
                                ext = ext_from_url(url, ".mp4")
                                filename = (
                                    f"{ms_to_stamp(message.time)}_"
                                    f"msg-{message.id}_video-{attach.video_id}{ext}"
                                )

                            elif isinstance(attach, FileAttachment):
                                kind = "file"
                                attach_id = attach.file_id
                                info = await client.get_file_by_id(
                                    chat_id=chat.id,
                                    message_id=message.id,
                                    file_id=attach.file_id,
                                )
                                if info is None or not info.url:
                                    raise RuntimeError("MAX не вернул ссылку на файл.")
                                url = info.url
                                expected_size = attach.size
                                original = safe_name(
                                    attach.name, f"file-{attach.file_id}"
                                )
                                filename = (
                                    f"{ms_to_stamp(message.time)}_msg-{message.id}_"
                                    f"{original}"
                                )

                            elif isinstance(attach, AudioAttachment):
                                if not attach.url:
                                    raise ValueError("Нет ссылки на аудио")
                                kind = "audio"
                                url = attach.url
                                attach_id = attach.audio_id or n
                                ext = ext_from_url(url, ".ogg")
                                filename = (
                                    f"{ms_to_stamp(message.time)}_"
                                    f"msg-{message.id}_audio-{attach_id}{ext}"
                                )
                            else:
                                continue


                            key = f"{message.id}:{kind}:{attach_id}:{origin}"
                            dest = dirs[kind] / safe_name(
                                filename, key.replace(":", "_")
                            )

                            dims=(attach.width,attach.height) if kind=="photo" else None
                            row=manifest.records.get(key,{})
                            if dims:
                                old=next((dest.with_suffix(e) for e in ('.webp','.jpg','.jpeg','.png','.gif','.avif','.bmp') if valid(dest.with_suffix(e),None,dims,row)),None)
                                if old:
                                    stats.skipped+=1
                                    continue
                            if valid(dest,expected_size,dims,row):
                                stats.skipped+=1
                                continue
                            size,actual_dest=await save_media(http,url,dest,expected_size,dims)
                            digest=checksum(actual_dest)






















                            manifest.append(
                                {
                                    "key": key,
                                    "status": "ok",
                                    "message_id": message.id,
                                    "message_time": message.time,
                                    "type": kind,
                                    "origin": origin,
                                    "path": str(actual_dest.relative_to(out_dir)),
                                    "bytes": size,
                                    "sha256":digest,
                                }
                            )
                            stats.downloaded+=1
                            stats.bytes+=size
                            self.worker_events.put(
                                (
                                    "download_progress",
                                    {
                                        "status": f"Скачано: {actual_dest.name}",
                                        "stats": stats,
                                    },
                                )
                            )

                        except Exception as exc:
                            stats.failed += 1
                            with errors_file.open("a", encoding="utf-8") as f:
                                f.write(
                                    f"{datetime.now().isoformat(timespec='seconds')} | "
                                    f"message={getattr(message, 'id', '?')} | "
                                    f"type={kind or type(attach).__name__} | {reason(exc)}\n"
                                )

                oldest = min(
                    (m.time for m in new_messages if getattr(m, "time", None)),
                    default=None,
                )
                if oldest is None or (self.lo and oldest < self.lo):
                    break

                next_from = oldest - 1
                if from_time is not None and next_from >= from_time:
                    break
                from_time = next_from




        return stats, out_dir

    def open_output_folder(self):
        if not self.output_dir:
            return
        path = str(self.output_dir)
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                os.system(f'open "{path}"')
            else:
                os.system(f'xdg-open "{path}"')
        except Exception as exc:
            messagebox.showerror("Папка", str(exc), parent=self)

    def on_close(self):
        self._closing = True
        try:
            if self.client is not None:
                # Клиент работает в worker event loop, поэтому здесь просто
                # завершаем UI; ОС закроет соединение процесса.
                pass
        finally:
            self.destroy()


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        check_runtime()
        sys.exit(0)
    from releases import launch
    launch(STATE_DIR.parent)
    try:
        app = WizardApp()
        app.mainloop()
    except Exception as exc:
        try:
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror(APP_NAME, str(exc))
            root.destroy()
        except Exception:
            raise
