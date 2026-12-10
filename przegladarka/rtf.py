"""Konwersja treści RTF z Outlooka na tekst lub HTML.

Obsługuje:
- RTF z zakapsułkowanym HTML (\\fromhtml1) -> odtworzony HTML ([MS-OXRTFEX]),
- RTF z zakapsułkowanym tekstem (\\fromtext) i zwykły RTF z Worda -> czysty tekst.
Polskie znaki: \\ansicpg, \\fcharset czcionek (238 = Windows-1250), \\'hh oraz \\uN.
"""
import re

_TOKEN = re.compile(
    rb"\\([a-zA-Z]{1,32})(-?\d{1,10})? ?"   # 1,2: słowo sterujące + parametr
    rb"|\\'([0-9a-fA-F]{2})"                 # 3: bajt szesnastkowo
    rb"|\\([^a-zA-Z'])"                      # 4: symbol sterujący
    rb"|([{}])"                              # 5: grupa
    rb"|[\r\n]+"                             # znaki nowej linii w źródle są ignorowane
    rb"|([^\\{}\r\n]+)"                      # 6: zwykły tekst
)

# Grupy, których zawartość nie jest treścią wiadomości.
_SKIP_DEST = {
    b"colortbl", b"stylesheet", b"info", b"pict", b"object", b"objdata",
    b"header", b"headerl", b"headerr", b"headerf", b"footer", b"footerl",
    b"footerr", b"footerf", b"listtable", b"listoverridetable", b"rsidtbl",
    b"generator", b"xmlnstbl", b"mmathPr", b"themedata", b"colorschememapping",
    b"latentstyles", b"datastore", b"filetbl", b"revtbl", b"pgdsctbl",
    b"fldinst", b"shpinst", b"nonshppict", b"xe", b"tc", b"bkmkstart",
    b"bkmkend", b"protusertbl", b"wgrffmtfilter", b"defchp", b"defpap",
    b"pnseclvl", b"userprops", b"docvar", b"ftnsep", b"ftnsepc", b"aftnsep",
    b"aftnsepc", b"fchars", b"lchars", b"mhtmltag", b"panose", b"falt",
}

_CHARSET_CP = {
    0: 1252, 2: 0, 77: 10000, 128: 932, 129: 949, 130: 1361, 134: 936,
    136: 950, 161: 1253, 162: 1254, 163: 1258, 177: 1255, 178: 1256,
    186: 1257, 204: 1251, 222: 874, 238: 1250, 254: 437, 255: 850,
}

_SYMBOLS = {
    b"par": "\n", b"line": "\n", b"sect": "\n", b"page": "\n", b"row": "\n",
    b"tab": "\t", b"cell": "\t", b"emdash": "\u2014", b"endash": "\u2013",
    b"bullet": "\u2022", b"lquote": "\u2018", b"rquote": "\u2019",
    b"ldblquote": "\u201c", b"rdblquote": "\u201d", b"emspace": "\u2003",
    b"enspace": "\u2002", b"qmspace": "\u2005",
}


def _decode(data, cp):
    if not data:
        return ""
    if cp in (0, None):
        cp = 1252
    try:
        return data.decode("cp%d" % cp)
    except (LookupError, UnicodeDecodeError):
        return data.decode("cp1252", errors="replace")


def _skip_group(data, pos):
    """Przewija do końca bieżącej grupy (zakłada, że '{' już zostało zużyte)."""
    depth = 1
    n = len(data)
    while pos < n:
        ch = data[pos]
        if ch == 0x5C:  # backslash
            m = re.match(rb"\\bin(\d+) ?", data[pos:pos + 20])
            if m:
                pos += m.end() + int(m.group(1))
                continue
            pos += 2
            continue
        if ch == 0x7B:
            depth += 1
        elif ch == 0x7D:
            depth -= 1
            if depth == 0:
                return pos + 1
        pos += 1
    return n


def is_html_rtf(rtf):
    return b"\\fromhtml" in rtf[:1024]


def convert(rtf):
    """Zwraca (rodzaj, treść): ('html', str) albo ('text', str)."""
    if isinstance(rtf, str):
        rtf = rtf.encode("latin-1", errors="replace")
    html_mode = is_html_rtf(rtf)
    m = re.search(rb"\\ansicpg(\d+)", rtf[:2048])
    doc_cp = int(m.group(1)) if m else 1252
    m = re.search(rb"\\deff(\d+)", rtf[:2048])
    default_font = int(m.group(1)) if m else None

    fonts = {}           # numer czcionki -> strona kodowa
    out = []
    pending = bytearray()  # bajty \'hh czekające na dekodowanie

    # stan grupy: [uc, cp, htmlrtf, fonttbl, htmltag]
    state = [1, doc_cp, False, False, False]
    stack = []
    group_start = False
    ignorable = False
    skip_chars = 0
    cur_font = None

    def flush():
        if pending:
            emit(_decode(bytes(pending), state[1]))
            pending.clear()

    def emit(text):
        # w trybie HTML tekst w obszarze \htmlrtf jest pomijany (to tylko "RTF-owa" kopia)
        if state[3]:
            return
        if state[2] and not state[4]:
            return
        out.append(text)

    pos = 0
    n = len(rtf)
    while pos < n:
        tm = _TOKEN.match(rtf, pos)
        if not tm:
            pos += 1
            continue
        pos = tm.end()
        word, param, hexb, sym, brace, text = tm.groups()

        if hexb is not None:
            if skip_chars:
                skip_chars -= 1
                continue
            pending.append(int(hexb, 16))
            group_start = False
            continue

        flush()

        if brace is not None:
            if brace == b"{":
                stack.append(list(state))
                group_start = True
                ignorable = False
            else:
                if stack:
                    state = stack.pop()
                group_start = False
                ignorable = False
            continue

        if word is not None:
            p = int(param) if param is not None else None
            if group_start:
                group_start = False
                is_dest = ignorable
                ignorable = False
                if word == b"htmltag":
                    if html_mode:
                        state[4] = True
                        continue
                    pos = _skip_group(rtf, pos)
                    state = stack.pop() if stack else state
                    continue
                if word == b"fonttbl":
                    state[3] = True
                    continue
                if word in _SKIP_DEST or (is_dest and word not in (b"htmltag",)):
                    pos = _skip_group(rtf, pos)
                    state = stack.pop() if stack else state
                    continue
            if word == b"bin" and p:
                pos += p
                continue
            if state[3]:  # tablica czcionek
                if word == b"f":
                    cur_font = p
                elif word == b"fcharset" and cur_font is not None:
                    fonts[cur_font] = _CHARSET_CP.get(p, doc_cp)
                elif word == b"cpg" and cur_font is not None and p:
                    fonts[cur_font] = p
                continue
            if word == b"uc":
                state[0] = p if p is not None else 1
            elif word == b"u" and p is not None:
                if p < 0:
                    p += 65536
                if skip_chars == 0:
                    emit(chr(p) if p < 0x110000 else "")
                skip_chars = state[0]
                continue
            elif word == b"f" and p is not None:
                cp = fonts.get(p)
                if cp:
                    state[1] = cp
            elif word == b"plain":
                if default_font is not None and default_font in fonts:
                    state[1] = fonts[default_font]
            elif word == b"htmlrtf":
                state[2] = (p != 0)
            elif word in _SYMBOLS:
                emit(_SYMBOLS[word] if not html_mode else
                     ("\r\n" if _SYMBOLS[word] == "\n" else _SYMBOLS[word]))
            skip_chars = 0
            continue

        if sym is not None:
            group_start_was = group_start
            group_start = False
            if sym == b"*":
                if group_start_was:
                    group_start = True
                    ignorable = True
                continue
            if skip_chars:
                skip_chars -= 1
                continue
            if sym in (b"\\", b"{", b"}"):
                emit(sym.decode())
            elif sym == b"~":
                emit("\u00a0")
            elif sym == b"_":
                emit("\u2011")
            elif sym == b"\t":
                emit("\t")
            # \- (miękki dywiz) i inne pomijamy
            continue

        if text is not None:
            group_start = False
            if skip_chars:
                k = min(skip_chars, len(text))
                skip_chars -= k
                text = text[k:]
                if not text:
                    continue
            emit(_decode(text, state[1]))

    flush()
    result = "".join(out)
    # pary zastępcze (\u-10179?\u-8907?) -> pełne znaki Unicode
    result = result.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    result = result.replace("\x00", "")
    if html_mode:
        return "html", result
    result = re.sub(r"[ \t]+\n", "\n", result)
    result = re.sub(r"\n{3,}", "\n\n", result).strip()
    return "text", result
