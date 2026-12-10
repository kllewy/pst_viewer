"""Import plików PST do indeksu.

Użycie:
    python importuj.py PLIK.pst [PLIK2.pst ...] [--archiwum NAZWA] [--od-nowa]
    python importuj.py FOLDER            (zaimportuje wszystkie *.pst z folderu)

Plik PST jest otwierany tylko do odczytu. Przerwany import (Ctrl+C) można wznowić,
uruchamiając go ponownie - już zapisane wiadomości są pomijane.
"""
import argparse
import datetime
import glob
import os
import sys
import time
import traceback

from . import db, pstutil
from .textutil import fold

BATCH = 500
MAX_INDEX_CHARS = 200_000


def _now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _fmt_int(n):
    return "{:,}".format(n).replace(",", " ")


def _fmt_eta(sec):
    if sec is None or sec != sec:
        return "?"
    sec = int(sec)
    if sec < 60:
        return "%d s" % sec
    if sec < 3600:
        return "%d min" % (sec // 60 + 1)
    return "%d h %02d min" % (sec // 3600, (sec % 3600) // 60)


class Progress:
    def __init__(self, total, enabled=True):
        self.total = max(total, 1)
        self.done = 0
        self.start = time.time()
        self.last = 0
        self.enabled = enabled

    def step(self, n=1, force=False):
        self.done += n
        now = time.time()
        if not self.enabled or (not force and now - self.last < 0.5):
            return
        self.last = now
        el = now - self.start
        rate = self.done / el if el > 0 else 0
        eta = (self.total - self.done) / rate if rate > 0 else None
        pct = min(100.0, 100.0 * self.done / self.total)
        bar = "#" * int(pct / 4) + "-" * (25 - int(pct / 4))
        sys.stdout.write("\r  [%s] %5.1f%%  %s / %s  (%d/s, zostało ~%s)   " % (
            bar, pct, _fmt_int(self.done), _fmt_int(self.total), rate, _fmt_eta(eta)))
        sys.stdout.flush()


def _archive_id(conn, name):
    row = conn.execute("SELECT id FROM archives WHERE name=?", (name,)).fetchone()
    if row:
        return row[0]
    return conn.execute("INSERT INTO archives(name, created) VALUES (?,?)", (name, _now())).lastrowid


def _ensure_folder(conn, cache, archive_id, parent_id, name, key, kind):
    fid = cache.get(key)
    if fid:
        return fid
    row = conn.execute("SELECT id FROM folders WHERE archive_id=? AND path=?", (archive_id, key)).fetchone()
    if row:
        fid = row[0]
        if kind:
            conn.execute("UPDATE folders SET kind=? WHERE id=? AND (kind IS NULL OR kind='')", (kind, fid))
    else:
        fid = conn.execute(
            "INSERT INTO folders(archive_id, parent_id, name, path, kind) VALUES (?,?,?,?,?)",
            (archive_id, parent_id, name, key, kind)).lastrowid
    cache[key] = fid
    return fid


def delete_file_rows(conn, file_id):
    ids = [r[0] for r in conn.execute("SELECT id FROM messages WHERE file_id=?", (file_id,))]
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        q = ",".join("?" * len(chunk))
        conn.execute("DELETE FROM fts WHERE rowid IN (%s)" % q, chunk)
        conn.execute("DELETE FROM attachments WHERE message_id IN (%s)" % q, chunk)
    conn.execute("DELETE FROM messages WHERE file_id=?", (file_id,))


def recount_folders(conn, archive_id):
    conn.execute("""UPDATE folders SET items=(SELECT COUNT(*) FROM messages m WHERE m.folder_id=folders.id)
                    WHERE archive_id=?""", (archive_id,))
    rows = conn.execute("SELECT id, parent_id, items FROM folders WHERE archive_id=?", (archive_id,)).fetchall()
    children, items = {}, {}
    for fid, parent, n in rows:
        items[fid] = n
        children.setdefault(parent, []).append(fid)

    totals = {}

    def total(fid):
        t = items[fid] + sum(total(c) for c in children.get(fid, []))
        totals[fid] = t
        return t

    for root in children.get(None, []):
        total(root)
    conn.executemany("UPDATE folders SET total=? WHERE id=?", [(t, f) for f, t in totals.items()])


def import_file(conn, path, archive_name=None, force=False, show=True, log=None):
    path = os.path.abspath(path)
    st = os.stat(path)
    name = os.path.basename(path)
    out = print if show else (lambda *a, **k: None)

    row = conn.execute("SELECT * FROM pst_files WHERE path=?", (path,)).fetchone()
    if row is None and not force:
        same = conn.execute("SELECT * FROM pst_files WHERE name=? AND size=? AND status='gotowy'",
                            (name, st.st_size)).fetchone()
        if same and not os.path.exists(same["path"]):
            conn.execute("UPDATE pst_files SET path=?, mtime=? WHERE id=?", (path, st.st_mtime, same["id"]))
            conn.commit()
            out("  Ten plik był już zaimportowany z innego miejsca - zaktualizowano tylko ścieżkę.")
            return "przeniesiony"
        if same:
            out("  Ten sam plik (nazwa i rozmiar) jest już w indeksie z lokalizacji:\n    %s\n"
                "  Pomijam, żeby nie dublować wiadomości. Użyj --od-nowa, jeśli to jednak inny plik." % same["path"])
            return "pominiety"
    if row is not None and row["status"] == "gotowy" and not force:
        if row["size"] == st.st_size:
            out("  Plik jest już zaimportowany (%s wiadomości). Użyj --od-nowa, aby zaimportować ponownie."
                % _fmt_int(row["items"]))
            return "pominiety"
        out("  Plik zmienił rozmiar od ostatniego importu - importuję ponownie.")
        force = True

    archive_id = _archive_id(conn, archive_name or pstutil.default_archive_name(name))
    if row is None:
        file_id = conn.execute(
            "INSERT INTO pst_files(archive_id, path, name, size, mtime, status, started) VALUES (?,?,?,?,?,?,?)",
            (archive_id, path, name, st.st_size, st.st_mtime, "w toku", _now())).lastrowid
    else:
        file_id = row["id"]
        if force:
            out("  Usuwam poprzedni indeks tego pliku...")
            delete_file_rows(conn, file_id)
        conn.execute("UPDATE pst_files SET archive_id=?, size=?, mtime=?, status='w toku', started=? WHERE id=?",
                     (archive_id, st.st_size, st.st_mtime, _now(), file_id))
    conn.commit()

    done_locs = {r[0] for r in conn.execute("SELECT loc FROM messages WHERE file_id=?", (file_id,))}
    if done_locs:
        out("  Wznawiam przerwany import (już zapisane: %s)." % _fmt_int(len(done_locs)))

    with pstutil.LOCK:
        pst = pstutil.PstFile(path)
    out("  Liczę elementy...")
    total = pstutil.count_messages(pst.root)
    out("  Elementów w pliku: %s" % _fmt_int(total))
    prog = Progress(total, enabled=show)
    stats = {"ok": 0, "err": 0, "skip": 0}
    cache = {}
    fts_virtual = db.fts_is_virtual(conn)
    pending = 0

    def log_error(loc, exc):
        stats["err"] += 1
        if log:
            log.write("%s\t%s\t%s\t%s\n" % (_now(), name, loc, repr(exc)))
            log.flush()

    def walk(fo, idx_path, name_path, parent_id):
        nonlocal pending
        n_sub = pstutil._safe(lambda: fo.number_of_sub_folders, 0)
        for i in range(n_sub):
            sub = pstutil._safe(lambda: fo.get_sub_folder(i))
            if sub is None:
                log_error("/".join(map(str, idx_path + [i])), "nie można otworzyć folderu")
                continue
            fname = pstutil._safe(lambda: sub.name) or "(bez nazwy)"
            key = "\x1f".join(name_path + [fname])
            fid = _ensure_folder(conn, cache, archive_id, parent_id, fname, key, pstutil.folder_kind(sub))
            sub_idx = idx_path + [i]
            loc_prefix = "/".join(map(str, sub_idx)) + ":"
            n_msg = pstutil._safe(lambda: sub.number_of_sub_messages, 0)
            for j in range(n_msg):
                loc = loc_prefix + str(j)
                prog.step()
                if loc in done_locs:
                    continue
                try:
                    m = sub.get_sub_message(j)
                    p = pstutil.props(m)
                    cls = pstutil.message_class(p)
                    if pstutil.should_skip(cls):
                        stats["skip"] += 1
                        continue
                    info = pstutil.extract(m, p)
                    atts = pstutil.attachments_meta(m) if hasattr(m, "number_of_attachments") else []
                    body = pstutil.index_text(m, p) if hasattr(m, "plain_text_body") else ""
                except Exception as exc:  # uszkodzony element - logujemy i jedziemy dalej
                    log_error(loc, exc)
                    continue
                visible = [a for a in atts if not a["hidden"]]
                mid = conn.execute(
                    """INSERT INTO messages(archive_id, folder_id, file_id, loc, cls, subject, sender_name,
                       sender_email, to_text, cc_text, bcc_text, dt, att_count, size, internet_id)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (archive_id, fid, file_id, loc, info["cls"], info["subject"], info["sender_name"],
                     info["sender_email"], info["to_text"], info["cc_text"], info["bcc_text"], info["dt"],
                     len(visible), info["size"], info["internet_id"])).lastrowid
                if atts:
                    conn.executemany(
                        "INSERT INTO attachments(message_id, idx, name, size, mime, cid, method, hidden) VALUES (?,?,?,?,?,?,?,?)",
                        [(mid, a["idx"], a["name"], a["size"], a["mime"], a["cid"], a["method"], int(a["hidden"]))
                         for a in atts])
                rcpt = " ".join("%s %s" % (n or "", a or "") for _, n, a in info["recipients"])
                if not rcpt:
                    rcpt = " ".join([info["to_text"], info["cc_text"], info["bcc_text"]])
                conn.execute(
                    "INSERT INTO fts(rowid, subject, sender, rcpt, body, att) VALUES (?,?,?,?,?,?)",
                    (mid, fold(info["subject"]),
                     fold("%s %s" % (info["sender_name"] or "", info["sender_email"] or "")),
                     fold(rcpt), fold(body[:MAX_INDEX_CHARS]),
                     fold(" ".join(a["name"] for a in atts if a["name"]))))
                stats["ok"] += 1
                pending += 1
                if pending >= BATCH:
                    conn.commit()
                    pending = 0
            walk(sub, sub_idx, name_path + [fname], fid)

    status = "gotowy"
    try:
        with pstutil.LOCK:
            walk(pst.root, [], [], None)
    except KeyboardInterrupt:
        status = "przerwany"
        out("\n  Przerwano. Uruchom import ponownie, aby dokończyć.")
    finally:
        conn.commit()
        prog.step(0, force=True)
        pst.close()

    recount_folders(conn, archive_id)
    n_items = conn.execute("SELECT COUNT(*) FROM messages WHERE file_id=?", (file_id,)).fetchone()[0]
    conn.execute("UPDATE pst_files SET status=?, finished=?, items=?, errors=errors+? WHERE id=?",
                 (status, _now(), n_items, stats["err"], file_id))
    conn.commit()
    if status == "gotowy" and fts_virtual:
        out("\n  Optymalizuję indeks wyszukiwania...")
        conn.execute("INSERT INTO fts(fts) VALUES('optimize')")
        conn.commit()
    out("\n  Zapisano: %s, pominięte elementy techniczne: %s, błędy odczytu: %s"
        % (_fmt_int(stats["ok"]), _fmt_int(stats["skip"]), _fmt_int(stats["err"])))
    if status == "przerwany":
        raise KeyboardInterrupt
    return status


def expand_paths(paths):
    files = []
    for p in paths:
        p = p.strip().strip('"')
        if os.path.isdir(p):
            found = sorted(glob.glob(os.path.join(p, "*.pst")) + glob.glob(os.path.join(p, "*.PST")))
            files.extend(sorted(set(found)))
        elif os.path.isfile(p):
            files.append(p)
        else:
            print("Nie znaleziono: %s" % p)
    return files


def main(argv=None):
    ap = argparse.ArgumentParser(description="Import plików PST do przeglądarki archiwów poczty.")
    ap.add_argument("pliki", nargs="*", help="pliki .pst lub foldery z plikami .pst")
    ap.add_argument("--archiwum", help="nazwa archiwum (domyślnie z nazwy pliku, bez .001/.002)")
    ap.add_argument("--od-nowa", action="store_true", help="zaimportuj ponownie, nawet jeśli plik już jest w indeksie")
    args = ap.parse_args(argv)

    paths = args.pliki
    if not paths:
        try:
            p = input("Podaj ścieżkę do pliku PST (albo przeciągnij go tutaj) i naciśnij Enter:\n> ")
        except EOFError:
            return 1
        paths = [p]
    files = expand_paths(paths)
    if not files:
        print("Brak plików do importu.")
        return 1

    conn = db.connect()
    db.init(conn)
    os.makedirs(db.DATA_DIR, exist_ok=True)
    log_path = os.path.join(db.DATA_DIR, "bledy_importu.log")
    rc = 0
    with open(log_path, "a", encoding="utf-8") as log:
        for i, f in enumerate(files, 1):
            print("\n[%d/%d] %s  (%.2f GB)" % (i, len(files), f, os.path.getsize(f) / 1024 ** 3))
            try:
                import_file(conn, f, archive_name=args.archiwum, force=args.od_nowa, log=log)
            except KeyboardInterrupt:
                rc = 2
                break
            except Exception as exc:
                rc = 1
                print("\n  BŁĄD: nie udało się zaimportować pliku: %s" % exc)
                log.write("%s\t%s\tPLIK\t%s\n" % (_now(), f, traceback.format_exc()))
    if rc == 0:
        print("\nGotowe. Uruchom przeglądarkę (start.bat).")
    print("Indeks: %s" % db.DB_PATH)
    return rc


if __name__ == "__main__":
    sys.exit(main())
