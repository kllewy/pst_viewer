"""Przeglądarka archiwów poczty (PST) - aplikacja webowa uruchamiana lokalnie."""
import collections
import datetime
import email.header
import email.policy
import email.utils
import getpass
import html as _html
import io
import mimetypes
import os
import re
import secrets
import threading
from email.message import EmailMessage
from email.parser import HeaderParser

from flask import (Flask, abort, g, make_response, render_template, request,
                   send_file, url_for)
from markupsafe import Markup

from . import db, pstutil, textutil
from .textutil import fold, human_size

app = Flask(__name__)
PAGE_SIZE = 100
UTC = datetime.timezone.utc


# ---------------------------------------------------------------- baza / PST

def get_db():
    if "db" not in g:
        g.db = db.connect()
    return g.db


@app.teardown_appcontext
def _close_db(exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


class Registry:
    """Otwarte pliki PST (po jednym obiekcie na plik)."""

    def __init__(self):
        self.files = {}

    def get(self, file_id):
        pst = self.files.get(file_id)
        if pst is None:
            row = get_db().execute("SELECT path FROM pst_files WHERE id=?", (file_id,)).fetchone()
            if row is None:
                abort(404)
            if not os.path.exists(row["path"]):
                abort(make_response(
                    "Nie znaleziono pliku PST: %s\nJeśli plik został przeniesiony, zaimportuj go z nowego "
                    "miejsca (indeks zostanie tylko przepięty)." % row["path"], 410,
                    {"Content-Type": "text/plain; charset=utf-8"}))
            pst = pstutil.PstFile(row["path"])
            self.files[file_id] = pst
        return pst


REG = Registry()
_body_cache = collections.OrderedDict()
_body_lock = threading.Lock()


def load_message(mid):
    row = get_db().execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone()
    if row is None:
        abort(404)
    return row


def pst_item(row):
    pst = REG.get(row["file_id"])
    return pst.item_at(row["loc"])


def message_body(row):
    """(rodzaj, treść) z małą pamięcią podręczną - podgląd i ramka czytają to samo."""
    key = row["id"]
    with _body_lock:
        if key in _body_cache:
            _body_cache.move_to_end(key)
            return _body_cache[key]
    with pstutil.LOCK:
        m = pst_item(row)
        kind, content = pstutil.get_body(m) if hasattr(m, "html_body") else ("", "")
    with _body_lock:
        _body_cache[key] = (kind, content)
        while len(_body_cache) > 8:
            _body_cache.popitem(last=False)
    return kind, content


def current_user():
    return os.environ.get("USERNAME") or getpass.getuser()


def audit(action, message_id=None, detail=""):
    conn = get_db()
    conn.execute("INSERT INTO access_log(ts, user, action, message_id, detail) VALUES (?,?,?,?,?)",
                 (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), current_user(), action,
                  message_id, detail))
    conn.commit()


# ---------------------------------------------------------------- formatowanie

def to_local(s):
    if not s:
        return None
    try:
        d = datetime.datetime.strptime(s, "%Y-%m-%d %H:%M:%S") if isinstance(s, str) else s
    except ValueError:
        return None
    return d.replace(tzinfo=UTC).astimezone()


@app.template_filter("data")
def f_data(s):
    d = to_local(s)
    return d.strftime("%d.%m.%Y %H:%M") if d else ""


@app.template_filter("rozmiar")
def f_rozmiar(n):
    return human_size(n)


@app.template_filter("regex_preview")
def f_regex_preview(name):
    return bool(re.search(r"\.(png|jpe?g|gif|webp|bmp|pdf)$", name or "", re.I))


@app.template_filter("elementy")
def f_elementy(n):
    n = n or 0
    if n == 1:
        word = "element"
    elif n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        word = "elementy"
    else:
        word = "elementów"
    return "%s %s" % (f_liczba(n), word)


@app.template_filter("liczba")
def f_liczba(n):
    return "{:,}".format(n or 0).replace(",", " ")


KIND_LABELS = [
    ("IPM.Schedule.Meeting.Request", "Zaproszenie na spotkanie", "meeting"),
    ("IPM.Schedule.Meeting.Resp.Pos", "Akceptacja spotkania", "meeting"),
    ("IPM.Schedule.Meeting.Resp.Neg", "Odrzucenie spotkania", "meeting"),
    ("IPM.Schedule.Meeting.Resp.Tent", "Wstępna akceptacja", "meeting"),
    ("IPM.Schedule.Meeting.Canceled", "Odwołanie spotkania", "meeting"),
    ("IPM.Schedule.Meeting", "Spotkanie", "meeting"),
    ("IPM.Appointment", "Termin w kalendarzu", "calendar"),
    ("IPM.Contact", "Kontakt", "contact"),
    ("IPM.DistList", "Lista dystrybucyjna", "contact"),
    ("IPM.Task", "Zadanie", "task"),
    ("IPM.StickyNote", "Notatka", "note"),
    ("IPM.Activity", "Wpis dziennika", "note"),
    ("REPORT.", "Raport doręczenia", "report"),
    ("IPM.Note.SMIME.MultipartSigned", "Wiadomość podpisana", "mail"),
    ("IPM.Note.SMIME", "Wiadomość zaszyfrowana", "lock"),
    ("IPM.Note", "Wiadomość", "mail"),
    ("IPM.Post", "Wpis", "mail"),
]


def kind_of(cls):
    cls = cls or "IPM.Note"
    for prefix, label, icon in KIND_LABELS:
        if cls.upper().startswith(prefix.upper()):
            return label, icon
    return cls, "mail"


@app.template_filter("ikona")
def f_ikona(cls):
    return kind_of(cls)[1]


@app.template_filter("rodzaj")
def f_rodzaj(cls):
    return kind_of(cls)[0]


# ---------------------------------------------------------------- foldery

def folder_tree(archive_id):
    rows = get_db().execute(
        "SELECT id, parent_id, name, items, total, kind FROM folders WHERE archive_id=? AND total>0 ORDER BY name COLLATE NOCASE",
        (archive_id,)).fetchall()
    nodes = {r["id"]: dict(r, children=[]) for r in rows}
    roots = []
    for r in rows:
        node = nodes[r["id"]]
        parent = nodes.get(r["parent_id"])
        (parent["children"] if parent else roots).append(node)
    # pomiń "puste" poziomy techniczne (np. Root - Mailbox > IPM_SUBTREE), gdy mają jedno dziecko
    while len(roots) == 1 and roots[0]["items"] == 0 and len(roots[0]["children"]) >= 1:
        roots = roots[0]["children"]
    order = ["Skrzynka odbiorcza", "Inbox", "Elementy wysłane", "Sent Items", "Wersje robocze", "Drafts",
             "Elementy usunięte", "Deleted Items", "Archiwum", "Archive"]

    def sort_key(n):
        return (order.index(n["name"]) if n["name"] in order else len(order), (n["name"] or "").lower())

    def sort_rec(lst):
        lst.sort(key=sort_key)
        for n in lst:
            sort_rec(n["children"])

    sort_rec(roots)
    return roots


def folder_path(folder_id):
    conn = get_db()
    names = []
    fid = folder_id
    while fid:
        r = conn.execute("SELECT parent_id, name FROM folders WHERE id=?", (fid,)).fetchone()
        if not r:
            break
        names.append(r["name"])
        fid = r["parent_id"]
    names.reverse()
    skip = {"Root - Mailbox", "IPM_SUBTREE", "Top of Personal Folders", "Top of Information Store"}
    shown = [n for n in names if n not in skip]
    return shown or names


def subtree_ids(folder_id):
    rows = get_db().execute(
        """WITH RECURSIVE sub(id) AS (SELECT ? UNION ALL SELECT f.id FROM folders f JOIN sub ON f.parent_id=sub.id)
           SELECT id FROM sub""", (folder_id,)).fetchall()
    return [r[0] for r in rows]


# ---------------------------------------------------------------- wyszukiwanie

_TERM = re.compile(r'(-?)"([^"]*)"|(-?)(\S+)')
_WORD = re.compile(r"[^\W_]+")


def parse_terms(q):
    """Zwraca listę (negacja, [słowa], dokładnie). Bez cudzysłowu = dopasowanie początku słowa."""
    terms = []
    for m in _TERM.finditer(q or ""):
        if m.group(2) is not None:
            neg, text, exact = m.group(1) == "-", m.group(2), True
        else:
            neg, text, exact = m.group(3) == "-", m.group(4), False
        words = _WORD.findall(fold(text))
        if words:
            terms.append((neg, words, exact))
    return terms


def fts_expr(terms, column=None):
    pos, neg = [], []
    for is_neg, words, exact in terms:
        phrase = '"%s"%s' % (" ".join(words), "" if exact else "*")
        (neg if is_neg else pos).append(phrase)
    if not pos:
        return None
    expr = " AND ".join(pos)
    if neg:
        expr = "(%s) NOT (%s)" % (expr, " OR ".join(neg))
    if column:
        expr = "%s : (%s)" % (column, expr)
    return "(%s)" % expr


def like_clauses(terms, columns):
    clauses, args = [], []
    for is_neg, words, _ in terms:
        text = "%" + " ".join(words) + "%"
        part = "(" + " OR ".join("fts.%s LIKE ?" % c for c in columns) + ")"
        clauses.append(("NOT " if is_neg else "") + part)
        args += [text] * len(columns)
    return clauses, args


def local_day_to_utc(day, end=False):
    try:
        d = datetime.datetime.strptime(day, "%Y-%m-%d")
    except (TypeError, ValueError):
        return None
    if end:
        d += datetime.timedelta(days=1)
    return d.astimezone().astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------- widoki

@app.route("/")
def index():
    conn = get_db()
    archives = conn.execute(
        """SELECT a.id, a.name, (SELECT COUNT(*) FROM messages m WHERE m.archive_id=a.id) AS n
           FROM archives a ORDER BY a.name COLLATE NOCASE""").fetchall()
    if not archives:
        return render_template("pusto.html")

    args = request.args
    a_param = args.get("a") or str(archives[0]["id"])
    all_archives = a_param == "all"
    known = {a["id"] for a in archives}
    archive_id = None if all_archives else int(a_param) if a_param.isdigit() else archives[0]["id"]
    if archive_id is not None and archive_id not in known:
        archive_id = archives[0]["id"]
    folder_id = int(args["f"]) if args.get("f", "").isdigit() and not all_archives else None
    q, od, do_ = args.get("q", "").strip(), args.get("od", "").strip(), args.get("do", "").strip()
    d1, d2 = args.get("d1", ""), args.get("d2", "")
    only_att = args.get("zal") == "1"
    sort = "stare" if args.get("sort") == "stare" else "nowe"
    page = max(1, int(args["p"])) if args.get("p", "").isdigit() else 1
    searching = bool(q or od or do_ or d1 or d2 or only_att)
    zakres = args.get("zakres") or ("folder" if folder_id else "archiwum")
    if all_archives:
        zakres = "wszystkie"

    where, wargs = [], []
    if zakres == "wszystkie" or all_archives:
        pass
    elif folder_id and not searching:
        where.append("m.folder_id=?")
        wargs.append(folder_id)
    elif folder_id and zakres == "folder":
        ids = subtree_ids(folder_id)
        where.append("m.folder_id IN (%s)" % ",".join("?" * len(ids)))
        wargs += ids
    else:
        where.append("m.archive_id=?")
        wargs.append(archive_id)

    error = None
    t_all, t_od, t_do = parse_terms(q), parse_terms(od), parse_terms(do_)
    if t_all or t_od or t_do:
        if db.fts_is_virtual(conn):
            parts = [e for e in (fts_expr(t_all), fts_expr(t_od, "sender"), fts_expr(t_do, "rcpt")) if e]
            if parts:
                where.append("m.id IN (SELECT rowid FROM fts WHERE fts MATCH ?)")
                wargs.append(" AND ".join(parts))
            else:
                error = "Zapytanie zawiera same wykluczenia (-słowo). Dodaj przynajmniej jedno szukane słowo."
        else:
            cl = []
            for terms, cols in ((t_all, ("subject", "sender", "rcpt", "body", "att")),
                                (t_od, ("sender",)), (t_do, ("rcpt",))):
                c, a = like_clauses(terms, cols)
                cl += c
                wargs += a
            if cl:
                where.append("m.id IN (SELECT fts.rowid FROM fts WHERE %s)" % " AND ".join(cl))
    u1, u2 = local_day_to_utc(d1), local_day_to_utc(d2, end=True)
    if u1:
        where.append("m.dt >= ?")
        wargs.append(u1)
    if u2:
        where.append("m.dt < ?")
        wargs.append(u2)
    if only_att:
        where.append("m.att_count > 0")

    wsql = (" WHERE " + " AND ".join(where)) if where else ""
    total, rows = 0, []
    if not error:
        try:
            total = conn.execute("SELECT COUNT(*) FROM messages m" + wsql, wargs).fetchone()[0]
            rows = conn.execute(
                """SELECT m.id, m.cls, m.subject, m.sender_name, m.sender_email, m.to_text, m.dt, m.att_count,
                          m.size, m.folder_id, f.name AS folder_name, f.kind AS folder_kind, a.name AS archive_name
                   FROM messages m JOIN folders f ON f.id=m.folder_id JOIN archives a ON a.id=m.archive_id"""
                + wsql + " ORDER BY m.dt %s, m.id %s LIMIT ? OFFSET ?" % (
                    ("DESC", "DESC") if sort == "nowe" else ("ASC", "ASC")),
                wargs + [PAGE_SIZE, (page - 1) * PAGE_SIZE]).fetchall()
        except Exception as exc:
            error = "Nie udało się wykonać wyszukiwania: %s" % exc

    folder = conn.execute("SELECT * FROM folders WHERE id=?", (folder_id,)).fetchone() if folder_id else None
    open_ids = set()
    pid = folder["parent_id"] if folder else None
    while pid:
        open_ids.add(pid)
        r = conn.execute("SELECT parent_id FROM folders WHERE id=?", (pid,)).fetchone()
        pid = r["parent_id"] if r else None
    sent_folder = bool(folder and (folder["name"] or "").lower() in ("elementy wysłane", "sent items", "wysłane", "sent"))
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)

    def link(**over):
        params = {k: v for k, v in request.args.items() if v not in ("", None)}
        params.pop("m", None)
        params.update({k: v for k, v in over.items()})
        params = {k: v for k, v in params.items() if v not in ("", None)}
        return url_for("index", **params)

    return render_template(
        "index.html", archives=archives, archive_id=archive_id, all_archives=all_archives,
        tree=folder_tree(archive_id) if archive_id else [], folder_id=folder_id, folder=folder,
        folder_label=" › ".join(folder_path(folder_id)) if folder_id else None,
        rows=rows, total=total, page=page, pages=pages, page_size=PAGE_SIZE, q=q, od=od, do=do_,
        d1=d1, d2=d2, only_att=only_att, sort=sort, zakres=zakres, searching=searching,
        sent_folder=sent_folder, error=error, link=link, open_ids=open_ids,
        multi_folder=searching or not folder_id)


@app.route("/m/<int:mid>/panel")
def panel(mid):
    row = load_message(mid)
    conn = get_db()
    atts = conn.execute("SELECT * FROM attachments WHERE message_id=? ORDER BY idx", (mid,)).fetchall()
    kind, content = message_body(row)
    referenced = set()
    has_external = False
    if kind == "html":
        referenced = {c.lower() for c in re.findall(r'cid:([^"\'\s>)]+)', content, re.I)}
        has_external = bool(re.search(r'<img[^>]+src\s*=\s*["\']?https?:|url\(\s*["\']?https?:', content, re.I))
    visible = [a for a in atts if not ((a["cid"] or "").lower() in referenced or
                                       (a["hidden"] and (a["mime"] or "").startswith("image/")))]
    with pstutil.LOCK:
        m = pst_item(row)
        p = pstutil.props(m)
        extra = pstutil.extra_fields(p, row["cls"] or "")
        has_headers = bool(pstutil._safe(lambda: m.transport_headers)) if hasattr(m, "transport_headers") else False
    extra = [(k, f_data(v.strftime("%Y-%m-%d %H:%M:%S")) if isinstance(v, datetime.datetime) else v)
             for k, v in extra]
    archive = conn.execute("SELECT name FROM archives WHERE id=?", (row["archive_id"],)).fetchone()
    audit("podgląd", mid)
    return render_template(
        "panel.html", m=row, atts=visible, extra=extra, has_headers=has_headers, kind=kind,
        has_external=has_external, folder=" › ".join(folder_path(row["folder_id"])),
        archive=archive["name"] if archive else "", empty=not (content or "").strip())


CSP_BODY = ("default-src 'none'; img-src 'self' data:%(ext)s; style-src 'unsafe-inline'%(ext)s; "
            "font-src data:%(ext)s; form-action 'none'; frame-ancestors 'self'")
_LINK = re.compile(r"(https?://[^\s<>\"']+)")


def prepare_html(mid, content, base_style=True):
    h = content
    h = re.sub(r"<script\b.*?</script\s*>", "", h, flags=re.I | re.S)
    h = re.sub(r"<meta[^>]+http-equiv\s*=\s*[\"']?refresh[^>]*>", "", h, flags=re.I)
    h = re.sub(r"<base\b[^>]*>", "", h, flags=re.I)
    h = re.sub(r"(<[^>]+?)\son[a-z]+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", r"\1", h, flags=re.I)
    h = re.sub(r"cid:([^\"'\s>)]+)", lambda mm: url_for("cid", mid=mid, cid=mm.group(1)), h, flags=re.I)
    return h


BODY_STYLE = ("<base target=\"_blank\"><style>html{background:#fff}body{font-family:'Segoe UI',Arial,sans-serif;"
              "font-size:14px;color:#1f2328;margin:16px;word-wrap:break-word}img{max-width:100%;height:auto}"
              "pre.txt{white-space:pre-wrap;font-family:inherit;margin:0}</style>")


def text_to_html(text):
    out, pos = [], 0
    text = text or ""
    for mm in _LINK.finditer(text):
        url = mm.group(1).rstrip(".,;:!?)]}")
        out.append(_html.escape(text[pos:mm.start()]))
        out.append('<a href="%s" rel="noreferrer">%s</a>' % (_html.escape(url, quote=True), _html.escape(url)))
        pos = mm.start() + len(url)
    out.append(_html.escape(text[pos:]))
    return '<pre class="txt">%s</pre>' % "".join(out)


@app.route("/m/<int:mid>/body")
def body(mid):
    row = load_message(mid)
    kind, content = message_body(row)
    if kind == "html":
        h = prepare_html(mid, content)
        if re.search(r"<head[^>]*>", h, re.I):
            h = re.sub(r"(<head[^>]*>)", lambda mm: mm.group(1) + BODY_STYLE, h, count=1, flags=re.I)
        else:
            h = BODY_STYLE + h
    elif kind == "text":
        h = "<!DOCTYPE html><html><head><meta charset='utf-8'>%s</head><body>%s</body></html>" % (
            BODY_STYLE, text_to_html(content))
    else:
        h = ("<!DOCTYPE html><html><head><meta charset='utf-8'>%s</head><body><p style='color:#777'>"
             "(brak treści)</p></body></html>" % BODY_STYLE)
    ext = " https: http:" if request.args.get("ext") == "1" else ""
    resp = make_response(h)
    resp.headers["Content-Type"] = "text/html; charset=utf-8"
    resp.headers["Content-Security-Policy"] = CSP_BODY % {"ext": ext}
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "no-store"
    return resp


SAFE_INLINE = {"image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp", "application/pdf"}


def _attachment(mid, idx):
    row = load_message(mid)
    a = get_db().execute("SELECT * FROM attachments WHERE message_id=? AND idx=?", (mid, idx)).fetchone()
    if a is None:
        abort(404)
    if a["method"] == pstutil.ATTACH_EMBEDDED:
        abort(make_response("Osadzonej wiadomości nie da się pobrać w tej wersji programu "
                            "(ograniczenie biblioteki libpff).", 501,
                            {"Content-Type": "text/plain; charset=utf-8"}))
    with pstutil.LOCK:
        m = pst_item(row)
        data = pstutil.read_attachment(m.get_attachment(idx))
    mime = a["mime"] or mimetypes.guess_type(a["name"] or "")[0] or "application/octet-stream"
    return row, a, data, mime


def _send(data, mime, name, inline):
    resp = send_file(io.BytesIO(data), mimetype=mime, as_attachment=not inline,
                     download_name=name or "zalacznik", max_age=0)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    if mime != "application/pdf":  # wbudowana przeglądarka PDF potrzebuje własnych zasobów
        resp.headers["Content-Security-Policy"] = "default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'"
    return resp


@app.route("/m/<int:mid>/att/<int:idx>")
def attachment(mid, idx):
    _, a, data, mime = _attachment(mid, idx)
    if request.args.get("podglad") == "1" and mime not in SAFE_INLINE:
        guessed = mimetypes.guess_type(a["name"] or "")[0]
        if guessed in SAFE_INLINE:
            mime = guessed
    inline = request.args.get("podglad") == "1" and mime in SAFE_INLINE
    audit("załącznik" if not inline else "podgląd załącznika", mid, a["name"])
    return _send(data, mime, a["name"], inline)


@app.route("/m/<int:mid>/cid/<path:cid>")
def cid(mid, cid):
    conn = get_db()
    a = conn.execute("SELECT idx FROM attachments WHERE message_id=? AND lower(cid)=lower(?)", (mid, cid)).fetchone()
    if a is None:
        a = conn.execute("SELECT idx FROM attachments WHERE message_id=? AND lower(name)=lower(?)",
                         (mid, cid.split("@")[0])).fetchone()
    if a is None:
        abort(404)
    _, att, data, mime = _attachment(mid, a["idx"])
    if not mime.startswith("image/") or mime == "image/svg+xml":
        abort(404)
    return _send(data, mime, att["name"], True)


@app.route("/m/<int:mid>/naglowki")
def headers(mid):
    row = load_message(mid)
    with pstutil.LOCK:
        m = pst_item(row)
        th = pstutil._safe(lambda: m.transport_headers) or "(brak nagłówków internetowych - np. wiadomość wewnętrzna lub szkic)"
    resp = make_response(th)
    resp.headers["Content-Type"] = "text/plain; charset=utf-8"
    return resp


def _safe_filename(s, ext):
    s = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", s or "").strip(" .") or "wiadomosc"
    return s[:120] + ext


def build_eml(row):
    with pstutil.LOCK:
        m = pst_item(row)
        p = pstutil.props(m)
        th = pstutil._safe(lambda: m.transport_headers) if hasattr(m, "transport_headers") else None
        kind, content = pstutil.get_body(m, p) if hasattr(m, "html_body") else ("", "")
        atts = []
        for a in pstutil.attachments_meta(m) if hasattr(m, "number_of_attachments") else []:
            if a["method"] == pstutil.ATTACH_EMBEDDED:
                continue
            try:
                data = pstutil.read_attachment(m.get_attachment(a["idx"]))
            except Exception:
                continue
            atts.append((a, data))

    msg = EmailMessage(policy=email.policy.default)
    copied = set()
    if th:
        try:
            hp = HeaderParser(policy=email.policy.compat32).parsestr(th)
            for h in ("From", "Sender", "Reply-To", "To", "Cc", "Date", "Subject", "Message-ID",
                      "In-Reply-To", "References"):
                v = hp.get(h)
                if v:
                    try:
                        msg[h] = str(email.header.make_header(email.header.decode_header(v))).replace("\r", "").replace("\n", " ")
                        copied.add(h)
                    except Exception:
                        pass
        except Exception:
            pass
    if "From" not in copied and (row["sender_name"] or row["sender_email"]):
        msg["From"] = email.utils.formataddr((row["sender_name"] or "", row["sender_email"] or ""))
    if "To" not in copied and row["to_text"]:
        msg["To"] = row["to_text"].replace(";", ",")
    if "Cc" not in copied and row["cc_text"]:
        msg["Cc"] = row["cc_text"].replace(";", ",")
    if "Subject" not in copied:
        msg["Subject"] = row["subject"] or ""
    if "Date" not in copied and row["dt"]:
        msg["Date"] = email.utils.format_datetime(
            datetime.datetime.strptime(row["dt"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC))
    if "Message-ID" not in copied and row["internet_id"]:
        msg["Message-ID"] = row["internet_id"]
    msg["X-Eksport"] = "PST-Przegladarka; archiwum PST, plik %s" % row["file_id"]

    if kind == "html":
        msg.set_content(textutil.html_to_text(content) or " ")
        msg.add_alternative(content, subtype="html")
    else:
        msg.set_content(content or "")
    for a, data in atts:
        mime = a["mime"] or mimetypes.guess_type(a["name"] or "")[0] or "application/octet-stream"
        maintype, _, subtype = mime.partition("/")
        if not subtype:
            maintype, subtype = "application", "octet-stream"
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=a["name"],
                           disposition="inline" if a["hidden"] else "attachment")
        if a["cid"]:
            msg.get_payload()[-1]["Content-ID"] = "<%s>" % a["cid"]
    return msg.as_bytes(policy=email.policy.SMTP)


@app.route("/m/<int:mid>/eml")
def eml(mid):
    row = load_message(mid)
    data = build_eml(row)
    audit("eksport .eml", mid)
    return send_file(io.BytesIO(data), mimetype="message/rfc822", as_attachment=True,
                     download_name=_safe_filename(row["subject"], ".eml"), max_age=0)


@app.route("/m/<int:mid>/druk")
def druk(mid):
    row = load_message(mid)
    kind, content = message_body(row)
    styles, inner = "", ""
    if kind == "html":
        h = prepare_html(mid, content)
        styles = "".join(re.findall(r"<style\b.*?</style\s*>", h, flags=re.I | re.S))
        mm = re.search(r"<body[^>]*>(.*)</body\s*>", h, flags=re.I | re.S)
        inner = mm.group(1) if mm else re.sub(r"<head\b.*?</head\s*>", "", h, flags=re.I | re.S)
    elif kind == "text":
        inner = text_to_html(content)
    atts = get_db().execute("SELECT name, size FROM attachments WHERE message_id=? AND hidden=0 ORDER BY idx",
                            (mid,)).fetchall()
    nonce = secrets.token_urlsafe(12)
    audit("wydruk", mid)
    resp = make_response(render_template(
        "druk.html", m=row, styles=Markup(styles), inner=Markup(inner), atts=atts, nonce=nonce,
        folder=" › ".join(folder_path(row["folder_id"])), printed=datetime.datetime.now()))
    resp.headers["Content-Security-Policy"] = (
        "default-src 'none'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        "script-src 'nonce-%s'; form-action 'none'" % nonce)
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


@app.route("/archiwa")
def archiwa():
    conn = get_db()
    archives = conn.execute(
        """SELECT a.*, (SELECT COUNT(*) FROM messages m WHERE m.archive_id=a.id) AS n,
                  (SELECT MIN(dt) FROM messages m WHERE m.archive_id=a.id) AS dmin,
                  (SELECT MAX(dt) FROM messages m WHERE m.archive_id=a.id) AS dmax
           FROM archives a ORDER BY a.name COLLATE NOCASE""").fetchall()
    files = conn.execute("SELECT * FROM pst_files ORDER BY archive_id, name").fetchall()
    by_arch = collections.defaultdict(list)
    for f in files:
        by_arch[f["archive_id"]].append(dict(f, exists=os.path.exists(f["path"])))
    size = os.path.getsize(db.DB_PATH) if os.path.exists(db.DB_PATH) else 0
    return render_template("archiwa.html", archives=archives, files=by_arch, db_path=db.DB_PATH, db_size=size)


@app.route("/dziennik")
def dziennik():
    rows = get_db().execute(
        """SELECT l.*, m.subject, a.name AS archive_name FROM access_log l
           LEFT JOIN messages m ON m.id=l.message_id LEFT JOIN archives a ON a.id=m.archive_id
           ORDER BY l.id DESC LIMIT 1000""").fetchall()
    return render_template("dziennik.html", rows=rows)


@app.context_processor
def _ctx():
    return {"app_title": "Przeglądarka archiwów PST"}


def main():
    import argparse
    import webbrowser
    ap = argparse.ArgumentParser(description="Przeglądarka archiwów PST")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1",
                    help="adres nasłuchu (domyślnie tylko ten komputer)")
    ap.add_argument("--bez-przegladarki", action="store_true", help="nie otwieraj przeglądarki")
    args = ap.parse_args()
    conn = db.connect()
    db.init(conn)
    conn.close()
    url = "http://%s:%d/" % ("127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host, args.port)
    print("Przeglądarka archiwów PST działa pod adresem: %s" % url)
    print("Indeks: %s" % db.DB_PATH)
    print("Aby zakończyć, zamknij to okno (albo Ctrl+C).")
    if not args.bez_przegladarki:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        from waitress import serve
        serve(app, host=args.host, port=args.port, threads=4, _quiet=True)
    except ImportError:
        app.run(host=args.host, port=args.port, threaded=True)
