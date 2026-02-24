# Python screen bot (search -> engage -> attack)

Szkielet pod testy automatyzacji:
- szybkie screenshoty (`mss`)
- rozpoznawanie obiektow po template (`opencv`)
- akcje mysz/klawiatura (`pydirectinput` + fallback `pyautogui`)
- prosta maszyna stanow: `SEARCH` / `ENGAGE`

## 1. Instalacja

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## 2. Dodaj obrazy targetow

Umiesc template obiektow w `templates/targets/`, np.:
- `templates/targets/metin_blue.png`
- `templates/targets/mob_wolf.png`

Wszystkie targety definiujesz w `bot_config.json`:

```json
{
  "targets": [
    {
      "name": "metin_blue",
      "files": [
        "templates/targets/metin_blue.png",
        "templates/targets/metin_blue_alt.png"
      ],
      "threshold": 0.88
    }
  ]
}
```

- Każdy wpis może zawierać `"file"` (jedno zdjęcie) lub `"files"` (lista zdjęć). Jeśli masz np. jednego potwora i nagrałeś 5 screenshotów, podaj `files: ["templates/targets/dzik1.png", "templates/targets/dzik2.png", ...]` – bot sprawdzi każdy plik podczas wykrywania tego samego `name`.
- Jeśli chcesz, żeby bot sprawdzał tylko konkretne `name`, ustaw w sekcji `detection` listę `active_targets`, np. `"active_targets": ["dzik", "głodny_smolok"]`. Launcher ma nową sekcję `Target filter`, która zapisuje wybrane nazwy do configu; pusta lista oznacza „wszystkie”.

## 3. Konfiguracja zachowania

Plik `bot_config.json` steruje:
- `region` - obszar analizy obrazu
- `combat` - klawisz ataku, interwaly, skille
- `navigation` - punkty patrolu i klawisze szukania
- `detection` - timeout po zgubieniu celu i FPS log

## 4. Uruchomienie CLI

```powershell
py bot.py --config bot_config.json
```

Opcjonalne override regionu:

```powershell
py bot.py --config bot_config.json --left 200 --top 150 --width 1000 --height 700
```

## 5. UI launcher

```powershell
py launcher_ui.py
```

Launcher zawsze ładuje `bot_config.json` z katalogu projektu, więc nie musisz podawać ścieżki ręcznie.

W UI ustawiasz:
- `Capture Region` – zamiast czterech pól zostaje tylko przycisk „Zaznacz region na ekranie”, który rysuje prostokąt i zapisuje współrzędne; pod przyciskiem zawsze widać aktualny region.
- `Target filter` – lista wszystkich targetów z configu w formie checkboxów. Zaznacz tylko te nazwy, które chcesz rozpoznawać w danej sesji i kliknij „Zapisz wybór”. Brak zaznaczenia oznacza „wszystkie”.
- `Show only best match` – jeśli zaznaczysz, w podglądzie i logach pojawi się tylko najlepszy wynik (największy score); to przydaje się, gdy chcesz analizować tylko tą jedną detekcję, a resztę ignorować.
- `Targets` – nowa karta pokazująca aktualne wpisy z `bot_config.json`. Możesz importować obraz (kopiowany do `templates/targets/`), nadać mu nazwę, ustawić `threshold` i dodać/edytować/usunąć wpisy w configu bez ręcznej edycji JSON-a.
- `Preview window`
- `Start bot` / `Stop bot`

## 6. Diagnoza dopasowań

- Uruchom `py inspect_target.py --target dzik --screenshot dzik.png`, żeby zobaczyć heatmapę dopasowania, score oraz lokalizację najlepszego wyniku w zadanym screenshotie. Okno pokazuje overlay z `COLORMAP_JET`, a log wypisuje `score` (możesz tak dobrać `threshold` i wywalić słabe template’y).
- Zamiast `--screenshot` możesz zostawić `--left/--top/--width/--height` (z `bot_config.json` lub ręcznie) i narzędzie zrobi zrzut ekranu z tego regionu. Jeśli używasz kilku wariantów `files`, testuj je wszystkie, żeby zobaczyć, które najlepiej wychodzą na danych ujęciach.
- Argument `--threshold` pozwala wyświetlić tylko dopasowania powyżej progu oraz szybko sprawdzić, czy drugi w kolejności `score` plasuje się blisko pierwszego.

## Ważne

- Dla gier uruchamiaj launcher i klient gry na tym samym poziomie uprawnien (najczesciej oba jako Administrator).
- Bot loguje wybrany backend input (`pydirectinput` lub `pyautogui`) po starcie.
- Opcjonalnie mozesz ustawic w `bot_config.json`:
  - `"prefer_autoit_click": true` (wymaga `pyautoit`) albo
  - `"prefer_pywinauto_click": true` (wymaga `pywinauto`).
  W obu przypadkach klik myszy idzie przez wybrany backend, a klawiatura dalej przez backend input.
- Dla twardego wymuszenia backendu kliku ustaw `"click_backend"` na jedna z wartosci:
  - `"winapi_mouse_event"`
  - `"winapi_sendinput"`
  - `"autoit"`
  - `"pywinauto"`
  - `"vmulti"` (wymaga zainstalowanego sterownika `VMulti HID` i dzialajacego `mice.dll`)
- Dla `vmulti` mozesz ustawic tez `"vmulti_dll_path"`, domyslnie:
  `.temp\\vmulti-mice\\DLL\\mice.dll`
- `pyautogui.FAILSAFE=True`: przesuniecie kursora do lewego gornego rogu zatrzyma skrypt.
- Dla większej szybkości zmniejsz `region`.
- Sam template matching jest wrazliwy na skale/efekty oswietlenia. Przy slabej skutecznosci nagrywaj kilka templatek na ten sam cel z roznych odleglosci.
