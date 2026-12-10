# Przeglądarka archiwów PST

Lokalny program do przeglądania i przeszukiwania plików PST, np. eksportów skrzynek z Microsoft Purview (eDiscovery).
Nie wymaga Outlooka. Działa w przeglądarce internetowej, ale wyłącznie na tym komputerze (adres `127.0.0.1`).

## Co potrafi

- Drzewo folderów, lista wiadomości i podgląd w jednym oknie (jak w Outlooku). Strzałki ↑ ↓ przechodzą między wiadomościami.
- Wyszukiwanie pełnotekstowe we wszystkich zaimportowanych archiwach naraz: temat, treść, nadawca, adresaci, nazwy załączników.
- Filtry: od, do/DW, zakres dat, tylko z załącznikami, zakres (folder / archiwum / wszystkie archiwa).
- Pobieranie załączników, podgląd obrazów i PDF-ów.
- Eksport wiadomości do pliku **.eml** (otworzy się w Outlooku/Thunderbirdzie, można go przekazać dalej).
- Widok do druku / zapisu jako PDF z nagłówkiem (od, do, data, lista załączników).
- Nagłówki internetowe wiadomości (np. do ustalenia trasy wiadomości).
- **Dziennik dostępu**: kto i kiedy otworzył wiadomość, pobrał załącznik albo wyeksportował dane.

## Pierwsze uruchomienie

1. Potrzebny jest Python 3.9 lub nowszy. Jeśli go nie ma: `winget install Python.Python.3.13`
   (albo instalator z python.org, z zaznaczonym „Add python.exe to PATH”).
2. Przy pierwszym uruchomieniu `start.bat` lub `importuj.bat` program sam przygotuje środowisko w folderze `.venv`
   (pobiera z internetu biblioteki libpff-python, Flask i Waitress, ok. 1 minuty).

## Import pliku PST

Przeciągnij plik `.pst` (albo cały folder z eksportem) na **`importuj.bat`**.

- Plik PST jest otwierany **tylko do odczytu**. Program nigdy go nie zmienia.
- Części jednego eksportu Purview (`nazwa.001.pst`, `nazwa.002.pst`…) trafiają do jednego archiwum.
- Import dużego pliku (10 GB) może potrwać od kilkunastu minut do ponad godziny, zależnie od liczby wiadomości i szybkości dysku.
  Postęp i szacowany czas widać w oknie.
- Przerwany import wystarczy uruchomić ponownie, a zostanie wznowiony od miejsca przerwania.
- Indeks zajmuje zwykle kilka–kilkanaście procent rozmiaru PST i leży w folderze `dane\`.
- Nie przenoś pliku PST po imporcie, bo podgląd treści i załączników czyta go na bieżąco.
  Jeśli już go przeniesiesz, zaimportuj go z nowego miejsca. Program rozpozna plik i tylko zaktualizuje ścieżkę.

Z wiersza poleceń:

```
importuj.bat "D:\Eksporty\jan.kowalski.001.pst" "D:\Eksporty\jan.kowalski.002.pst"
importuj.bat "D:\Eksporty"                         (wszystkie *.pst z folderu)
importuj.bat plik.pst --archiwum "Jan Kowalski"    (własna nazwa archiwum)
importuj.bat plik.pst --od-nowa                    (zbuduj indeks pliku od nowa)
```

## Przeglądanie

Uruchom **`start.bat`**. Przeglądarka otworzy się sama pod adresem http://127.0.0.1:8765/.
Okno konsoli musi pozostać otwarte. Zamknięcie go kończy pracę programu.

### Wyszukiwanie

| Wpisujesz | Znajdzie |
|---|---|
| `faktur` | faktura, faktury, fakturze… (początki słów) |
| `zaswiadczenie` | również „zaświadczenie”, bo polskie znaki są opcjonalne |
| `umowa kowalski` | elementy zawierające oba słowa |
| `"umowa zlecenie"` | dokładną frazę |
| `wypowiedzenie -aneks` | „wypowiedzenie”, ale bez „aneks” |

Pola **Od** i **Do/DW** w filtrach szukają tylko w nadawcy lub tylko w adresatach (nazwiska i adresy e-mail).

## Bezpieczeństwo

- Serwer nasłuchuje tylko na `127.0.0.1`, więc inne komputery w sieci go nie widzą.
- Treść wiadomości jest wyświetlana w odizolowanej ramce: skrypty są blokowane, a obrazy z internetu
  (często piksele śledzące) ładują się dopiero po kliknięciu „Pokaż obrazy z internetu”.
- Indeks (`dane\indeks.db`) zawiera tekst wiadomości, więc należy go chronić tak samo jak sam plik PST.
  Usunięcie folderu `dane` kasuje indeks i dziennik, a pliki PST pozostają nietknięte.

## Ograniczenia tej wersji

- **Wiadomości osadzone** (załączone jako element Outlooka, np. „Przekaż dalej jako załącznik”) są widoczne
  na liście załączników, ale nie da się ich otworzyć. Używana biblioteka libpff nie udostępnia ich w Pythonie.
  Obejście: otwórz plik PST w Outlooku i znajdź tę wiadomość.
- Wiadomości **zaszyfrowane** S/MIME nie są czytelne bez klucza odbiorcy. Podpisane S/MIME są wyświetlane.
- Spotkania i kontakty są pokazywane w uproszczeniu (temat, treść, podstawowe pola).

## Pliki

```
start.bat           uruchamia przeglądarkę
importuj.bat        import PST (przeciągnij plik na ikonę)
_srodowisko.bat     pomocniczy: tworzy .venv przy pierwszym uruchomieniu
uruchom.py          start serwera (opcje: --port 8765, --bez-przegladarki)
importuj.py         import z wiersza poleceń
przegladarka\       kod programu (Python/Flask)
dane\               indeks, dziennik i log błędów importu (tworzone automatycznie)
```
