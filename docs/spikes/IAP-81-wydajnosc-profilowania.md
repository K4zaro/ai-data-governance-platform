# IAP-81: czas i pamięć profilowania pliku 50 MB (spike)

Cel: sprawdzić, czy worker poradzi sobie z plikiem o maksymalnym dozwolonym rozmiarze
(`DATASET_MAX_UPLOAD_MB=50`) i czy spełniamy NFR-3 (ocena zbioru do 100 000 wierszy w < 15 s).

## Jak powtórzyć pomiar

W kontenerze `worker` (ten sam obraz i te same biblioteki co produkcyjny worker):

```bash
docker compose exec worker python manage.py generate_synthetic_csv /tmp/iap81_50mb.csv --size-mb 50
docker compose exec worker python manage.py generate_synthetic_csv /tmp/iap81_100k.csv --rows 100000
docker compose exec worker python manage.py benchmark_profiling /tmp/iap81_100k.csv
docker compose exec worker python manage.py benchmark_profiling /tmp/iap81_50mb.csv
```

- `generate_synthetic_csv` zapisuje syntetyczny zbiór (16 kolumn: dane osobowe, liczby, daty,
  flagi, tekst; ok. 3% braków w części kolumn). Dane nie mogą należeć do prawdziwych osób
  ani firm (PESEL z datą z XXIII w., NIP z prefiksem `000`, konto z bankiem `00000000`,
  telefon `+48 0..`, domeny `example.*`), a mimo to przechodzą detektory klasyfikacji.
  Ten sam `--seed` daje ten sam plik. Może posłużyć jako seeder danych demo (Sprint 5).
- `benchmark_profiling` mierzy `profile_csv` (odczyt pandas + typy + klasyfikacja) w procesie,
  tak jak robi to proces potomny Celery. Podaje czas (min/mediana z `--repeat` przebiegów)
  i szczytowy RSS procesu (`getrusage`), z progami NFR-3 i 1 GiB. Raport nie zawiera wartości z pliku.
- Pamięć całego kontenera można dodatkowo podglądać przez `docker stats` w trakcie pomiaru.

## Wyniki (8.12.2026)

Środowisko: Linux, Python 3.12, pandas 2.3.3, numpy 2.5.5, Intel Xeon 2.1 GHz (maszyna w chmurze,
**nie** kontener `worker` na laptopie zespołu ani serwer uczelni). Profilowanie jest jednowątkowe.

| Plik | Rozmiar | Wiersze | Kolumny | Czas (mediana z 3) | Szczytowy RSS (przyrost) | NFR-3 |
| --- | --- | --- | --- | --- | --- | --- |
| `--rows 100000` | 24,3 MiB | 100 000 | 16 | 11,4 s | 462 MiB (+357) | OK, zapas ok. 3,5 s |
| `--size-mb 50` | 50,0 MiB | 204 838 | 16 | 23,8 s | 782 MiB (+678) | nie dotyczy (> 100 tys. wierszy) |
| 100 000 wierszy, kolumny ×2 | 48,6 MiB | 100 000 | 32 | 21,2 s (1 przebieg) | 480 MiB (+374) | **przekroczony** |

RSS przed profilowaniem (sam Django w procesie) to ok. 105 MiB.

Gdzie idzie czas (cProfile, 100 000 wierszy × 16 kolumn): ok. 75% to detektory klasyfikacji
(`_detector_ratios`), które uruchamiamy dla każdej kolumny na wszystkich wartościach: telefon
ok. 25%, NIP ok. 23%, konto ok. 17% (suma kontrolna liczona w Pythonie wiersz po wierszu).
Sam odczyt `read_csv` to ok. 3%, typy kolumn ok. 13%.

## Wnioski

1. **Pamięć jest w normie.** Plik 50 MB to szczyt ok. 0,8 GiB procesu, poniżej proponowanego
   progu 1 GiB. Pamięć rośnie z liczbą wierszy (pandas trzyma tekst jako obiekty Pythona).
   Czytanie kawałkami (`chunksize`) nie jest dziś potrzebne ze względu na pamięć.
2. **Czas jest wąskim gardłem.** 100 tys. wierszy × 16 kolumn mieści się w NFR-3 z małym
   zapasem, ale czas rośnie liniowo z liczbą kolumn: 100 tys. wierszy × 32 kolumny (plik nadal
   poniżej 50 MB) przekracza 15 s. Na wolniejszej maszynie (Docker Desktop, serwer uczelni)
   zapas będzie mniejszy.
3. **`chunksize` nie rozwiąże problemu czasu**, bo odczyt to kilka procent. Proponowany ticket
   zamiast tego: przyspieszenie detektorów klasyfikacji, np. tani filtr przed drogimi wyrażeniami
   regularnymi (detektor uruchamiany tylko, gdy np. ≥ 80% wartości z próbki ma właściwą długość
   i znaki), wektorowe sumy kontrolne NIP/IBAN w numpy (jak już jest dla PESEL), ewentualnie
   klasyfikacja na próbce wierszy. Pomiar po zmianie: te same komendy.
4. Pomiar trzeba powtórzyć w kontenerze `worker` na docelowym sprzęcie (serwer uczelni, NFR-4),
   bo liczby z tej tabeli pochodzą z innej maszyny.
