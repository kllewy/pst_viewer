"""Pomocnicze funkcje tekstowe: zwijanie znaków do wyszukiwania, HTML -> tekst, strony kodowe."""
import html as _html
import re
import unicodedata

# Litery, które nie rozkładają się w Unicode na "literę + znak diakrytyczny".
_FOLD_EXTRA = str.maketrans({
    "ł": "l", "Ł": "l", "đ": "d", "Đ": "d", "ø": "o", "Ø": "o",
    "ß": "ss", "æ": "ae", "Æ": "ae", "œ": "oe", "Œ": "oe", "ı": "i",
})
_COMBINING = re.compile(r"[̀-ͯ]")


def fold(s):
    """'Zażółć ŁÓDŹ' -> 'zazolc lodz'. Ta sama funkcja dla indeksu i dla zapytań."""
    if not s:
        return ""
    s = s.translate(_FOLD_EXTRA)
    s = unicodedata.normalize("NFKD", s)
    s = _COMBINING.sub("", s)
    return s.lower()


_RE_DROP = re.compile(r"<(head|style|script|title|xml)\b.*?</\1\s*>|<!--.*?-->", re.I | re.S)
_RE_BREAK = re.compile(r"<\s*(br|/p|/div|/tr|/li|/h\d|/table|hr)\b[^>]*>", re.I)
_RE_CELL = re.compile(r"<\s*/t[dh]\s*>", re.I)
_RE_TAG = re.compile(r"<[^>]+>")
_RE_SPACES = re.compile(r"[ \t ]+")
_RE_LINES = re.compile(r"\n\s*\n\s*\n+")


def html_to_text(h):
    if not h:
        return ""
    h = _RE_DROP.sub(" ", h)
    h = _RE_BREAK.sub("\n", h)
    h = _RE_CELL.sub("\t", h)
    h = _RE_TAG.sub("", h)
    h = _html.unescape(h)
    h = _RE_SPACES.sub(" ", h)
    h = _RE_LINES.sub("\n\n", h)
    return h.strip()


# Strony kodowe Windows (PR_INTERNET_CPID) -> nazwy kodeków Pythona
_CP_NAMES = {
    65001: "utf-8", 1200: "utf-16-le", 1201: "utf-16-be", 20127: "ascii",
    20866: "koi8_r", 21866: "koi8_u", 50220: "iso2022_jp", 50221: "iso2022_jp",
    50222: "iso2022_jp", 51932: "euc_jp", 51949: "euc_kr", 52936: "hz",
    54936: "gb18030", 936: "gbk", 932: "cp932", 949: "cp949", 950: "big5",
    10000: "mac_roman", 10029: "mac_latin2",
}
for _n in range(1, 17):
    _CP_NAMES[28590 + _n] = "iso8859_%d" % _n


def codec_for_cp(cp):
    if not cp:
        return None
    name = _CP_NAMES.get(cp) or "cp%d" % cp
    try:
        "".encode(name)
        return name
    except LookupError:
        return None


_RE_META_CHARSET = re.compile(rb"<meta[^>]+charset\s*=\s*[\"']?([A-Za-z0-9_\-:.]+)", re.I)


def decode_bytes(data, cp=None, fallback="cp1250"):
    """Dekoduje bajty treści: najpierw wg PR_INTERNET_CPID, potem <meta charset>, UTF-8, Windows-1250."""
    if data is None:
        return ""
    if isinstance(data, str):
        return data
    # Poprawny UTF-8 z polskimi znakami prawie nigdy nie jest przypadkiem - ma pierwszeństwo,
    # bo PR_INTERNET_CPID bywa ustawiony błędnie.
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    tried = []
    name = codec_for_cp(cp)
    if name:
        tried.append(name)
    m = _RE_META_CHARSET.search(data[:4096])
    if m:
        tried.append(m.group(1).decode("ascii", "ignore"))
    tried += ["utf-8", fallback]
    for enc in tried:
        try:
            return data.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode(fallback, errors="replace")


def human_size(n):
    if n is None:
        return ""
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit)).replace(".", ",")
        n /= 1024
