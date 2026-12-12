# SID2XEX

Converts music from PSID files for PAL Atari XL/XE. It creates an XEX program to run from DOS, a player library for MADS, and optionally a playable SAP Type B file.

The XEX displays the title, author, release, subsong number, and playback time. The converter matches the Atari PAL clock and detects the intro and loop automatically. Any key stops playback and restores the DOS screen. [Conversion notes and measurements](docs/sid2xex-konwersja.html)

Supported input is PSID for one SID chip, with an explicit `play` routine address and VBI timing. The SID filter, synchronization, and ring modulation have limited POKEY equivalents. The report indicates where they occur in the tune.

## Requirements

You need Python 3.10 or later and three programs. Put them on `PATH` or set their paths in environment variables.

| Program | Variable | Purpose |
|---|---|---|
| `siddump` version LTVA1 with the `-x` option | `SIDDUMP` | Writes binary snapshots of SID registers. [Source code](https://github.com/LTVA1/siddump) |
| `lzss` from the `lzss-sap` project | `LZSS` | Compresses POKEY states separately for the intro and loop. [Source code](https://github.com/dmsc/lzss-sap) |
| `mads` | `MADS` | Assembles the XEX and optional SAP. [Code and binaries](https://github.com/tebe6502/Mad-Assembler) |

On Linux, build `siddump` with `gcc -O2 -o siddump siddump.c cpu.c -lm`, and build `lzss` by running `make` in the `lzss-sap` repository. MADS binaries are in the `bin/` directory of its repository.

## First conversion

Run these commands from the repository directory and replace `song.sid` with the path to your PSID file.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python sid2xex.py "song.sid" --sap -o build/song
```

On Windows, you can use the interpreter in the virtual environment without activating it.

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe sid2xex.py "song.sid" --sap -o build/song
```

### Output files

- `song.xex` runs under DOS on an Atari.
- `song.sap` can be played in a player that supports SAP Type B. It contains SID metadata, the length of the material, and loop information. [SAP specification](https://asap.sourceforge.net/sap-format.html)
- The `*_player.asm`, `*_data.asm`, `*_xex.asm` files and the `*_intro.lzss` and `*_loop.lzss` segments are for MADS integration.
- `*_ref.sapr` contains nine bytes of POKEY registers per Atari frame. The `*_report.md` report gives the channel layout, export length, and detected loop point.

## `sid2xex` options

Run `python sid2xex.py --help` to display the full syntax.

| Option | Effect |
|---|---|
| `-o DIRECTORY` | Sets the output directory. Default: `build`. |
| `--subsong N` | Selects a subsong. The first subsong is numbered `0`. |
| `--seconds N` | Sets the length of the material when the automatic detector cannot find a loop. Default: 200 seconds. |
| `--no-loop` | Plays the recorded material once. If a loop was detected, this includes the intro and one full loop. |
| `--sap` | Also writes a SAP Type B file. |
| `--stereo`, `--no-stereo` | Enables or disables duplicating writes on a second POKEY. Default: `--stereo`. |
| `--pokey-layout LAYOUT` | Sets channel allocation. Default: `auto`. |
| `--lead-voice N` | Assigns this SID voice to a 16-bit pair. Voice numbers range from 1 to 3. |
| `--drop-voice N` | Drops the specified voice and assigns the other two to 16-bit pairs. Works with the `auto` or `2x16` layout. |
| `--noise-map table\|heuristic` | Selects the [short-noise mapping](#short-noise-mapping) method. Default: `table`. |
| `--loudness N` | Sets the loudness scaling percentile, from 0 to 100. Default: 98. |
| `--cache-dir DIRECTORY` | Sets the reSIDfp cache directory. Default: `$XDG_CACHE_HOME/sid2xex` or `~/.cache/sid2xex`. |

### POKEY layouts

| Layout | Channel allocation |
|---|---|
| `auto` | Chooses `4x8` or `16+2` based on the pitch range. If more than one voice needs a pair, it asks you to choose a layout explicitly. |
| `4x8` | Assigns the three voices to separate 8-bit channels. Raises notes that are too low by the required number of octaves. |
| `16+2` | Plays one voice on a 16-bit pair and the others on two 8-bit channels. |
| `adaptive` | Changes pair allocation and selects a 64 or 15 kHz clock for the other channels based on the material. |
| `2x16` | Plays two voices on separate 16-bit pairs. Requires specifying the dropped voice with `--drop-voice`. |

With `16+2`, you can force pair allocation, for example `--pokey-layout 16+2 --lead-voice 3`. In `adaptive` mode, `--lead-voice` pins the pair to a voice and leaves clock selection automatic.

### Short-noise mapping

The `--noise-map` option affects the tone of short noise bursts, such as percussion. Both modes preserve the timing and duration of bursts and the `AUDC` volume register values.

- **`table` (default)** measures the SID voice spectrum and selects a POKEY divisor from the table for the active clock. It applies to audible noise lasting one or two frames on channels 3 and 4 at 64 or 15 kHz (`AUDCTL=$50` or `$51`) while the clock and channel assignment stay constant during the burst. In listening tests of Commando and Cybernoid II, this made percussion accents easier to hear. [64 kHz results](docs/sid2xex-konwersja.html#krotki-szum) · [15 kHz results](docs/sid2xex-konwersja.html#szum-15-khz)
- **`heuristic`** calculates the 8-bit noise divisor from the SID oscillator frequency. It starts with the frequency divided by eight, with a lower limit of 60 Hz. Choose this mode if you prefer its tone for a particular tune or want to compare both methods on the same PSID.

For other events, both modes use the same method to select the divisor.

### Paired-noise level

The converter uses the measured RMS response to set the volume of noise on pair 1+2 at `AUDCTL=$50` for divisors 120–21,000. It keeps the divisor, distortion and event timing. [Paired-noise measurements](docs/sid2xex-konwersja.html#poziom-szumu-pary)

## MADS library

Reserve 24 bytes of zero-page memory and nine page-aligned buffer pages. Place the library in writable memory and call `music_play` once per frame. `music_init` selects the intro (`A=0`) or loop (`A=1`). Both routines modify `A/X/Y`. `music_ended` is nonzero after the last frame of a segment. `START_SEGMENT` points to the first available segment.

```asm
ZP_BASE = $a0
BUF     = $3400
    org $4000
start
    lda #START_SEGMENT
    jsr music_init
    ; Call repeatedly from your frame-synchronized code.
    jsr music_play
    rts
    icl 'song_player.asm'
```

A full synchronization and looping example is in the generated `*_xex.asm` file. If a segment is missing, its `.lzss` file is empty. [LZSS decoder license](src/LZSS_LICENSE.txt)

## For developers

The converter code and POKEY calibration are in `src/`. Run the tests with `python -m unittest discover -s tests`. A regular conversion creates a SID reference using reSIDfp and checks POKEY writes in py65.

### Audio measurement and calibration

The `--measure-audio` option uses `asapconv` from `PATH` or the path set in `ASAPCONV`. It renders a temporary WAV from the POKEY output and writes its envelope correlation with the SID mix to the report. Reproduce POKEY calibration with `python -m tools.measure_pokey --asapconv /path/to/asapconv -o pokey.npz`. [ASAP](https://asap.sourceforge.net/convert.html)

### AltirraBridge test

The script loads the generated XEX in DOS 2.0S and compares `POKEY_TRACE` with SAP-R for one and two POKEYs. It requires an unpacked AltirraBridge and a DOS 2.0S disk image in ATR format. [AltirraBridge](https://github.com/ilmenit/AltirraSDL/releases/tag/nightly-bridge) · [810 Master Disk DOS 2.0S image](https://ftp.pigwa.net/stuff/collections/holmes%20cd/Holmes%201/ATR%20Programs/Disk%20Operating%20Systems/index.html)

```bash
altirra=/path/to/AltirraBridge
PYTHONPATH="$altirra/sdk/python" python tools/verify_altirra.py \
  --server "$altirra/AltirraBridgeServer" \
  --dos "/path/to/dos20s.atr" build/song/song.xex
```

### C64 timing measurement

The `--trace trace.txt` option analyzes cycle markers for the same PSID and subsong. If the trace confirms a stable update frequency above the video refresh rate, the converter reports missed updates and exits. Run the measurement alone with `python -m src.sidtrace trace.txt`.

To record a trace, apply `tools/libsidplayfp-trace.patch` to a separate copy of libsidplayfp at revision `0ec6e4a4bc66dde05fb79e3d47cae988cb7d7030`. Run `autoreconf -fi`, `./configure --disable-shared --enable-static --without-usbsid --without-exsid`, and `make`. The build requires `xa` and `libresidfp`. [libsidplayfp](https://github.com/libsidplayfp/libsidplayfp) · [xa](https://github.com/fachat/xa65)

```bash
mkdir -p build
g++ -std=c++23 -O2 -I "$libsidplayfp/src" tools/sidtrace_capture.cpp \
  "$libsidplayfp/src/.libs/libsidplayfp.a" -lresidfp -o build/sidtrace_capture
build/sidtrace_capture "song.sid" 0 1000 "$kernal" "$basic" "$chargen" > build/trace.txt
python -m src.sidtrace build/trace.txt
```

`$libsidplayfp` points to the built library directory, while `$kernal`, `$basic`, and `$chargen` point to the ROM images used by the C64 emulator.

---

## Wersja polska

Konwertuje muzykę z plików PSID na Atari XL/XE PAL. Tworzy program XEX do uruchomienia z DOS-u, bibliotekę odtwarzacza dla MADS i opcjonalnie odtwarzalny SAP typu B.

XEX pokazuje tytuł, autora, wydanie, numer podutworu i czas odtwarzania. Konwerter dopasowuje tempo do zegara Atari PAL i automatycznie wykrywa intro oraz pętlę. Dowolny klawisz kończy odtwarzanie i przywraca ekran DOS-u. [Opis konwersji i pomiary](docs/sid2xex-konwersja.html)

Obsługiwane wejście to PSID na jeden układ SID, z jawnym adresem procedury `play` i taktowaniem VBI. Filtr SID-a, synchronizacja i modulacja pierścieniowa mają ograniczone odwzorowanie na POKEY-u. Raport pokazuje ich występowanie w utworze.

## Wymagania

Potrzebujesz Pythona 3.10 lub nowszego i trzech programów. Umieść je w `PATH` albo wskaż ich ścieżki w zmiennych środowiskowych.

| Program | Zmienna | Rola |
|---|---|---|
| `siddump` w wersji LTVA1 z opcją `-x` | `SIDDUMP` | Zapisuje binarne migawki rejestrów SID-a. [Kod źródłowy](https://github.com/LTVA1/siddump) |
| `lzss` z projektu `lzss-sap` | `LZSS` | Kompresuje stany POKEY-a oddzielnie dla intra i pętli. [Kod źródłowy](https://github.com/dmsc/lzss-sap) |
| `mads` | `MADS` | Składa XEX i opcjonalny SAP. [Kod i binaria](https://github.com/tebe6502/Mad-Assembler) |

Na Linuksie `siddump` można zbudować przez `gcc -O2 -o siddump siddump.c cpu.c -lm`, a `lzss` przez `make` w repozytorium `lzss-sap`. Binaria MADS są w katalogu `bin/` jego repozytorium.

## Pierwsza konwersja

Uruchom polecenia z katalogu repozytorium i zastąp `utwor.sid` ścieżką do własnego pliku PSID.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python sid2xex.py "utwor.sid" --sap -o build/utwor
```

W Windows możesz użyć interpretera ze środowiska bez jego aktywacji.

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe sid2xex.py "utwor.sid" --sap -o build/utwor
```

### Pliki wyjściowe

- `utwor.xex` uruchomisz pod DOS-em na Atari.
- `utwor.sap` odtworzysz w odtwarzaczu obsługującym SAP typu B. Zawiera metadane SID-a, długość materiału i informację o pętli. [Specyfikacja SAP](https://asap.sourceforge.net/sap-format.html)
- Pliki `*_player.asm`, `*_data.asm`, `*_xex.asm` oraz segmenty `*_intro.lzss` i `*_loop.lzss` służą do integracji z MADS.
- `*_ref.sapr` zawiera dziewięć bajtów rejestrów POKEY-a na klatkę Atari. Raport `*_report.md` podaje układ kanałów, długość eksportu i wykryty punkt pętli.

## Opcje `sid2xex`

Pełną składnię wyświetli `python sid2xex.py --help`.

| Opcja | Działanie |
|---|---|
| `-o KATALOG` | Ustawia katalog wyjściowy. Domyślnie `build`. |
| `--subsong N` | Wybiera podutwór. Pierwszy podutwór ma numer `0`. |
| `--seconds N` | Ustala długość materiału, gdy automat nie znajdzie pętli. Domyślnie 200 sekund. |
| `--no-loop` | Odtwarza zapisany materiał raz. Przy wykrytej pętli obejmuje intro i jeden pełny obieg. |
| `--sap` | Zapisuje dodatkowo SAP typu B. |
| `--stereo`, `--no-stereo` | Włącza albo wyłącza powielanie zapisów na drugim POKEY-u. Domyślnie `--stereo`. |
| `--pokey-layout UKŁAD` | Ustala przydział kanałów. Domyślnie `auto`. |
| `--lead-voice N` | Przydziela temu głosowi SID-a parę 16-bitową. Numeracja głosów od 1 do 3. |
| `--drop-voice N` | Pomija wskazany głos i przydziela dwa pozostałe do par 16-bitowych. Działa z układem `auto` lub `2x16`. |
| `--noise-map table\|heuristic` | Wybiera metodę odwzorowania [krótkiego szumu](#mapowanie-krótkiego-szumu). Domyślnie `table`. |
| `--loudness N` | Ustala percentyl skalowania głośności w zakresie 0–100. Domyślnie 98. |
| `--cache-dir KATALOG` | Ustala katalog cache reSIDfp. Domyślnie `$XDG_CACHE_HOME/sid2xex` albo `~/.cache/sid2xex`. |

### Układy POKEY-a

| Układ | Przydział kanałów |
|---|---|
| `auto` | Wybiera `4x8` lub `16+2` zależnie od zakresu wysokości. Gdy więcej niż jeden głos wymaga pary, poprosi o jawny wybór układu. |
| `4x8` | Przypisuje trzy głosy do osobnych kanałów 8-bitowych. Podnosi zbyt niskie nuty o potrzebną liczbę oktaw. |
| `16+2` | Jeden głos gra na parze 16-bitowej, a pozostałe na dwóch kanałach 8-bitowych. |
| `adaptive` | Zmienia przydział pary i wybiera zegar 64 lub 15 kHz dla pozostałych kanałów zależnie od materiału. |
| `2x16` | Dwa głosy grają na osobnych parach 16-bitowych. Wymaga wskazania pomijanego głosu przez `--drop-voice`. |

W układzie `16+2` można wymusić przydział pary, np. `--pokey-layout 16+2 --lead-voice 3`. W trybie `adaptive` opcja `--lead-voice` przypina parę do głosu i pozostawia automatyczny dobór zegara.

### Mapowanie krótkiego szumu

Opcja `--noise-map` wpływa na barwę krótkich uderzeń szumu, np. perkusji. Oba tryby zachowują czas i długość uderzeń oraz wartości rejestru głośności `AUDC`.

- **`table` (domyślnie)** mierzy widmo głosu SID-a i dobiera dzielnik POKEY-a z tablicy dla aktywnego zegara. Dotyczy słyszalnego szumu trwającego jedną lub dwie klatki na kanałach 3 i 4 przy 64 lub 15 kHz (`AUDCTL=$50` lub `$51`), gdy zegar i kanał są stałe w obrębie uderzenia. W odsłuchu Commando i Cybernoid II akcenty perkusyjne były dzięki temu wyraźniej słyszalne. [Wyniki dla 64 kHz](docs/sid2xex-konwersja.html#krotki-szum) · [Wyniki dla 15 kHz](docs/sid2xex-konwersja.html#szum-15-khz)
- **`heuristic`** wylicza dzielnik szumu 8-bitowego z częstotliwości oscylatora SID-a. Punktem wyjścia jest częstotliwość podzielona przez osiem, z dolnym progiem 60 Hz. Wybierz ten tryb, jeśli wolisz tę barwę w danym utworze lub chcesz porównać obie metody na tym samym PSID-zie.

Dla pozostałych zdarzeń oba tryby stosują ten sam sposób doboru dzielnika.

### Poziom szumu na parze

Konwerter dobiera głośność szumu na parze 1+2 przy `AUDCTL=$50` na podstawie zmierzonej odpowiedzi RMS dla dzielników od 120 do 21 000. Zachowuje dzielnik, dystorsję i czas zdarzenia. [Pomiary szumu na parze](docs/sid2xex-konwersja.html#poziom-szumu-pary)

## Biblioteka MADS

Zarezerwuj 24 bajty strony zerowej i dziewięć wyrównanych stron bufora. Umieść bibliotekę w zapisywalnej pamięci i wywołuj `music_play` raz na klatkę. `music_init` wybiera intro (`A=0`) albo pętlę (`A=1`). Obie procedury zmieniają `A/X/Y`. `music_ended` przyjmuje wartość niezerową po ostatniej klatce segmentu. `START_SEGMENT` wskazuje pierwszy dostępny segment.

```asm
ZP_BASE = $a0
BUF     = $3400
    org $4000
start
    lda #START_SEGMENT
    jsr music_init
    ; Kolejne wywołania wykonuj w kodzie synchronizacji klatki.
    jsr music_play
    rts
    icl 'utwor_player.asm'
```

Pełny przykład synchronizacji i zapętlenia jest w wygenerowanym pliku `*_xex.asm`. Gdy segmentu brak, jego plik `.lzss` jest pusty. [Licencja dekodera LZSS](src/LZSS_LICENSE.txt)

## Dla deweloperów

Kod konwertera i kalibracja POKEY-a są w `src/`. Testy uruchomisz przez `python -m unittest discover -s tests`. Zwykła konwersja tworzy referencję SID-a za pomocą reSIDfp i sprawdza zapisy POKEY-a w py65.

### Pomiary audio i kalibracja

Opcja `--measure-audio` używa `asapconv` z `PATH` albo ścieżki wskazanej w `ASAPCONV`. Renderuje tymczasowy WAV z wyjścia POKEY-a i zapisuje korelację jego obwiedni z miksem SID-a w raporcie. Kalibrację POKEY-a można odtworzyć przez `python -m tools.measure_pokey --asapconv /ścieżka/do/asapconv -o pokey.npz`. [ASAP](https://asap.sourceforge.net/convert.html)

### Test w AltirraBridge

Skrypt ładuje wygenerowany XEX w DOS 2.0S i porównuje `POKEY_TRACE` z SAP-R dla jednego i dwóch POKEY-ów. Potrzebuje rozpakowanego AltirraBridge oraz obrazu dysku DOS 2.0S w formacie ATR. [AltirraBridge](https://github.com/ilmenit/AltirraSDL/releases/tag/nightly-bridge) · [Obraz 810 Master Disk DOS 2.0S](https://ftp.pigwa.net/stuff/collections/holmes%20cd/Holmes%201/ATR%20Programs/Disk%20Operating%20Systems/index.html)

```bash
altirra=/ścieżka/do/AltirraBridge
PYTHONPATH="$altirra/sdk/python" python tools/verify_altirra.py \
  --server "$altirra/AltirraBridgeServer" \
  --dos "/ścieżka/do/dos20s.atr" build/utwor/utwor.xex
```

### Pomiar czasów na C64

Opcja `--trace ślad.txt` analizuje znaczniki cykli dla tego samego PSID-a i podutworu. Gdy ślad potwierdzi stabilną częstotliwość aktualizacji powyżej odświeżania obrazu, konwerter zgłasza utratę aktualizacji i kończy pracę. Sam pomiar można uruchomić przez `python -m src.sidtrace ślad.txt`.

Do nagrania śladu nałóż `tools/libsidplayfp-trace.patch` na osobną kopię libsidplayfp w rewizji `0ec6e4a4bc66dde05fb79e3d47cae988cb7d7030`. Wykonaj `autoreconf -fi`, `./configure --disable-shared --enable-static --without-usbsid --without-exsid` oraz `make`. Budowa wymaga `xa` i `libresidfp`. [libsidplayfp](https://github.com/libsidplayfp/libsidplayfp) · [xa](https://github.com/fachat/xa65)

```bash
mkdir -p build
g++ -std=c++23 -O2 -I "$libsidplayfp/src" tools/sidtrace_capture.cpp \
  "$libsidplayfp/src/.libs/libsidplayfp.a" -lresidfp -o build/sidtrace_capture
build/sidtrace_capture "utwor.sid" 0 1000 "$kernal" "$basic" "$chargen" > build/trace.txt
python -m src.sidtrace build/trace.txt
```

`$libsidplayfp` wskazuje katalog zbudowanej biblioteki, a `$kernal`, `$basic` i `$chargen` wskazują obrazy ROM używane przez emulator C64.
