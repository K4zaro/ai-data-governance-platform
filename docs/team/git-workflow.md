# Git workflow

- Gałęzie: `main` (stabilna), `develop` (integracja), `feature/<KLUCZ>-<nr>-krotki-opis`, np. `feature/<KLUCZ>-12-upload-csv`.
- Zmiany tylko przez pull request do `develop`; minimum jedno review innej osoby; CI musi przejść. Autor PR nie zatwierdza własnego PR.
- Commity: krótkie, w trybie rozkazującym (np. „Dodaj endpoint rejestracji zbioru”), klucz sub-taska (lub ticketu, jeśli nie ma sub-tasków) na początku tytułu, np. `IAP-42: Dodaj...`.
- Sposób merge'a: zwykły merge. Po merge usuwamy gałąź.
- `main` aktualizujemy z `develop` na koniec sprintu.
- Nie używamy `git push --force` na wspólnych gałęziach (historia jest potrzebna do importu).
- Dokumentacja projektowa jest w Confluence (przestrzeń IAP). W `docs/` zostają pliki ADR i zasady pracy z kodem.
- Sekretów nie commitujemy; `.env` jest poza repo, wzór w `.env.example`.
- Prowadzący jest dodany do repozytorium. Na koniec semestru repo jest importowane lub archiwizowane z pełną historią.

## Cykl pracy
```bash
git checkout develop && git pull
git checkout -b feature/<KLUCZ>-12-opis
# praca, potem:
git add <pliki> && git commit -m "<KLUCZ>-12: Dodaj ..."
git push -u origin feature/<KLUCZ>-12-opis
# pull request do develop, review, merge, usunięcie gałęzi
```

## Statusy w Jirze
| Element | Kiedy | Status |
|---|---|---|
| Sub-task | rozpoczęcie pracy | In Progress |
| Sub-task | część wypchnięta na gałąź feature, testy przechodzą | Done |
| Story/Task | rozpoczęcie pracy, także w trakcie review PR | In Progress |
| Story/Task | merge do `develop` | Done |

- W commitach podajemy klucz sub-taska, np. `IAP-42: Dodaj migrację grup ról`. Jira linkuje commit do sub-taska.
- Story zamykamy dopiero po merge'u i gdy wszystkie sub-taski są Done.
- Sub-task, który okazał się niepotrzebny, usuwamy (z krótkim komentarzem w story, dlaczego).
- Po poprawkach z review, które dotyczą zamkniętego sub-taska, przenosimy go z powrotem do In Progress.
