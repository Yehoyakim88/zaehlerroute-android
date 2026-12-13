"""
Zählerjagd Protokollgenerator – Kernlogik (ohne Oberfläche)

* Protokoll-PDF einlesen (eigene PDFs ohne Internet, fremde PDFs über Claude)
* Protokolltext auswerten (Tabelle „Häuser im Einzelnen“ mit Anmerkungs-Spalte)
* PDF-Protokoll erzeugen, mit Abschnitt „Anmerkungen“ ganz am Schluss
"""
from __future__ import annotations

import base64
import html as _html
import json
import os
import re
import ssl
import time
import urllib.error
import urllib.request
import zlib
from datetime import datetime
from pathlib import Path
from typing import Optional

APP_NAME = "Zählerjagd Protokollgenerator"
APP_DIR = Path.home() / ".zaehlerjagd-protokollgenerator"
DEFAULT_MODEL = "claude-sonnet-5-5"
EMBED_TAG = "ZJPG1:"  # Kennung für den im PDF eingebetteten Protokolltext

HOUSE_HEADER = "  Nr | Straße und Hausnummer | Status | Uhrzeit | Anmerkung"

STATUS_LABEL = {"erledigt": "Erledigt", "sak": "SAK hinterlegt", "termin": "Terminkarte hinterlegt",
                "nicht": "Nicht abgelesen", None: "Offen"}
STATUS_ORDER = ["erledigt", "sak", "termin", "nicht", None]

TEMPLATE = """Ableseprotokoll Zählerjagd – TT.MM.JJJJ
Wochentag, TT.MM.JJJJ

ARBEITSZEIT
  Beginn: 07:30 Uhr   Ende: 13:00 Uhr
  Pausen: 0:10 Std.
  Gestoppte Arbeitszeit: 5:20 Std.

ERGEBNIS (5 Häuser in 1 Teilrouten)

HÄUSER IM EINZELNEN
  Nr | Straße und Hausnummer | Status | Uhrzeit | Anmerkung
  1 | Reiherstraße 1, 50668 Köln | Erledigt | 09:20 |
  2 | Reiherstraße 3, 50668 Köln | SAK hinterlegt | 09:27 | Briefkasten defekt, SAK an Haustür
  3 | Reiherstraße 5, 50668 Köln | Terminkarte hinterlegt | 09:34 |
  4 | Reiherstraße 7, 50668 Köln | Nicht abgelesen – Zähler ausgebaut | 09:41 |
  5 | Reiherstraße 9, 50668 Köln | Offen | |

ÜBERSICHT JE STRASSE

BEMERKUNGEN
  (freier Text)"""


# ------------------------------------------------------------------------------ Einstellungen
def load_config() -> dict:
    try:
        return json.loads((APP_DIR / "config.json").read_text("utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def save_config(cfg: dict) -> None:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    p = APP_DIR / "config.json"
    p.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), "utf-8")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


def claude_key(cfg: dict) -> str:
    return (cfg.get("claude_key") or os.environ.get("ANTHROPIC_API_KEY") or "").strip()


# ------------------------------------------------------------------------------ Text zerlegen
_HEAD = re.compile(r"^[A-ZÄÖÜ0-9][A-ZÄÖÜß0-9 .,/()\-–&]+(\(.*\))?$")
_MARK = re.compile(r"\s*\*\s*(\d+)\)\s*")  # Markierung *n) in einer Adresse


def is_heading(ln: str) -> bool:
    s = ln.rstrip()
    if not s or ln[:1].isspace():
        return False
    head = s.split("(")[0].strip()
    return len(head) >= 3 and head == head.upper() and any(c.isalpha() for c in head) and bool(_HEAD.match(s))


def parse_document(text: str) -> dict:
    """Titel, Datumszeile, Vorspann und Abschnitte [(Überschrift, Zeilen)]."""
    lines = text.replace("\r", "").split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    title = lines.pop(0).strip() if lines else "Ableseprotokoll"
    date = ""
    if lines and lines[0].strip() and not lines[0][:1].isspace() and not is_heading(lines[0]):
        date = lines.pop(0).strip()
    pre, sections = [], []
    for ln in lines:
        if is_heading(ln):
            sections.append((ln.strip(), []))
        elif sections:
            sections[-1][1].append(ln)
        elif ln.strip():
            pre.append(ln)
    return {"title": title, "date": date, "pre": pre, "sections": sections}


def _is_houses(head: str) -> bool:
    h = head.upper()
    return h.startswith("HÄUSER") or h.startswith("HAEUSER")


def _is_notes(head: str) -> bool:
    return head.upper().split("(")[0].strip() in ("ANMERKUNGEN", "ANMERKUNG")


def status_key_of(text: str) -> Optional[str]:
    tl = (text or "").lower()
    if "nicht" in tl:
        return "nicht"
    if "termin" in tl:
        return "termin"
    if "sak" in tl:
        return "sak"
    if "erledigt" in tl:
        return "erledigt"
    return None


def reason_of(status_text: str) -> str:
    m = re.match(r"^\s*nicht\s+abgelesen\s*[–—:\-]?\s*(.*)$", status_text or "", re.I)
    return m.group(1).strip() if m else ""


def is_house_row(ln: str) -> bool:
    if "|" not in ln:
        return False
    first = ln.strip().split("|")[0].strip().lower()
    return not first.startswith("nr")


def parse_house_row(ln: str) -> dict:
    parts = [x.strip() for x in ln.strip().split("|")]
    while len(parts) < 5:
        parts.append("")
    st_text = parts[2]
    key = status_key_of(st_text)
    return {"nr": parts[0], "label": parts[1], "status_text": st_text, "status": key,
            "reason": reason_of(st_text) if key == "nicht" else "", "time": parts[3],
            "note": " | ".join(p for p in parts[4:] if p).strip(),
            "unknown": bool(st_text) and key is None and st_text.strip().lower() != "offen"}


def house_rows(text: str) -> list[dict]:
    for head, ls in parse_document(text)["sections"]:
        if _is_houses(head):
            return [parse_house_row(x) for x in ls if is_house_row(x)]
    return []


def number_notes(rows: list[dict]) -> dict[int, int]:
    """Ordnet jeder Zeile mit Anmerkung die laufende Nummer n (ab 1) zu: {Zeilenindex: n}."""
    out, n = {}, 0
    for i, r in enumerate(rows):
        if r["note"]:
            n += 1
            out[i] = n
    return out


def check(text: str) -> list[str]:
    """Kurze Prüfung des Textes – liefert Hinweise (leer = alles in Ordnung)."""
    rows = house_rows(text)
    if not rows:
        return ["Kein Abschnitt „HÄUSER IM EINZELNEN“ mit Tabellenzeilen gefunden."]
    out = []
    for r in rows:
        if r["unknown"]:
            out.append(f"Haus {r['nr'] or '?'}: Status „{r['status_text']}“ unbekannt – wird als „Offen“ gezählt.")
        if r["status"] == "nicht" and not r["reason"]:
            out.append(f"Haus {r['nr'] or '?'}: „Nicht abgelesen“ ohne Grund.")
        if r["time"] and not re.match(r"^\d{1,2}[:.]\d{2}$", r["time"]):
            out.append(f"Haus {r['nr'] or '?'}: Uhrzeit „{r['time']}“ sieht ungewöhnlich aus.")
    nrs = [r["nr"] for r in rows if r["nr"]]
    if len(set(nrs)) != len(nrs):
        out.append("Einige Hausnummern in der Spalte „Nr“ kommen doppelt vor.")
    return out


# ------------------------------------------------------------------------------ Text umbauen
def _section_spans(lines: list[str]) -> list[tuple[str, int, int]]:
    """[(Überschrift, Startzeile, Endzeile exkl.)] bezogen auf die Zeilenliste."""
    heads = [(i, ln.strip()) for i, ln in enumerate(lines) if is_heading(ln) and i > 0]
    spans = []
    for k, (i, h) in enumerate(heads):
        end = heads[k + 1][0] if k + 1 < len(heads) else len(lines)
        spans.append((h, i, end))
    return spans


def _format_row(r: dict) -> str:
    return f"  {r['nr']} | {r['label']} | {r['status_text'] or 'Offen'} | {r['time']} | {r['note']}".rstrip()


def normalize(text: str) -> str:
    """Bringt einen (z. B. aus einem PDF gelesenen) Text in die bearbeitbare Form:
    * Spaltenkopf mit „Anmerkung“
    * Markierungen *n) hinter Adressen + Abschnitt ANMERKUNGEN  →  Text in der Spalte „Anmerkung“
    * Abschnitte, die der Generator selbst neu berechnet (Gründe), bleiben unverändert."""
    lines = text.replace("\r", "").split("\n")
    spans = _section_spans(lines)
    notes: dict[int, str] = {}
    free: list[str] = []
    note_span = next(((s, e) for h, s, e in spans if _is_notes(h)), None)
    if note_span:
        cur = None
        for ln in lines[note_span[0] + 1:note_span[1]]:
            m = re.match(r"^\s*\*\s*(\d+)\)\s*(.*)$", ln)
            if m:
                cur = int(m.group(1))
                body = m.group(2).strip()
                # „Adresse: Anmerkung“ – Adresse vorn abschneiden, falls mitgelesen
                notes[cur] = body
            elif ln.strip() and cur is not None and ln[:1].isspace() and len(ln) - len(ln.lstrip()) >= 4:
                notes[cur] = (notes[cur] + " " + ln.strip()).strip()
            elif ln.strip():
                cur = None
                free.append(ln.rstrip())
    house_span = next(((s, e) for h, s, e in spans if _is_houses(h)), None)
    if house_span:
        s, e = house_span
        for i in range(s + 1, e):
            ln = lines[i]
            if "|" in ln and ln.strip().split("|")[0].strip().lower().startswith("nr"):
                lines[i] = HOUSE_HEADER
            elif is_house_row(ln):
                r = parse_house_row(ln)
                m = _MARK.search(r["label"])
                if m:
                    n = int(m.group(1))
                    r["label"] = _MARK.sub(" ", r["label"]).strip()
                    if not r["note"] and n in notes:
                        body = notes[n]
                        if body.lower().startswith(r["label"].lower()):
                            body = body[len(r["label"]):].lstrip(" :–-")
                        r["note"] = body
                lines[i] = _format_row(r)
    if note_span:
        s, e = note_span
        keep = ["", lines[s]] + ["  " + x.strip() for x in free] + [""] if free else []
        lines[s:e] = keep
    out = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", out).rstrip() + "\n"


def set_note(text: str, row_index: int, note: str) -> str:
    """Setzt die Anmerkung der row_index-ten Hauszeile (0-basiert)."""
    note = " ".join(note.replace("|", "/").split())
    lines = text.replace("\r", "").split("\n")
    spans = _section_spans(lines)
    hs = next(((s, e) for h, s, e in spans if _is_houses(h)), None)
    if not hs:
        raise ValueError("Kein Abschnitt „HÄUSER IM EINZELNEN“ gefunden.")
    k = -1
    for i in range(hs[0] + 1, hs[1]):
        if "|" in lines[i] and lines[i].strip().split("|")[0].strip().lower().startswith("nr"):
            lines[i] = HOUSE_HEADER
        elif is_house_row(lines[i]):
            k += 1
            if k == row_index:
                r = parse_house_row(lines[i])
                r["note"] = note
                lines[i] = _format_row(r)
    return "\n".join(lines)


# ------------------------------------------------------------------------------ PDF einlesen
def read_embedded_text(pdf_path: Path) -> Optional[str]:
    """Von diesem Programm erzeugte PDFs tragen ihren Text in den Metadaten – ohne Internet lesbar."""
    raw = Path(pdf_path).read_bytes()
    m = re.search(rb"ZJPG1:([A-Za-z0-9+/=\s\\]+)", raw)
    if not m:
        return None
    try:
        data = re.sub(rb"[^A-Za-z0-9+/=]", b"", m.group(1))
        return zlib.decompress(base64.b64decode(data)).decode("utf-8")
    except Exception:  # noqa: BLE001
        return None


EXTRACT_FORMAT = """Ableseprotokoll Zählerjagd – TT.MM.JJJJ
Wochentag, TT.MM.JJJJ

ARBEITSZEIT
  Beginn: 07:30 Uhr   Ende: 13:00 Uhr
  Pausen: 0:10 Std.
  Gestoppte Arbeitszeit: 5:20 Std.
  Ablesen vor Ort: 08:05 Uhr bis 12:30 Uhr
  Ablesezeit: 4:15 Std.
  Fahrtwege (Arbeitszeit ohne Ablesen): 1:05 Std.
  Ø je bearbeitetem Haus (Ablesezeit): 8,5 Min.

ERGEBNIS (40 Häuser in 4 Teilrouten)
  Erledigt: 18   SAK hinterlegt: 6   Terminkarte hinterlegt: 6   Nicht abgelesen: 2   Offen: 8

HÄUSER IM EINZELNEN
  Nr | Straße und Hausnummer | Status | Uhrzeit | Anmerkung
  1 | Reiherstraße 1, 50668 Köln | Erledigt | 09:20 |
  2 | Reiherstraße 3, 50668 Köln | SAK hinterlegt | 09:27 | Briefkasten defekt
  3 | Reiherstraße 5, 50668 Köln | Terminkarte hinterlegt | 09:34 |
  4 | Reiherstraße 7, 50668 Köln | Nicht abgelesen – Zähler ausgebaut | 09:41 |
  5 | Reiherstraße 9, 50668 Köln | Offen | |

ÜBERSICHT JE STRASSE

WEGSTRECKEN
  Zu Fuß (laut Route, bearbeitete Häuser + Rückweg zum Auto): 1,8 km
  Auto: Startadresse → Parkplatz
        einfach 14,3 km, Hin- und Rückfahrt 28,6 km

KOSTEN (Schätzung, Fahrzeug)
  Kraftstoff: 2,00 l Super E10 × 1,840 €/l (7,0 l/100 km) = 3,68 €
  Kfz-Steuer anteilig (134,00 €/Jahr ÷ 12000 km): 0,32 €
  Versicherung anteilig (700,00 €/Jahr ÷ 12000 km): 1,67 €
  Parkgebühren: 4,50 €
  SUMME: 10,17 €  (davon Auto 5,67 €)

ZUSAMMENFASSUNG
  Arbeitszeit 5:20 Std. · Ablesen 4:15 Std. · Fahrtwege 1:05 Std. · 30 Häuser bearbeitet · zu Fuß 1,8 km · Auto 28,6 km · Kosten ca. 10,17 €

BEMERKUNGEN
  (freier Text)"""


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi  # type: ignore
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001
        return ssl.create_default_context()


def extract_with_claude(cfg: dict, pdf_path: Path) -> str:
    key = claude_key(cfg)
    if not key:
        raise RuntimeError("Dieses PDF stammt nicht aus dem Protokollgenerator. Zum Auslesen wird ein "
                           "Claude-API-Schlüssel benötigt (⚙ Einstellungen).")
    raw = Path(pdf_path).read_bytes()
    if not raw.startswith(b"%PDF"):
        raise RuntimeError(f"„{Path(pdf_path).name}“ ist keine PDF-Datei.")
    if len(raw) > 30_000_000:
        raise RuntimeError("Die PDF-Datei ist zu groß (max. ca. 30 MB).")
    prompt = (
        "Das angehängte PDF ist ein Ableseprotokoll eines Zählerablesers (Strom, Gas, Wasser). "
        "Gib seinen VOLLSTÄNDIGEN Inhalt als reinen Text in genau dem folgenden Format zurück. "
        "Übernimm alle Werte exakt aus dem PDF und erfinde nichts. Jedes Haus aus der Tabelle „Häuser im Einzelnen“ "
        "kommt als eigene Zeile in den Abschnitt HÄUSER IM EINZELNEN; der Status ist die Spalte mit dem Häkchen "
        "(Erledigt / SAK hinterlegt / Terminkarte hinterlegt / Nicht abgelesen – mit dem angegebenen Grund / Offen). "
        "Steht hinter einer Adresse eine Markierung wie *1) und gibt es am Ende den Abschnitt „Anmerkungen“, dann "
        "schreibe den Text der Anmerkung mit dieser Nummer in die letzte Spalte „Anmerkung“ der Zeile und lass die "
        "Markierung weg; den Abschnitt ANMERKUNGEN gibst du dann nur noch mit Anmerkungen ohne Nummer aus. "
        "Abschnitte, die im PDF fehlen, lässt du weg; zusätzliche Inhalte (z. B. Bemerkungen) übernimmst du in "
        "einen passenden Abschnitt in GROSSBUCHSTABEN. Den Abschnitt ÜBERSICHT JE STRASSE und NICHT ABGELESEN (GRÜNDE) "
        "gibst du nur als Überschrift ohne Inhalt aus (sie werden neu berechnet). "
        "Antworte nur mit dem Text, ohne Einleitung, ohne Markdown, ohne ```.\n\nFORMAT (Beispielwerte):\n"
        + EXTRACT_FORMAT)
    body = {"model": cfg.get("claude_model") or DEFAULT_MODEL, "max_tokens": 16000,
            "messages": [{"role": "user", "content": [
                {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                "data": base64.b64encode(raw).decode("ascii")}},
                {"type": "text", "text": prompt}]}]}
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", method="POST",
                                 data=json.dumps(body).encode("utf-8"),
                                 headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                                          "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=180, context=_ssl_context()) as r:
            resp = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        msg = e.read().decode("utf-8", "replace")
        try:
            msg = json.loads(msg)["error"]["message"]
        except Exception:  # noqa: BLE001
            pass
        raise RuntimeError(f"Claude meldet Fehler {e.code}: {msg[:300]}") from None
    except urllib.error.URLError as e:
        if "CERTIFICATE_VERIFY_FAILED" in str(e):
            raise RuntimeError("SSL-Zertifikatsfehler. Bitte einmal „/Programme/Python 3.x/Install Certificates.command“ "
                               "ausführen.") from None
        raise RuntimeError(f"Netzwerkfehler: {e.reason}") from None
    text = "".join(c.get("text", "") for c in resp.get("content", []) if c.get("type") == "text").strip()
    text = re.sub(r"^```[a-z]*\n?|\n?```$", "", text).strip()
    if not text:
        raise RuntimeError("Claude hat keinen Text geliefert.")
    return text


def read_pdf(cfg: dict, pdf_path: Path) -> tuple[str, str]:
    """Liefert (Text, Quelle) – Quelle ist „eingebettet“ oder „Claude“."""
    t = read_embedded_text(pdf_path)
    if t:
        return normalize(t), "eingebettet"
    return normalize(extract_with_claude(cfg, pdf_path)), "Claude"


# ------------------------------------------------------------------------------ Hilfen für das PDF
def split_address(label: str) -> tuple[str, str]:
    """„Reiherstraße 7a, 50668 Köln“ → („Reiherstraße“, „7a“)."""
    main = label.split(",")[0].strip()
    m = re.match(r"^(.*?)\s+(\d+\s*[a-zA-Z]?(?:\s*[-–/]\s*\d+\s*[a-zA-Z]?)?)$", main)
    return (m.group(1).strip(), m.group(2).replace(" ", "")) if m else (main, "")


def street_overview(rows: list[dict]) -> list[tuple[str, dict]]:
    order: list[str] = []
    by: dict[str, dict] = {}
    for r in rows:
        street, nr = split_address(r["label"])
        if street not in by:
            order.append(street)
            by[street] = {}
        item = nr or r["label"]
        if r["status"] == "nicht" and r["reason"]:
            item += f" ({r['reason']})"
        by[street].setdefault(r["status"], []).append(item)
    return [(s, by[s]) for s in order]


def default_filename(text: str) -> str:
    doc = parse_document(text)
    m = re.search(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", doc["date"] + " " + doc["title"])
    day = f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}" if m else datetime.now().strftime("%Y-%m-%d")
    return f"Ableseprotokoll_{day}.pdf"


# ------------------------------------------------------------------------------ PDF erzeugen
def write_pdf(text: str, path: Path, logo: Optional[Path] = None) -> Path:
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.platypus import Flowable, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    except ImportError:
        raise RuntimeError("Für das PDF fehlt das Paket „reportlab“. Bitte über Starten.command starten "
                           "oder im Terminal: python3 -m pip install --user reportlab") from None

    font, bold = "Helvetica", "Helvetica-Bold"
    for reg, bld in (("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
                     ("/Library/Fonts/Arial.ttf", "/Library/Fonts/Arial Bold.ttf"),
                     ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
                     ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")):
        if Path(reg).exists() and Path(bld).exists():
            try:
                pdfmetrics.registerFont(TTFont("ZJ", reg))
                pdfmetrics.registerFont(TTFont("ZJ-Bold", bld))
                font, bold = "ZJ", "ZJ-Bold"
            except Exception:  # noqa: BLE001
                pass
            break
    uni = font != "Helvetica"

    def t(x) -> str:
        x = str(x)
        if not uni:
            x = x.replace("→", "->").replace("≈", "~").replace("÷", "/")
        return _html.escape(x)

    class Check(Flowable):
        def __init__(self, color, size=9):
            super().__init__()
            self.color, self.size, self.hAlign = color, size, "CENTER"

        def wrap(self, aw, ah):
            return self.size, self.size

        def draw(self):
            c, s = self.canv, self.size
            c.setStrokeColor(self.color); c.setLineWidth(1.8); c.setLineCap(1); c.setLineJoin(1)
            p = c.beginPath(); p.moveTo(s * 0.1, s * 0.5); p.lineTo(s * 0.4, s * 0.15); p.lineTo(s * 0.95, s * 0.9)
            c.drawPath(p, stroke=1, fill=0)

    BLUE, GRID, LIGHT, GREY = (colors.HexColor(x) for x in ("#0156BE", "#C8CDD7", "#F0F4FA", "#6E6E6E"))
    NOTE = colors.HexColor("#B45309")
    COL = {"erledigt": colors.HexColor("#2E7D32"), "sak": colors.HexColor("#EF6C00"),
           "termin": colors.HexColor("#0277BD"), "nicht": colors.HexColor("#6D4C41"), None: colors.HexColor("#C8102E")}
    hexc = lambda c: c.hexval().replace("0x", "#")  # noqa: E731

    def tint(c, a=0.2):
        return colors.Color(1 - (1 - c.red) * a, 1 - (1 - c.green) * a, 1 - (1 - c.blue) * a)

    def st(name, size=9, b=False, col=colors.black, align=0, lead=None):
        return ParagraphStyle(name, fontName=bold if b else font, fontSize=size, leading=lead or size * 1.25,
                              textColor=col, alignment=align)

    P, PB, PS = st("p"), st("pb", b=True), st("ps", 8, col=GREY)
    H2 = st("h2", 13, True, BLUE, lead=16)
    W = A4[0] - 30 * mm

    def section(title):
        return [Spacer(1, 6), Paragraph(t(title), H2),
                Table([[""]], colWidths=[W], rowHeights=[2], style=[("LINEABOVE", (0, 0), (-1, -1), 1.5, BLUE)]),
                Spacer(1, 4)]

    def grid(data, widths, header=True, zebra=True, extra=None):
        tb = Table(data, colWidths=[W * w for w in widths], repeatRows=1 if header else 0)
        style = [("GRID", (0, 0), (-1, -1), 0.5, GRID), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                 ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                 ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4)]
        if header:
            style.append(("BACKGROUND", (0, 0), (-1, 0), LIGHT))
        if zebra:
            for r in range(2 if header else 1, len(data), 2):
                style.append(("BACKGROUND", (0, r), (-1, r), colors.HexColor("#FAFBFD")))
        tb.setStyle(TableStyle(style + (extra or [])))
        return tb

    def tiles(items):
        if len(items) > 5:
            n = (len(items) + 1) // 2
            outer = Table([[tiles(items[:n])], [tiles(items[n:])]], colWidths=[W])
            outer.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                                       ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
            return outer
        cells = [[Paragraph(f"<font size=8 color='#6E6E6E'>{t(lbl)}</font><br/><font size=14 color='{hexc(col)}'>"
                            f"<b>{t(val)}</b></font>", st("tile", 9, lead=17)) for lbl, val, col in items]]
        tb = Table(cells, colWidths=[W / len(items)] * len(items))
        style = [("BOX", (i, 0), (i, 0), 0.8, tint(items[i][2], 0.6)) for i in range(len(items))]
        style += [("BACKGROUND", (i, 0), (i, 0), tint(items[i][2], 0.08)) for i in range(len(items))]
        style += [("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]
        tb.setStyle(TableStyle(style))
        return tb

    def kv_table(lines):
        raw = []
        base = min((len(x) - len(x.lstrip()) for x in lines if x.strip()), default=0)
        for ln in lines:
            if not ln.strip():
                continue
            indent = len(ln) - len(ln.lstrip()) - base
            s = ln.strip()
            if indent >= 2 and raw:
                lbl, val, b = raw[-1]
                raw[-1] = (lbl, (val + "<br/>" if val else "") + f"<font size=8 color='#6E6E6E'>{t(s)}</font>", b)
                continue
            m = re.match(r"^([^:]{1,60}?):(?:\s+(.*)|$)", s)
            is_sum = s.upper().startswith("SUMME")
            if m and not m.group(1).strip().isdigit():
                raw.append((t(m.group(1)), t(m.group(2) or ""), is_sum))
            else:
                raw.append(("", t(s), is_sum))
        rows, extra = [], []
        for i, (lbl, val, b) in enumerate(raw):
            if lbl:
                rows.append([Paragraph(f"<b>{lbl}</b>", P), Paragraph(f"<b>{val}</b>" if b else val, P)])
            else:
                rows.append([Paragraph(f"<b>{val}</b>" if b else val, P), ""])
                extra.append(("SPAN", (0, i), (1, i)))
            if b:
                extra.append(("BACKGROUND", (0, i), (-1, i), LIGHT))
        return grid(rows, [0.34, 0.66], header=False, zebra=False, extra=extra)

    def nice(head):
        main, _, rest = head.partition("(")
        main = main.strip()
        if main.isupper():
            main = main[0] + main[1:].lower()
        if rest and rest.rstrip(")").isupper():
            rest = rest.lower()
        title = main + (" (" + rest if rest else "")
        for a, b in (("je strasse", "je Straße"), ("je straße", "je Straße"), ("im einzelnen", "im Einzelnen")):
            title = title.replace(a, b)
        return title

    doc = parse_document(text)
    rows = house_rows(text)
    nums = number_notes(rows)
    counts = {k: sum(1 for r in rows if r["status"] == k) for k in STATUS_ORDER}
    story: list = []

    # Kennzahlen-Kacheln aus der Zusammenfassung
    summ = next((ls for h, ls in doc["sections"] if h.upper().startswith("ZUSAMMENFASSUNG")), None)
    if summ:
        line = next((x.strip() for x in summ if "·" in x), "")
        items = []
        for part in [p.strip() for p in line.split("·") if p.strip()]:
            m = re.match(r"^(Arbeitszeit|Ablesen|Fahrtwege|zu Fuß|Auto|Kosten ca\.)\s+(.+)$", part, re.I)
            if m:
                items.append((m.group(1)[0].upper() + m.group(1)[1:], m.group(2), BLUE))
            elif re.match(r"^\d+\s+Häuser bearbeitet$", part):
                n = sum(1 for r in rows if r["status"]) if rows else int(part.split()[0])
                items.append(("Bearbeitet", f"{n} Häuser", BLUE))
        if items:
            story.append(tiles(items))
    for ln in doc["pre"]:
        story.append(Paragraph(t(ln.strip()), P))

    free_notes: list[str] = []
    for head, ls in doc["sections"]:
        hu = head.upper()
        if _is_notes(head):
            free_notes += [x.strip() for x in ls if x.strip()]
            continue
        if _is_houses(head):
            story += section(nice(head))
            cols = ["erledigt", "sak", "termin", "nicht", None]
            data = [[Paragraph(x, st("hd", 8, True, align=1 if i > 1 else 0)) for i, x in enumerate(
                ("Nr.", "Straße und Hausnummer", "Erledigt", "SAK", "Termin-karte", "Nicht abgelesen", "Offen", "Uhrzeit"))]]
            data[0][4] = Paragraph("Termin-<br/>karte", st("hd4", 8, True, align=1))
            extra = []
            for r_i, r in enumerate(rows, start=1):
                lbl = t(r["label"]) if r["status"] else f"<b>{t(r['label'])}</b>"
                if (r_i - 1) in nums:
                    lbl += f" <font color='{hexc(NOTE)}'><b>*{nums[r_i - 1]})</b></font>"
                row = [Paragraph(f"<font color='#6E6E6E'>{t(r['nr'])}</font>", st("nr", 9, align=2)), Paragraph(lbl, P)]
                for c_i, key in enumerate(cols):
                    if r["status"] == key:
                        if key == "nicht" and r["reason"]:
                            row.append([Check(COL[key]), Paragraph(t(r["reason"]), st("rs", 7, col=COL[key], align=1, lead=8))])
                        else:
                            row.append(Check(COL[key]))
                        extra.append(("BACKGROUND", (2 + c_i, r_i), (2 + c_i, r_i), tint(COL[key], 0.22)))
                    else:
                        row.append("")
                row.append(Paragraph(f"<font color='#6E6E6E'>{t(r['time'])}</font>", st("tm", 9, align=1)))
                data.append(row)
            if rows:
                story.append(grid(data, [0.05, 0.37, 0.09, 0.07, 0.09, 0.15, 0.08, 0.10],
                                  extra=extra + [("ALIGN", (2, 1), (6, -1), "CENTER"), ("VALIGN", (2, 0), (-1, -1), "MIDDLE")]))
                if nums:
                    story.append(Spacer(1, 2))
                    story.append(Paragraph(f"<font color='{hexc(NOTE)}'><b>*n)</b></font> = siehe „Anmerkungen“ am Ende des Protokolls", PS))
            else:
                story.append(Paragraph("Keine Häuser eingetragen.", P))
            continue
        if hu.startswith("NICHT ABGELESEN"):
            nr = [r for r in rows if r["status"] == "nicht"] if rows else []
            if rows and not nr:
                continue
            if rows:
                lines = ["  " + f"{r['label']}: {r['reason'] or 'ohne Angabe'}" + (f" ({r['time']} Uhr)" if r["time"] else "") for r in nr]
            else:
                lines = ls
            story.append(KeepTogether(section("Nicht abgelesen – Gründe") + [kv_table(lines)]))
            continue
        if hu.startswith("ÜBERSICHT") or hu.startswith("UEBERSICHT"):
            if not rows:
                continue
            head_block = section(nice(head))
            data = [[Paragraph(x, PB) for x in ("Straße", "Erledigt", "SAK hinterlegt", "Terminkarte", "Nicht abgelesen", "Offen")]]
            for name, by in street_overview(rows):
                data.append([Paragraph(f"<b>{t(name)}</b>", P)] +
                            [Paragraph(f"<font color='{hexc(COL[k])}'>{t(', '.join(by.get(k, [])))}</font>", P) for k in STATUS_ORDER])
            story.append(KeepTogether(head_block + [grid(data, [0.25, 0.15, 0.15, 0.15, 0.17, 0.13])]))
            continue
        if hu.startswith("ERGEBNIS") and rows:
            title = re.sub(r"\d+\s+Häuser", f"{len(rows)} Häuser", nice(head))
            block = section(title) + [tiles([("Erledigt", str(counts["erledigt"]), COL["erledigt"]),
                                             ("SAK hinterlegt", str(counts["sak"]), COL["sak"]),
                                             ("Terminkarte", str(counts["termin"]), COL["termin"]),
                                             ("Nicht abgelesen", str(counts["nicht"]), COL["nicht"]),
                                             ("Offen", str(counts[None]), COL[None])])]
            rest = [x for x in ls if x.strip() and not ("Erledigt:" in x and "Offen:" in x)]
            if rest:
                block.append(kv_table(rest))
            story.append(KeepTogether(block))
            continue
        if hu.startswith("ZUSAMMENFASSUNG") and summ is not None:
            ls = [x for x in ls if "·" not in x]
            if not any(x.strip() for x in ls):
                continue
        if not any(x.strip() for x in ls):
            continue
        story.append(KeepTogether(section(nice(head)) + [kv_table(ls)]))

    # ---- Anmerkungen ganz am Schluss
    block = section("Anmerkungen")
    if nums or free_notes:
        data = []
        for i, n in nums.items():
            r = rows[i]
            data.append([Paragraph(f"<font color='{hexc(NOTE)}'><b>*{n})</b></font>", P),
                         Paragraph(f"<b>{t(r['label'])}</b>" + (f" <font color='#6E6E6E'>(Nr. {t(r['nr'])})</font>" if r["nr"] else "")
                                   + f"<br/>{t(r['note'])}", P)])
        for x in free_notes:
            data.append([Paragraph("", P), Paragraph(t(x), P)])
        block.append(grid(data, [0.07, 0.93], header=False, zebra=True))
    else:
        block.append(Paragraph("Keine Anmerkungen.", P))
    story.append(KeepTogether(block))

    date = doc["date"] or ""
    created = datetime.now().strftime("%d.%m.%Y %H:%M")

    def on_page(canvas, d):
        canvas.saveState()
        first = d.page == 1
        band = 24 * mm if first else 11 * mm
        canvas.setFillColor(BLUE)
        canvas.rect(0, A4[1] - band, A4[0], band, stroke=0, fill=1)
        canvas.setFillColor(colors.white)
        if first:
            x = 15 * mm
            if logo and Path(logo).exists():
                canvas.drawImage(str(logo), x, A4[1] - band + 3 * mm, 18 * mm, 18 * mm, mask="auto")
                x += 22 * mm
            canvas.setFont(bold, 20); canvas.drawString(x, A4[1] - 11 * mm, "Ableseprotokoll")
            canvas.setFont(font, 11); canvas.drawString(x, A4[1] - 17.5 * mm, date)
            canvas.setFont(bold, 12); canvas.drawRightString(A4[0] - 15 * mm, A4[1] - 11 * mm, "Zählerjagd")
        else:
            canvas.setFont(bold, 10); canvas.drawString(15 * mm, A4[1] - 7 * mm, f"Ableseprotokoll · {date}")
        canvas.setStrokeColor(GRID); canvas.line(15 * mm, 14 * mm, A4[0] - 15 * mm, 14 * mm)
        canvas.setFillColor(GREY); canvas.setFont(font, 8)
        canvas.drawString(15 * mm, 9 * mm, f"Erstellt mit {APP_NAME} am {created} Uhr")
        canvas.drawRightString(A4[0] - 15 * mm, 9 * mm, f"Seite {d.page}")
        canvas.restoreState()

    embedded = EMBED_TAG + base64.b64encode(zlib.compress(text.encode("utf-8"), 9)).decode("ascii")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    pdf = SimpleDocTemplate(str(path), pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=30 * mm,
                            bottomMargin=20 * mm, title=doc["title"] or "Ableseprotokoll", author=APP_NAME,
                            subject="Ableseprotokoll", keywords=embedded)
    pdf.build(story, onFirstPage=on_page, onLaterPages=on_page)
    return path


def house_line_numbers(text: str) -> list[int]:
    """Zeilennummern (0-basiert) aller Hauszeilen im Text – in Tabellenreihenfolge."""
    lines = text.replace("\r", "").split("\n")
    for h, s, e in _section_spans(lines):
        if _is_houses(h):
            return [i for i in range(s + 1, e) if is_house_row(lines[i])]
    return []
