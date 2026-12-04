# D:\Python\farsi\app.py
"""Dark Tkinter chat surface for the local Persian assistant.

Layout follows the reference the user picked: recent chats on the left, settings
at the bottom of that column, right-to-left text, and a thinking switch beside
the composer. Answers come from a child process so a heavy corpus can never trap
the interface: there is a deadline, a cancel button, and exit always asks rather
than blocks.
"""
from __future__ import annotations

import json
import queue
import sqlite3
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk

from agent.config import (STATE_DIR, assert_writable, child_env, ensure_dirs,
                          get_logger)
from agent.errors import AgentError

from . import compose, context, frames, lexicon, session

log = get_logger("farsi.app")

SETTINGS_PATH = STATE_DIR / "ui.json"
PACKAGE_PARENT = Path(__file__).resolve().parent.parent
CREATE_NO_WINDOW = 0x08000000
RLM = "\u200f"
FA_DIGITS = "۰۱۲۳۴۵۶۷۸۹"
SIDEBAR_WIDTH = 250
POLL_MS = 120

BG = "#1f2023"
PANEL = "#17181a"
FIELD = "#2a2b2f"
FG = "#ececf1"
MUTED = "#9a9ba3"
ACCENT = "#4f8cff"
LINE = "#33343a"

DEFAULT_SETTINGS = {
    "font_size": 11,
    "history_turns": 12,
    "auto_answer": False,
    "thinking_default": False,
    "answer_timeout": 25,
    "last_session": 0,
}

REASONS = {
    "corpus-too-small": "هنوز متن کافی نخوانده‌ام.",
    "no-known-content-word": "واژهٔ اصلی را در آموخته‌هایم پیدا نکردم.",
    "no-frames-for-topic": "برای این موضوع اسکلت کافی ندارم.",
    "only-known-sentences": "فقط جملهٔ تکراری پیکره پیدا شد؛ جملهٔ نو نساختم.",
    "all-excluded": "همهٔ نامزدهای این دور رد شده‌اند؛ متن دیگری بده.",
}


def fa_digits(value) -> str:
    return "".join(FA_DIGITS[int(ch)] if ch.isdigit() else ch for ch in str(value))


def load_settings() -> dict:
    ensure_dirs()
    data = dict(DEFAULT_SETTINGS)
    try:
        stored = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return data
    for key in DEFAULT_SETTINGS:
        if key in stored:
            data[key] = stored[key]
    return data


def save_settings(data: dict) -> None:
    ensure_dirs()
    target = assert_writable(Path(SETTINGS_PATH))
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                      encoding="utf-8")


class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.settings = load_settings()
        self.db = session.connect()
        self.events: queue.Queue = queue.Queue()
        self.busy = False
        self.proc = None
        self.job = 0
        self.started = 0.0
        self.stop_reason = ""
        self.current_id = 0
        self.offer_id = None
        self.candidates: list[dict] = []
        self.rejected: set[str] = set()
        self.pending_text = ""
        self.rows: list[dict] = []
        self.thinking = tk.BooleanVar(value=bool(self.settings["thinking_default"]))
        self.status = tk.StringVar(value="آماده")
        self._style()
        self._build()
        self._reload_sessions()
        self.root.after(POLL_MS, self._poll)
        self.root.protocol("WM_DELETE_WINDOW", self._close)

    def _font(self, delta: int = 0, bold: bool = False) -> tuple:
        size = max(8, int(self.settings["font_size"]) + delta)
        return ("Tahoma", size, "bold") if bold else ("Tahoma", size)

    def _style(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        self.root.configure(bg=BG)
        style.configure("TFrame", background=BG)
        style.configure("Side.TFrame", background=PANEL)
        style.configure("TLabel", background=BG, foreground=FG, font=self._font())
        style.configure("Side.TLabel", background=PANEL, foreground=MUTED,
                        font=self._font(-1))
        style.configure("TButton", background=FIELD, foreground=FG,
                        font=self._font(), borderwidth=0, focusthickness=0,
                        padding=(10, 7))
        style.map("TButton", background=[("active", LINE)])
        style.configure("Accent.TButton", background=ACCENT, foreground="#ffffff")
        style.map("Accent.TButton", background=[("active", "#3d78e0")])
        style.configure("TCheckbutton", background=BG, foreground=MUTED,
                        font=self._font(-1))
        style.map("TCheckbutton", background=[("active", BG)])

    def _build(self) -> None:
        self.root.title("دستیار فارسی")
        self.root.geometry("1040x680")
        self.root.minsize(860, 520)
        self.root.columnconfigure(1, weight=1)
        self.root.rowconfigure(0, weight=1)

        side = ttk.Frame(self.root, style="Side.TFrame", width=SIDEBAR_WIDTH)
        side.grid(row=0, column=0, sticky="ns")
        side.grid_propagate(False)
        side.rowconfigure(2, weight=1)
        side.columnconfigure(0, weight=1)

        ttk.Label(side, text="گفت‌وگوها", style="Side.TLabel").grid(
            row=0, column=0, sticky="ew", padx=12, pady=(14, 6))
        ttk.Button(side, text="＋ گفت‌وگوی تازه", command=self.new_chat).grid(
            row=1, column=0, sticky="ew", padx=10, pady=(0, 8))

        self.list = tk.Listbox(side, bg=PANEL, fg=FG, bd=0, activestyle="none",
                               selectbackground=FIELD, selectforeground=FG,
                               highlightthickness=0, justify="right",
                               font=self._font(), exportselection=False)
        self.list.grid(row=2, column=0, sticky="nsew", padx=6)
        self.list.bind("<<ListboxSelect>>", self._pick)
        self.list.bind("<Double-Button-1>", self._rename)

        bottom = ttk.Frame(side, style="Side.TFrame")
        bottom.grid(row=3, column=0, sticky="ew", padx=10, pady=10)
        bottom.columnconfigure(0, weight=1)
        ttk.Button(bottom, text="حذف گفت‌وگو", command=self.delete_chat).grid(
            row=0, column=0, sticky="ew", pady=(0, 6))
        ttk.Button(bottom, text="⚙ تنظیمات", command=self.open_settings).grid(
            row=1, column=0, sticky="ew")

        main = ttk.Frame(self.root)
        main.grid(row=0, column=1, sticky="nsew")
        main.columnconfigure(0, weight=1)
        main.rowconfigure(1, weight=1)

        head = ttk.Frame(main)
        head.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 6))
        head.columnconfigure(0, weight=1)
        self.title_label = ttk.Label(head, text="گفت‌وگوی تازه", font=self._font(2))
        self.title_label.grid(row=0, column=0, sticky="w")
        ttk.Label(head, textvariable=self.status, style="Side.TLabel").grid(
            row=0, column=1, sticky="e")

        body = ttk.Frame(main)
        body.grid(row=1, column=0, sticky="nsew", padx=16)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)
        self.log = tk.Text(body, bg=BG, fg=FG, bd=0, wrap="word",
                           font=self._font(), padx=6, pady=6, spacing1=3,
                           spacing3=6, insertwidth=0, highlightthickness=0)
        self.log.grid(row=0, column=0, sticky="nsew")
        bar = tk.Scrollbar(body, command=self.log.yview, bg=FIELD, troughcolor=BG,
                           bd=0, activebackground=LINE, width=10)
        bar.grid(row=0, column=1, sticky="ns")
        self.log.configure(yscrollcommand=bar.set)
        self.log.tag_configure("user", justify="right", foreground=FG,
                               font=self._font(0, bold=True))
        self.log.tag_configure("assistant", justify="right", foreground=FG)
        self.log.tag_configure("system", justify="right", foreground=MUTED)
        self.log.tag_configure("trace", justify="right", foreground=ACCENT)
        self._lock_log()

        self.choices = ttk.Frame(main)
        self.choices.grid(row=2, column=0, sticky="ew", padx=16, pady=6)

        composer = ttk.Frame(main)
        composer.grid(row=3, column=0, sticky="ew", padx=16, pady=(4, 16))
        composer.columnconfigure(0, weight=1)
        self.entry = tk.Entry(composer, bg=FIELD, fg=FG, bd=0, justify="right",
                              font=self._font(1), insertbackground=FG,
                              highlightthickness=1, highlightbackground=LINE,
                              highlightcolor=ACCENT)
        self.entry.grid(row=0, column=0, sticky="ew", ipady=9, padx=(0, 8))
        self.entry.bind("<Return>", self.send)
        self.send_button = ttk.Button(composer, text="بگو", style="Accent.TButton",
                                      command=self.send)
        self.send_button.grid(row=0, column=1)
        self.cancel_button = ttk.Button(composer, text="لغو", command=self.cancel)
        self.cancel_button.grid(row=0, column=2, padx=(6, 0))
        self.cancel_button.state(["disabled"])
        ttk.Checkbutton(composer, text="حالت تفکر", variable=self.thinking).grid(
            row=1, column=0, sticky="w", pady=(8, 0))
        self.entry.focus_set()
        self.root.bind("<Control-n>", lambda event: self.new_chat())
        self.root.bind("<Escape>", lambda event: self.cancel())
        self._rtl(self.log, self.entry)

    def _rtl(self, *widgets) -> None:
        for widget in widgets:
            try:
                widget.configure(direction="rtl")
            except tk.TclError:
                continue

    def _lock_log(self) -> None:
        self.log.bind("<Key>", self._guard_key)
        for seq in ("<Control-v>", "<Control-x>", "<BackSpace>", "<Delete>"):
            self.log.bind(seq, lambda event: "break")
        self.log.bind("<Control-a>", self._select_all)

    def _guard_key(self, event) -> str | None:
        if event.state & 0x4:
            return None
        if event.keysym in ("Up", "Down", "Left", "Right", "Home", "End",
                            "Prior", "Next"):
            return None
        return "break"

    def _select_all(self, event=None) -> str:
        self.log.tag_add("sel", "1.0", "end-1c")
        return "break"

    def _write(self, text: str, tag: str) -> None:
        self.log.insert("end", RLM + str(text) + "\n", tag)
        self.log.see("end")

    def _clear_log(self) -> None:
        self.log.delete("1.0", "end")

    def _reload_sessions(self, *, reopen: bool = True) -> None:
        self.rows = session.list_sessions(self.db)
        self.list.delete(0, "end")
        for row in self.rows:
            mark = "🧠 " if row["mode"] == "learn" else ""
            self.list.insert("end", f"{mark}{row['title']}")
        ids = [row["id"] for row in self.rows]
        if not ids:
            created = session.create_session(self.db)
            self.settings["last_session"] = created["id"]
            save_settings(self.settings)
            self._reload_sessions()
            return
        if reopen:
            wanted = int(self.settings.get("last_session") or 0)
            target = wanted if wanted in ids else ids[0]
        else:
            target = self.current_id if self.current_id in ids else ids[0]
        self.list.selection_clear(0, "end")
        self.list.selection_set(ids.index(target))
        if reopen:
            self._open(target)
        else:
            self.title_label.configure(
                text=session.get_session(self.db, target)["title"])

    def _pick(self, event=None) -> None:
        picked = self.list.curselection()
        if not picked or self.busy:
            return
        row = self.rows[picked[0]]
        if row["id"] != self.current_id:
            self._open(row["id"])

    def _open(self, session_id: int) -> None:
        self.current_id = int(session_id)
        self.offer_id = None
        self.candidates = []
        self.rejected.clear()
        self._clear_choices()
        self._clear_log()
        info = session.get_session(self.db, self.current_id)
        self.title_label.configure(text=info["title"])
        turns = session.history(self.db, self.current_id,
                                limit=int(self.settings["history_turns"]))
        if not turns:
            self._write("هنوز چیزی نگفته‌ای. یک جمله بنویس تا شروع کنیم.", "system")
        for item in turns:
            tag = "user" if item["role"] == "user" else "assistant"
            prefix = "شما: " if tag == "user" else "دستیار: "
            self._write(prefix + item["text"], tag)
        self.settings["last_session"] = self.current_id
        save_settings(self.settings)

    def new_chat(self) -> None:
        if self.busy:
            return
        created = session.create_session(self.db)
        self.settings["last_session"] = created["id"]
        save_settings(self.settings)
        self._reload_sessions()

    def _rename(self, event=None) -> None:
        picked = self.list.curselection()
        if not picked or self.busy:
            return
        row = self.rows[picked[0]]
        title = simpledialog.askstring("نام گفت‌وگو", "نام تازه:",
                                       initialvalue=row["title"], parent=self.root)
        if title:
            session.rename_session(self.db, row["id"], title)
            self._reload_sessions()

    def delete_chat(self) -> None:
        if self.busy or not self.current_id:
            return
        confirmed = messagebox.askyesno(
            "حذف گفت‌وگو",
            "این گفت‌وگو و همهٔ پیام‌هایش پاک می‌شود و بازگشتی ندارد. ادامه می‌دهی؟",
            parent=self.root,
        )
        if not confirmed:
            return
        session.delete_session(self.db, self.current_id)
        self.current_id = 0
        self.settings["last_session"] = 0
        save_settings(self.settings)
        self._reload_sessions()

    def _clear_choices(self) -> None:
        for child in self.choices.winfo_children():
            child.destroy()

    def _show_choices(self) -> None:
        self._clear_choices()
        if not self.candidates:
            return
        if len(self.candidates) == 1:
            ttk.Button(self.choices, text="خوب بود",
                       command=lambda: self._rate(scores={1: 5.0})).pack(side="right", padx=4)
            ttk.Button(self.choices, text="بد بود",
                       command=lambda: self._rate(scores={1: 1.0})).pack(side="right", padx=4)
            return
        for item in self.candidates:
            position = int(item["position"])
            ttk.Button(self.choices, text=f"گزینه {fa_digits(position)}",
                       command=lambda p=position: self._rate(choice=p)).pack(side="right", padx=4)
        ttk.Button(self.choices, text="رد هر دو",
                   command=self._reject_both).pack(side="right", padx=4)

    def _rate(self, *, choice=None, scores=None) -> None:
        if self.offer_id is None:
            return
        tdb = fdb = ldb = None
        try:
            tdb, fdb, ldb = compose.connect(), frames.connect(), lexicon.connect()
            compose.rate(tdb, fdb, ldb, self.offer_id, choice=choice, scores=scores)
        except (AgentError, sqlite3.Error, OSError) as exc:
            self.status.set("ثبت نشد")
            self._write("ثبت بازخورد ناموفق: " + str(exc), "system")
            return
        finally:
            for db in (tdb, fdb, ldb):
                if db is not None:
                    db.close()
        self._clear_choices()
        self.offer_id = None
        self.candidates = []
        self.status.set("بازخورد ثبت شد")

    def _reject_both(self) -> None:
        if self.offer_id is None:
            return
        scores = {int(item["position"]): 1.0 for item in self.candidates}
        for item in self.candidates:
            key = str(item.get("fkey") or "")
            if key:
                self.rejected.add(key)
        self._rate(scores=scores)
        self.status.set("دنبال جواب دیگر...")
        self._start_answer(self.pending_text)

    def send(self, event=None) -> None:
        if self.busy:
            self._write("صبر کن پاسخ قبلی تمام شود، یا لغوش کن.", "system")
            return
        text = self.entry.get().strip()
        if not text or not self.current_id:
            return
        self.entry.delete(0, "end")
        resolved = context.resolve(self.db, self.current_id, text)
        session.add_message(self.db, self.current_id, "user", text,
                            meta={"anchor": resolved["anchor"]})
        self._write("شما: " + text, "user")
        self._clear_choices()
        self.pending_text = resolved["text"]
        if resolved["used"] and self.thinking.get():
            self._write("ردپا: زمینه از پیام قبلی گرفته شد → " + resolved["anchor"],
                        "trace")
        self._reload_sessions(reopen=False)
        self._start_answer(resolved["text"])

    def _start_answer(self, text: str) -> None:
        self.busy = True
        self.job += 1
        self.stop_reason = ""
        self.started = time.time()
        self.send_button.state(["disabled"])
        self.cancel_button.state(["!disabled"])
        self.status.set("در حال ساخت پاسخ...")
        argv = [sys.executable, "-u", "-m", "farsi.answer", "--text", text,
                "--exclude", json.dumps(sorted(self.rejected), ensure_ascii=False)]
        try:
            self.proc = subprocess.Popen(
                argv, cwd=str(PACKAGE_PARENT), env=child_env(),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                encoding="utf-8", errors="replace",
                creationflags=CREATE_NO_WINDOW)
        except OSError as exc:
            log.warning("answer service failed to start: %s", exc)
            self._write("سرویس پاسخ اجرا نشد: " + str(exc), "system")
            self.status.set("خطا")
            self._finish()
            return
        threading.Thread(target=self._reader, args=(self.proc, self.job),
                         daemon=True).start()

    def _reader(self, proc, job: int) -> None:
        out, err = proc.communicate()
        self.events.put({"job": job, "out": out or "", "err": err or ""})

    def _stop_child(self) -> None:
        proc = self.proc
        if proc is None or proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()

    def cancel(self) -> None:
        if not self.busy:
            return
        self.stop_reason = "user"
        self.status.set("در حال لغو...")
        self._stop_child()

    def _finish(self) -> None:
        self.busy = False
        self.proc = None
        self.send_button.state(["!disabled"])
        self.cancel_button.state(["disabled"])

    def _poll(self) -> None:
        if self.busy and self.proc is not None:
            limit = float(self.settings["answer_timeout"])
            if time.time() - self.started > limit:
                self.stop_reason = "timeout"
                self._stop_child()
        try:
            while True:
                event = self.events.get_nowait()
                if event["job"] != self.job:
                    continue
                self._handle(event)
                self._finish()
        except queue.Empty:
            pass
        self.root.after(POLL_MS, self._poll)

    def _handle(self, event: dict) -> None:
        if self.stop_reason:
            if self.stop_reason == "timeout":
                limit = fa_digits(int(self.settings["answer_timeout"]))
                self._write(f"دستیار: بیش از {limit} ثانیه طول کشید و لغو کردم. "
                            "این درخواست روی پیکرهٔ بزرگ سنگین بود؛ کوتاه‌ترش کن "
                            "یا مهلت را در تنظیمات بالا ببر.", "system")
                self.status.set("لغو شد (مهلت)")
            else:
                self._write("دستیار: لغو شد.", "system")
                self.status.set("لغو شد")
            self.stop_reason = ""
            return
        payload = None
        # The child prints one JSON line; anything else is log noise.
        for line in reversed((event["out"] or "").splitlines()):
            if line.strip().startswith("{"):
                try:
                    payload = json.loads(line)
                except ValueError:
                    payload = None
                break
        if payload is None:
            detail = (event["err"] or event["out"] or "خروجی نامعتبر").strip()
            self._write("سرویس پاسخ خروجی نداد: " + detail[:300], "system")
            self.status.set("خطا")
            return
        if not payload.get("ok"):
            self._write("خطا: " + str(payload.get("detail") or "-"), "system")
            self.status.set("خطا")
            return
        if payload.get("kind") == "smalltalk":
            self._store_reply(str(payload.get("reply") or ""), {"kind": "reply"})
            return
        self._show_report(payload.get("report") or {})

    def _store_reply(self, text: str, meta: dict) -> None:
        self._write("دستیار: " + text, "assistant")
        session.add_message(self.db, self.current_id, "assistant", text, meta=meta)
        self.status.set("آماده")

    def _show_report(self, report: dict) -> None:
        candidates = report.get("candidates") or []
        self.candidates = candidates
        self.offer_id = report.get("offer_id")
        if self.thinking.get():
            seen = report.get("seen") or {}
            self._write(
                f"ردپا: موضوع «{report.get('topic') or '-'}» | "
                f"دلیل «{report.get('reason') or '-'}» | "
                f"اسکلت‌ها {fa_digits(seen.get('frames', 0))}، "
                f"ساخته‌ها {fa_digits(seen.get('rendered', 0))}", "trace")
        if not candidates:
            reason = REASONS.get(str(report.get("reason") or ""),
                                 "پاسخ مناسبی پیدا نشد.")
            self._store_reply(reason, {"kind": "reply"})
            self.status.set("جوابی نبود")
            return
        auto = bool(report.get("auto")) or bool(self.settings["auto_answer"])
        shown = candidates[:1] if auto else candidates
        for index, item in enumerate(shown, start=1):
            prefix = "دستیار: " if auto else f"{fa_digits(index)}. "
            self._write(prefix + str(item.get("text") or ""), "assistant")
            if self.thinking.get():
                self._write(f"ردپا: اسکلت {item.get('fkey')} | "
                            f"امتیاز {item.get('score')}", "trace")
        answer = str(shown[0].get("text") or "")
        session.add_message(self.db, self.current_id, "assistant", answer,
                            meta={"offer_id": self.offer_id,
                                  "candidates": len(candidates)})
        self.candidates = shown if auto else candidates
        self._show_choices()
        self.status.set("آماده")

    def open_settings(self) -> None:
        window = tk.Toplevel(self.root)
        window.title("تنظیمات")
        window.configure(bg=BG)
        window.transient(self.root)
        window.resizable(False, False)
        font_size = tk.IntVar(value=int(self.settings["font_size"]))
        turns = tk.IntVar(value=int(self.settings["history_turns"]))
        timeout = tk.IntVar(value=int(self.settings["answer_timeout"]))
        auto = tk.BooleanVar(value=bool(self.settings["auto_answer"]))
        think = tk.BooleanVar(value=bool(self.settings["thinking_default"]))
        rows = [
            ("اندازهٔ قلم", 9, 18, font_size),
            ("شمار نوبت‌های زمینه", 2, 30, turns),
            ("مهلت پاسخ (ثانیه)", 5, 120, timeout),
        ]
        for index, (label, low, high, variable) in enumerate(rows):
            tk.Label(window, text=label, bg=BG, fg=FG, font=self._font()).grid(
                row=index, column=1, sticky="e", padx=14, pady=8)
            tk.Spinbox(window, from_=low, to=high, width=6, textvariable=variable,
                       bg=FIELD, fg=FG, bd=0, justify="center").grid(
                row=index, column=0, sticky="w", padx=14, pady=8)
        tk.Checkbutton(window, text="پاسخ خودکار بدون پرسیدن", variable=auto,
                       bg=BG, fg=FG, selectcolor=FIELD, activebackground=BG,
                       activeforeground=FG, font=self._font()).grid(
            row=3, column=0, columnspan=2, sticky="e", padx=14, pady=6)
        tk.Checkbutton(window, text="حالت تفکر پیش‌فرض روشن", variable=think,
                       bg=BG, fg=FG, selectcolor=FIELD, activebackground=BG,
                       activeforeground=FG, font=self._font()).grid(
            row=4, column=0, columnspan=2, sticky="e", padx=14, pady=6)

        def apply() -> None:
            self.settings.update({
                "font_size": int(font_size.get()),
                "history_turns": int(turns.get()),
                "answer_timeout": int(timeout.get()),
                "auto_answer": bool(auto.get()),
                "thinking_default": bool(think.get()),
            })
            save_settings(self.settings)
            self.thinking.set(bool(think.get()))
            self._apply_fonts()
            window.destroy()
            self.status.set("تنظیمات ذخیره شد")

        ttk.Button(window, text="ذخیره", style="Accent.TButton",
                   command=apply).grid(row=5, column=0, columnspan=2,
                                       sticky="ew", padx=14, pady=14)

    def _apply_fonts(self) -> None:
        self.log.configure(font=self._font())
        self.entry.configure(font=self._font(1))
        self.list.configure(font=self._font())
        self.title_label.configure(font=self._font(2))
        self._style()

    def _close(self) -> None:
        if self.busy:
            confirmed = messagebox.askyesno(
                "خروج",
                "پاسخ هنوز در جریان است. خارج می‌شوی؟ کارِ نیمه‌تمام می‌ماند.",
                parent=self.root,
            )
            if not confirmed:
                return
            self.stop_reason = "user"
            self._stop_child()
        save_settings(self.settings)
        self.db.close()
        self.root.destroy()


def main() -> int:
    root = tk.Tk()
    App(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())