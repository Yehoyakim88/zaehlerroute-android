#!/usr/bin/env python3
"""Zählerjagd Protokollgenerator – Protokoll-PDF einlesen, korrigieren, mit Anmerkungen neu erzeugen."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import pg_core as core

HERE = Path(__file__).resolve().parent
LOGO = HERE / "logo.png"
DRAFT = core.APP_DIR / "entwurf.txt"
MAC = sys.platform == "darwin"
MOD = "Command" if MAC else "Control"
MODTXT = "⌘" if MAC else "Strg+"
BLUE = "#0156BE"


def open_file(path: Path) -> None:
    try:
        if MAC:
            subprocess.Popen(["open", str(path)])
        elif os.name == "nt":
            os.startfile(str(path))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except Exception:  # noqa: BLE001
        pass


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(core.APP_NAME)
        self.geometry("1100x760")
        self.minsize(760, 480)
        self.cfg = core.load_config()
        self._busy = False
        self._after_id = None
        self._build()
        self._load_draft()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------------ Oberfläche
    def _build(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam" if not MAC else "aqua")
        except tk.TclError:
            pass
        style.configure("Accent.TButton", font=("Helvetica", 13, "bold"))

        head = tk.Frame(self, bg=BLUE)
        head.pack(fill="x")
        try:
            self._logo = tk.PhotoImage(file=str(LOGO)).subsample(6, 6)
            tk.Label(head, image=self._logo, bg=BLUE).pack(side="left", padx=(12, 6), pady=6)
        except Exception:  # noqa: BLE001
            self._logo = None
        tk.Label(head, text=core.APP_NAME, bg=BLUE, fg="white", font=("Helvetica", 18, "bold")).pack(side="left", pady=10)

        bar = ttk.Frame(self, padding=(10, 8, 10, 4))
        bar.pack(fill="x")
        self.btns = [
            ttk.Button(bar, text="📂 PDF einlesen …", command=self.read_pdf),
            ttk.Button(bar, text="📄 PDF exportieren …", style="Accent.TButton", command=self.export_pdf),
            ttk.Button(bar, text="✎ Anmerkung …", command=self.note_dialog),
            ttk.Button(bar, text="✓ Prüfen", command=self.check_text),
        ]
        for b in self.btns:
            b.pack(side="left", padx=(0, 6))
        ttk.Button(bar, text="⚙ Einstellungen", command=self.settings_dialog).pack(side="right")
        ttk.Button(bar, text="Vorlage", command=self.insert_template).pack(side="right", padx=6)

        hint = ("Text bearbeiten: Je Haus eine Zeile „Nr | Straße und Hausnummer | Status | Uhrzeit | Anmerkung“. "
                "Status: Erledigt · SAK hinterlegt · Terminkarte hinterlegt · Nicht abgelesen – Grund · Offen. "
                "Häuser mit Anmerkung erhalten im PDF die Markierung *1), *2) … – der Text steht im Abschnitt "
                "„Anmerkungen“ am Schluss.")
        ttk.Label(self, text=hint, wraplength=1060, foreground="#555", padding=(10, 0, 10, 6)).pack(fill="x")

        body = ttk.Frame(self, padding=(10, 0, 10, 0))
        body.pack(fill="both", expand=True)
        mono = ("Menlo", 13) if MAC else ("Consolas", 11) if os.name == "nt" else ("DejaVu Sans Mono", 10)
        self.txt = tk.Text(body, wrap="none", undo=True, maxundo=-1, font=mono, padx=8, pady=6,
                           relief="solid", borderwidth=1, highlightthickness=0)
        ys = ttk.Scrollbar(body, orient="vertical", command=self.txt.yview)
        xs = ttk.Scrollbar(body, orient="horizontal", command=self.txt.xview)
        self.txt.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        self.txt.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)
        self.txt.tag_configure("head", foreground=BLUE, font=(mono[0], mono[1], "bold"))
        self.txt.tag_configure("note", background="#FFF3E0")
        self.txt.bind("<<Modified>>", self._on_modified)

        foot = ttk.Frame(self, padding=(10, 6))
        foot.pack(fill="x")
        self.v_open = tk.BooleanVar(value=self.cfg.get("open_after_export", True))
        ttk.Checkbutton(foot, text="PDF nach dem Export öffnen", variable=self.v_open).pack(side="right")
        self.status = ttk.Label(foot, text="Bereit.", foreground="#333")
        self.status.pack(side="left", fill="x", expand=True)

        for key, fn in (("o", self.read_pdf), ("e", self.export_pdf), ("s", self.export_pdf), ("k", self.note_dialog)):
            try:
                self.bind_all(f"<{MOD}-{key}>", lambda e, f=fn: (f(), "break")[1])
            except tk.TclError:
                pass

    def say(self, msg: str, kind: str = "") -> None:
        self.status.configure(text=msg, foreground={"ok": "#2E7D32", "err": "#C8102E"}.get(kind, "#333"))

    # ------------------------------------------------------------------ Text
    def get_text(self) -> str:
        return self.txt.get("1.0", "end-1c")

    def set_text(self, text: str, keep_view: bool = False) -> None:
        y = self.txt.yview()[0]
        pos = self.txt.index("insert")
        self.txt.edit_separator()
        self.txt.delete("1.0", "end")
        self.txt.insert("1.0", text)
        self.txt.edit_separator()
        if keep_view:
            self.txt.mark_set("insert", pos)
            self.txt.yview_moveto(y)
        else:
            self.txt.mark_set("insert", "1.0")
            self.txt.yview_moveto(0)
        self._highlight()

    def _on_modified(self, _e=None) -> None:
        if not self.txt.edit_modified():
            return
        self.txt.edit_modified(False)
        if self._after_id:
            self.after_cancel(self._after_id)
        self._after_id = self.after(600, self._idle)

    def _idle(self) -> None:
        self._after_id = None
        self._highlight()
        self._save_draft()

    def _highlight(self) -> None:
        text = self.get_text()
        self.txt.tag_remove("head", "1.0", "end")
        self.txt.tag_remove("note", "1.0", "end")
        lines = text.split("\n")
        for i, ln in enumerate(lines):
            if i > 0 and core.is_heading(ln):
                self.txt.tag_add("head", f"{i + 1}.0", f"{i + 1}.end")
        for i in core.house_line_numbers(text):
            if core.parse_house_row(lines[i])["note"]:
                self.txt.tag_add("note", f"{i + 1}.0", f"{i + 1}.end")

    def _load_draft(self) -> None:
        try:
            t = DRAFT.read_text("utf-8")
        except Exception:  # noqa: BLE001
            t = ""
        if t.strip():
            self.set_text(t)
            self.say("Letzten Stand geladen. Mit „PDF einlesen“ ein Protokoll öffnen oder den Text weiter bearbeiten.")
        else:
            self.say("Mit „📂 PDF einlesen …“ ein Ableseprotokoll öffnen – oder „Vorlage“ für ein leeres Protokoll.")
        self.txt.edit_reset()
        self.txt.edit_modified(False)

    def _save_draft(self) -> None:
        try:
            core.APP_DIR.mkdir(parents=True, exist_ok=True)
            DRAFT.write_text(self.get_text(), "utf-8")
        except Exception:  # noqa: BLE001
            pass

    def _on_close(self) -> None:
        self._save_draft()
        self.cfg["open_after_export"] = bool(self.v_open.get())
        core.save_config(self.cfg)
        self.destroy()

    def _confirm_replace(self) -> bool:
        return not self.get_text().strip() or messagebox.askyesno(
            core.APP_NAME, "Den aktuellen Text ersetzen?\n\n(Rückgängig geht danach mit " + MODTXT + "Z.)", parent=self)

    def insert_template(self) -> None:
        if self._confirm_replace():
            self.set_text(core.TEMPLATE)
            self.say("Vorlage eingefügt – Werte anpassen und „PDF exportieren“.")

    # ------------------------------------------------------------------ PDF einlesen
    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for b in self.btns:
            b.configure(state="disabled" if busy else "normal")
        self.configure(cursor="watch" if busy else "")

    def read_pdf(self) -> None:
        if self._busy:
            return
        path = filedialog.askopenfilename(parent=self, title="Ableseprotokoll (PDF) auswählen",
                                          initialdir=self.cfg.get("last_dir") or str(Path.home() / "Documents"),
                                          filetypes=[("PDF", "*.pdf *.PDF")])
        if not path:
            return
        self.cfg["last_dir"] = str(Path(path).parent)
        self._set_busy(True)
        self.say(f"Lese „{Path(path).name}“ … (fremde PDFs liest Claude aus, das dauert meist 10–40 Sekunden)")

        def work():
            try:
                text, src = core.read_pdf(self.cfg, Path(path))
                self.after(0, lambda: self._read_done(path, text, src))
            except Exception as e:  # noqa: BLE001
                msg = str(e)
                self.after(0, lambda: self._read_failed(msg))

        threading.Thread(target=work, daemon=True).start()

    def _read_done(self, path: str, text: str, src: str) -> None:
        self._set_busy(False)
        if not self._confirm_replace():
            self.say("Einlesen abgebrochen – Text unverändert.")
            return
        self.set_text(text)
        self._save_draft()
        n = len(core.house_rows(text))
        how = "ohne Internet (Originaltext im PDF)" if src == "eingebettet" else "mit Claude – bitte Werte kurz prüfen"
        self.say(f"„{Path(path).name}“ eingelesen {how}: {n} Häuser.", "ok")

    def _read_failed(self, msg: str) -> None:
        self._set_busy(False)
        self.say("Einlesen fehlgeschlagen.", "err")
        messagebox.showerror(core.APP_NAME, msg, parent=self)

    # ------------------------------------------------------------------ Prüfen & Export
    def check_text(self) -> None:
        w = core.check(self.get_text())
        if not w:
            rows = core.house_rows(self.get_text())
            n = len(core.number_notes(rows))
            self.say(f"Alles in Ordnung: {len(rows)} Häuser, {n} Anmerkung(en).", "ok")
        else:
            self.say(f"{len(w)} Hinweis(e) gefunden.", "err")
            messagebox.showwarning(core.APP_NAME, "\n".join(w[:15]) + ("\n…" if len(w) > 15 else ""), parent=self)

    def export_pdf(self) -> None:
        if self._busy:
            return
        text = self.get_text()
        if not text.strip():
            messagebox.showinfo(core.APP_NAME, "Der Text ist leer. Zuerst ein PDF einlesen oder die Vorlage einfügen.", parent=self)
            return
        w = core.check(text)
        if w and not messagebox.askyesno(core.APP_NAME, "Hinweise zum Text:\n\n" + "\n".join(w[:10])
                                         + ("\n…" if len(w) > 10 else "") + "\n\nPDF trotzdem erzeugen?", parent=self):
            return
        path = filedialog.asksaveasfilename(parent=self, title="PDF-Protokoll speichern unter",
                                            initialdir=self.cfg.get("export_dir") or self.cfg.get("last_dir")
                                            or str(Path.home() / "Documents"),
                                            initialfile=core.default_filename(text), defaultextension=".pdf",
                                            filetypes=[("PDF", "*.pdf")])
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        self.cfg["export_dir"] = str(Path(path).parent)
        core.save_config(self.cfg)
        try:
            core.write_pdf(text, Path(path), LOGO)
        except Exception as e:  # noqa: BLE001
            self.say("PDF erstellen fehlgeschlagen.", "err")
            messagebox.showerror(core.APP_NAME, str(e), parent=self)
            return
        self.say(f"PDF gespeichert: {path}", "ok")
        if self.v_open.get():
            open_file(Path(path))

    # ------------------------------------------------------------------ Anmerkung
    def note_dialog(self) -> None:
        text = self.get_text()
        rows = core.house_rows(text)
        if not rows:
            messagebox.showinfo(core.APP_NAME, "Im Text gibt es noch keine Tabelle „HÄUSER IM EINZELNEN“.", parent=self)
            return
        line_nos = core.house_line_numbers(text)
        cur_line = int(self.txt.index("insert").split(".")[0]) - 1
        start = line_nos.index(cur_line) if cur_line in line_nos else 0

        d = tk.Toplevel(self)
        d.title("Anmerkung zu einem Haus")
        d.transient(self)
        d.resizable(True, False)
        f = ttk.Frame(d, padding=14)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="Haus:").grid(row=0, column=0, sticky="w")
        values = [f"{r['nr'] or i + 1} – {r['label']}" + ("   ✎" if r["note"] else "") for i, r in enumerate(rows)]
        cb = ttk.Combobox(f, values=values, state="readonly", width=60)
        cb.grid(row=0, column=1, sticky="ew", pady=(0, 8))
        cb.current(start)
        ttk.Label(f, text="Anmerkung:").grid(row=1, column=0, sticky="nw")
        note = tk.Text(f, height=4, width=60, wrap="word", font=("Helvetica", 13), relief="solid", borderwidth=1)
        note.grid(row=1, column=1, sticky="ew")
        info = ttk.Label(f, foreground="#666", text="Im PDF steht hinter der Adresse die Markierung *n); "
                                                    "der Text erscheint im Abschnitt „Anmerkungen“ am Schluss.")
        info.grid(row=2, column=1, sticky="w", pady=(4, 10))
        f.columnconfigure(1, weight=1)

        def load(_e=None):
            note.delete("1.0", "end")
            note.insert("1.0", rows[cb.current()]["note"])
            note.focus_set()

        def apply(value: str):
            i = cb.current()
            try:
                new = core.set_note(self.get_text(), i, value)
            except ValueError as e:
                messagebox.showerror(core.APP_NAME, str(e), parent=d)
                return
            self.set_text(new, keep_view=True)
            ln = core.house_line_numbers(new)[i] + 1
            self.txt.mark_set("insert", f"{ln}.0")
            self.txt.see(f"{ln}.0")
            self._save_draft()
            label = rows[i]["label"]
            self.say(f"Anmerkung {'gespeichert' if value.strip() else 'entfernt'}: {label}", "ok")
            d.destroy()

        cb.bind("<<ComboboxSelected>>", load)
        bf = ttk.Frame(f)
        bf.grid(row=3, column=0, columnspan=2, sticky="e")
        ttk.Button(bf, text="Abbrechen", command=d.destroy).pack(side="right")
        ttk.Button(bf, text="Anmerkung entfernen", command=lambda: apply("")).pack(side="right", padx=6)
        ttk.Button(bf, text="Speichern", style="Accent.TButton",
                   command=lambda: apply(note.get("1.0", "end-1c"))).pack(side="right")
        d.bind("<Escape>", lambda e: d.destroy())
        load()
        d.grab_set()

    # ------------------------------------------------------------------ Einstellungen
    def settings_dialog(self) -> None:
        d = tk.Toplevel(self)
        d.title("Einstellungen")
        d.transient(self)
        f = ttk.Frame(d, padding=14)
        f.pack(fill="both", expand=True)
        v_key = tk.StringVar(value=self.cfg.get("claude_key", ""))
        v_model = tk.StringVar(value=self.cfg.get("claude_model") or core.DEFAULT_MODEL)
        ttk.Label(f, text="Claude-API-Schlüssel:").grid(row=0, column=0, sticky="w")
        e = ttk.Entry(f, textvariable=v_key, show="•", width=48)
        e.grid(row=0, column=1, sticky="ew", pady=3)
        ttk.Label(f, text="Claude-Modell:").grid(row=1, column=0, sticky="w")
        ttk.Entry(f, textvariable=v_model, width=48).grid(row=1, column=1, sticky="ew", pady=3)
        ttk.Label(f, foreground="#666", wraplength=460, justify="left",
                  text="Der Schlüssel wird nur für PDFs gebraucht, die nicht aus dem Protokollgenerator stammen "
                       "(z. B. aus der Android- oder iPad-App). Selbst erzeugte PDFs werden ohne Internet gelesen. "
                       "Alternativ: Umgebungsvariable ANTHROPIC_API_KEY.").grid(row=2, column=0, columnspan=2, sticky="w", pady=8)

        def save():
            self.cfg["claude_key"] = v_key.get().strip()
            self.cfg["claude_model"] = v_model.get().strip() or core.DEFAULT_MODEL
            core.save_config(self.cfg)
            self.say("Einstellungen gespeichert.", "ok")
            d.destroy()

        bf = ttk.Frame(f)
        bf.grid(row=3, column=0, columnspan=2, sticky="e")
        ttk.Button(bf, text="Abbrechen", command=d.destroy).pack(side="right")
        ttk.Button(bf, text="Speichern", command=save).pack(side="right", padx=6)
        f.columnconfigure(1, weight=1)
        e.focus_set()
        d.grab_set()


if __name__ == "__main__":
    App().mainloop()
