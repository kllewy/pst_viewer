"""Odczyt plików PST (tylko do odczytu) przez bibliotekę libpff (pypff)."""
import datetime
import email
import email.policy
import email.utils
import os
import re
import threading
from email.parser import HeaderParser

import pypff

from . import rtf, textutil

LOCK = threading.RLock()  # pypff nie jest bezpieczne wątkowo

# Właściwości MAPI
PR_MESSAGE_CLASS = 0x001A
PR_SUBJECT = 0x0037
PR_CLIENT_SUBMIT_TIME = 0x0039
PR_SENT_REPRESENTING_NAME = 0x0042
PR_SENT_REPRESENTING_EMAIL = 0x0065
PR_START_DATE = 0x0060
PR_END_DATE = 0x0061
PR_SENDER_NAME = 0x0C1A
PR_SENDER_EMAIL = 0x0C1F
PR_DISPLAY_BCC = 0x0E02
PR_DISPLAY_CC = 0x0E03
PR_DISPLAY_TO = 0x0E04
PR_DELIVERY_TIME = 0x0E06
PR_MESSAGE_SIZE = 0x0E08
PR_INTERNET_MESSAGE_ID = 0x1035
PR_DISPLAY_NAME = 0x3001
PR_EMAIL_ADDRESS = 0x3003
PR_CREATION_TIME = 0x3007
PR_SEARCH_KEY = 0x300B
PR_SMTP_ADDRESS = 0x39FE
PR_RECIPIENT_TYPE = 0x0C15
PR_INTERNET_CPID = 0x3FDE
PR_CONTAINER_CLASS = 0x3613
PR_SENDER_SMTP = 0x5D01
PR_SENT_REPRESENTING_SMTP = 0x5D02
PR_ATTACH_SIZE = 0x0E20
PR_ATTACH_FILENAME = 0x3704
PR_ATTACH_METHOD = 0x3705
PR_ATTACH_LONG_FILENAME = 0x3707
PR_ATTACH_MIME_TAG = 0x370E
PR_ATTACH_CONTENT_ID = 0x3712
PR_ATTACHMENT_HIDDEN = 0x7FFE
# kontakty
PR_GIVEN_NAME = 0x3A06
PR_SURNAME = 0x3A11
PR_COMPANY = 0x3A16
PR_TITLE = 0x3A17
PR_BUSINESS_PHONE = 0x3A08
PR_HOME_PHONE = 0x3A09
PR_MOBILE_PHONE = 0x3A1C

ATTACH_EMBEDDED = 5

# Elementy techniczne Outlooka/Exchange, których nie pokazujemy
SKIP_CLASSES = (
    "IPM.Configuration.", "IPM.Microsoft.ScheduleData.", "IPM.Microsoft.FolderDesign.",
    "IPM.ExtendedRule.", "IPM.Rule.", "IPM.RuleOrganizer", "IPM.AbchPerson",
    "IPM.Network", "IPM.Aggregation", "IPM.ContentClassDef", "IPM.Microsoft.WunderBar",
    "IPM.Microsoft.CustomizeQATab", "IPM.Microsoft.SearchFolder",
)

FOLDER_KINDS = {
    "IPF.Note": "mail", "IPF.Appointment": "calendar", "IPF.Contact": "contacts",
    "IPF.Task": "tasks", "IPF.StickyNote": "notes", "IPF.Journal": "journal",
}


def _safe(fn, default=None):
    try:
        v = fn()
        return default if v is None else v
    except Exception:
        return default


class PstFile:
    """Otwarty plik PST. Najpierw bezpośrednio, awaryjnie przez obiekt pliku Pythona."""

    def __init__(self, path):
        self.path = path
        self._fh = None
        self.f = pypff.file()
        _safe(lambda: self.f.set_ascii_codepage("windows-1250"))
        try:
            self.f.open(path)
        except Exception:
            self._fh = open(path, "rb")
            self.f = pypff.file()
            _safe(lambda: self.f.set_ascii_codepage("windows-1250"))
            self.f.open_file_object(self._fh)

    @property
    def root(self):
        return self.f.root_folder

    def item_at(self, loc):
        """loc = 'i/j/k:n' -> n-ty element w folderze o ścieżce indeksów i/j/k."""
        fpath, _, idx = loc.partition(":")
        fo = self.f.root_folder
        if fpath:
            for k in fpath.split("/"):
                fo = fo.get_sub_folder(int(k))
        return fo.get_sub_message(int(idx))

    def close(self):
        _safe(self.f.close)
        if self._fh:
            _safe(self._fh.close)


# ---------- właściwości ----------

def props(item, rs=0):
    try:
        r = item.get_record_set(rs)
    except Exception:
        return {}
    d = {}
    try:
        for e in r.entries:
            d.setdefault(e.entry_type, e)
    except Exception:
        pass
    return d


def pstr(p, key):
    e = p.get(key)
    if e is None:
        return None
    s = None
    try:
        s = e.data_as_string
    except Exception:
        data = _safe(lambda: e.data)
        if isinstance(data, bytes):
            s = data.decode("utf-8", errors="replace")
    if s is None:
        return None
    s = s.replace("\x00", "").strip()
    return s or None


def pint(p, key):
    e = p.get(key)
    if e is None:
        return None
    return _safe(lambda: e.data_as_integer)


def pbool(p, key):
    e = p.get(key)
    if e is None:
        return False
    v = _safe(lambda: e.data_as_boolean)
    if v is None:
        data = _safe(lambda: e.data) or b""
        return any(data)
    return bool(v)


def pdt(p, key):
    e = p.get(key)
    if e is None:
        return None
    v = _safe(lambda: e.data_as_datetime)
    if isinstance(v, datetime.datetime) and v.year >= 1980:
        return v
    return None


def pbin(p, key):
    e = p.get(key)
    if e is None:
        return None
    return _safe(lambda: e.data)


def clean_subject(s):
    if s and s[0] == "\x01" and len(s) >= 2:
        s = s[2:]
    return (s or "").replace("\x00", "").strip()


# ---------- adresy ----------

def _valid_email(s):
    return bool(s) and "@" in s and not s.startswith("/")


def fmt_addr(name, addr):
    name = (name or "").strip().strip("'\"")
    addr = (addr or "").strip()
    if name and addr and name.lower() != addr.lower():
        return "%s <%s>" % (name, addr)
    return name or addr


def header_from(th):
    if not th:
        return None, None
    try:
        h = HeaderParser(policy=email.policy.default).parsestr(th)
        v = h.get("From")
        if v:
            name, addr = email.utils.parseaddr(str(v))
            return name or None, addr or None
    except Exception:
        pass
    return None, None


def recipients(m, p):
    """Lista (typ, nazwa, adres); typ: 1=Do, 2=DW, 3=UDW."""
    out = []
    r = _safe(lambda: m.recipients)
    if r is not None:
        n = _safe(lambda: r.number_of_record_sets, 0)
        for j in range(n):
            rp = props(r, j)
            if not rp:
                continue
            typ = pint(rp, PR_RECIPIENT_TYPE) or 1
            name = pstr(rp, PR_DISPLAY_NAME)
            addr = pstr(rp, PR_SMTP_ADDRESS)
            if not _valid_email(addr):
                addr = pstr(rp, PR_EMAIL_ADDRESS)
            if not _valid_email(addr):
                sk = pbin(rp, PR_SEARCH_KEY)
                if isinstance(sk, bytes) and sk[:5].upper() == b"SMTP:":
                    addr = sk[5:].rstrip(b"\x00").decode("ascii", "ignore").lower()
            if not _valid_email(addr):
                addr = None
            out.append((typ & 0x0F, name, addr))
    if not out:
        for typ, key in ((1, PR_DISPLAY_TO), (2, PR_DISPLAY_CC), (3, PR_DISPLAY_BCC)):
            s = pstr(p, key)
            if s:
                for part in s.split(";"):
                    if part.strip():
                        out.append((typ, part.strip(), None))
    return out


# ---------- treść ----------

def _signed_mime(m):
    """Wiadomości podpisane S/MIME: treść leży w załączniku multipart/signed."""
    n = _safe(lambda: m.number_of_attachments, 0)
    for i in range(n):
        at = _safe(lambda: m.get_attachment(i))
        if at is None:
            continue
        ap = props(at)
        mime = (pstr(ap, PR_ATTACH_MIME_TAG) or "").lower()
        name = (pstr(ap, PR_ATTACH_LONG_FILENAME) or pstr(ap, PR_ATTACH_FILENAME) or "").lower()
        if mime == "multipart/signed" or name == "smime.p7m" and mime != "application/pkcs7-mime":
            data = read_attachment(at)
            if data:
                try:
                    return email.message_from_bytes(data, policy=email.policy.default)
                except Exception:
                    return None
    return None


def _mime_body(msg):
    try:
        part = msg.get_body(preferencelist=("html", "plain"))
        if part is None:
            return "", ""
        txt = part.get_content()
        return ("html" if part.get_content_subtype() == "html" else "text"), txt
    except Exception:
        return "", ""


def get_body(m, p=None):
    """(rodzaj, treść) do wyświetlenia: 'html' | 'text' | ''."""
    p = p if p is not None else props(m)
    hb = _safe(lambda: m.html_body)
    if hb:
        return "html", textutil.decode_bytes(hb, pint(p, PR_INTERNET_CPID))
    pb = _safe(lambda: m.plain_text_body)
    if pb:
        return "text", textutil.decode_bytes(pb, 65001)
    rb = _safe(lambda: m.rtf_body)
    if rb:
        try:
            return rtf.convert(rb)
        except Exception:
            pass
    cls = pstr(p, PR_MESSAGE_CLASS) or ""
    if cls.upper().startswith("IPM.NOTE.SMIME"):
        sm = _signed_mime(m)
        if sm is not None:
            return _mime_body(sm)
    return "", ""


def index_text(m, p):
    """Tekst do indeksu pełnotekstowego (najtańsza dostępna wersja treści)."""
    pb = _safe(lambda: m.plain_text_body)
    if pb:
        return textutil.decode_bytes(pb, 65001)
    kind, content = get_body(m, p)
    if kind == "html":
        return textutil.html_to_text(content)
    return content or ""


# ---------- załączniki ----------

def read_attachment(at):
    size = _safe(lambda: at.size, 0)
    if not size:
        return b""
    at.seek_offset(0)
    return at.read_buffer(size)


def attachments_meta(m):
    res = []
    n = _safe(lambda: m.number_of_attachments, 0)
    for i in range(n):
        at = _safe(lambda: m.get_attachment(i))
        if at is None:
            res.append(dict(idx=i, name="(uszkodzony załącznik %d)" % (i + 1), size=None,
                            mime=None, cid=None, method=0, hidden=False))
            continue
        ap = props(at)
        method = pint(ap, PR_ATTACH_METHOD) or 1
        name = (pstr(ap, PR_ATTACH_LONG_FILENAME) or pstr(ap, PR_ATTACH_FILENAME)
                or pstr(ap, PR_DISPLAY_NAME))
        if method == ATTACH_EMBEDDED:
            name = (name or "Wiadomość") + " (osadzona wiadomość)"
            size = pint(ap, PR_ATTACH_SIZE)
        else:
            size = _safe(lambda: at.size) or pint(ap, PR_ATTACH_SIZE)
        cid = pstr(ap, PR_ATTACH_CONTENT_ID)
        if cid:
            cid = cid.strip("<>")
        res.append(dict(
            idx=i, name=name or "zalacznik_%d" % (i + 1), size=size,
            mime=(pstr(ap, PR_ATTACH_MIME_TAG) or "").lower() or None,
            cid=cid, method=method, hidden=pbool(ap, PR_ATTACHMENT_HIDDEN)))
    return res


# ---------- metadane elementu ----------

def message_class(p):
    return pstr(p, PR_MESSAGE_CLASS) or "IPM.Note"


def should_skip(cls):
    return any(cls.startswith(x) for x in SKIP_CLASSES)


def item_date(p):
    for key in (PR_DELIVERY_TIME, PR_CLIENT_SUBMIT_TIME, PR_CREATION_TIME):
        d = pdt(p, key)
        if d:
            return d
    return None


def extract(m, p=None):
    """Metadane do indeksu."""
    p = p if p is not None else props(m)
    cls = message_class(p)
    subject = clean_subject(_safe(lambda: m.subject) or pstr(p, PR_SUBJECT) or "")
    if not subject and cls.startswith("IPM.Contact"):
        subject = pstr(p, PR_DISPLAY_NAME) or ""
    sender_name = (pstr(p, PR_SENT_REPRESENTING_NAME) or pstr(p, PR_SENDER_NAME)
                   or _safe(lambda: m.sender_name))
    sender_email = None
    for key in (PR_SENT_REPRESENTING_SMTP, PR_SENDER_SMTP, PR_SENT_REPRESENTING_EMAIL, PR_SENDER_EMAIL):
        v = pstr(p, key)
        if _valid_email(v):
            sender_email = v
            break
    th = None
    if (not sender_email or not sender_name) and isinstance(m, pypff.message):
        th = _safe(lambda: m.transport_headers)
        hn, ha = header_from(th)
        sender_name = sender_name or hn
        sender_email = sender_email or (ha if _valid_email(ha) else None)
    rcpts = recipients(m, p) if isinstance(m, pypff.message) else []
    groups = {1: [], 2: [], 3: []}
    for typ, name, addr in rcpts:
        groups.get(typ, groups[1]).append(fmt_addr(name, addr))
    dt = item_date(p)
    return dict(
        cls=cls,
        subject=subject,
        sender_name=sender_name,
        sender_email=sender_email,
        to_text="; ".join(x for x in groups[1] if x),
        cc_text="; ".join(x for x in groups[2] if x),
        bcc_text="; ".join(x for x in groups[3] if x),
        dt=dt.strftime("%Y-%m-%d %H:%M:%S") if dt else None,
        size=pint(p, PR_MESSAGE_SIZE),
        internet_id=pstr(p, PR_INTERNET_MESSAGE_ID),
        recipients=rcpts,
        transport_headers=th,
    )


def extra_fields(p, cls):
    """Dodatkowe pola dla spotkań i kontaktów (pokazywane w podglądzie)."""
    out = []
    if cls.startswith(("IPM.Schedule.Meeting", "IPM.Appointment")):
        s, e = pdt(p, PR_START_DATE), pdt(p, PR_END_DATE)
        if s:
            out.append(("Początek", s))
        if e:
            out.append(("Koniec", e))
    if cls.startswith("IPM.Contact"):
        for label, key in (("Imię", PR_GIVEN_NAME), ("Nazwisko", PR_SURNAME),
                           ("Firma", PR_COMPANY), ("Stanowisko", PR_TITLE),
                           ("Tel. służbowy", PR_BUSINESS_PHONE), ("Tel. domowy", PR_HOME_PHONE),
                           ("Tel. komórkowy", PR_MOBILE_PHONE)):
            v = pstr(p, key)
            if v:
                out.append((label, v))
    return out


def folder_kind(fo):
    cc = pstr(props(fo), PR_CONTAINER_CLASS) or ""
    for prefix, kind in FOLDER_KINDS.items():
        if cc.startswith(prefix):
            return kind
    return ""


def count_messages(fo):
    n = _safe(lambda: fo.number_of_sub_messages, 0)
    for i in range(_safe(lambda: fo.number_of_sub_folders, 0)):
        sub = _safe(lambda: fo.get_sub_folder(i))
        if sub is not None:
            n += count_messages(sub)
    return n


def default_archive_name(filename):
    base = os.path.basename(filename)
    base = re.sub(r"\.(pst|ost)$", "", base, flags=re.I)
    base = re.sub(r"\.\d{3}$", "", base)  # części eksportu Purview: .001, .002 ...
    return base
