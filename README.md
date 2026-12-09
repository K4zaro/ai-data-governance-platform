# Platforma Data Governance & AI Act Compliance

Platforma webowa do oceny jakości i zarządzania zgodnością zbiorów danych używanych w systemach AI.

## Zespół

| Osoba            | Rola / obszar |
| ---------------- | ------------- |
| Kamil Osakowicz  |               |
| Radek Kulesza    |               |
| Michał Spaliński |               |
| Filip Kamiński   |               |
| Konrad Zajczyk   |               |

## Linki

- Jira: [tablica IAP](https://devtools.wi.pb.edu.pl/jira/secure/RapidBoard.jspa?rapidView=505)
- Confluence: [przestrzeń IAP](https://devtools.wi.pb.edu.pl/confluence/display/IAP)

## Stos technologiczny

Python 3.12, Django 5.2 LTS, szablony + HTMX, Bootstrap 5, Chart.js, Celery + Redis, pandas, PostgreSQL 16, Docker Compose.

## Architektura

Aplikacja oparta jest na Django i podzielona na sześć modułów:

- `accounts` – użytkownicy i uprawnienia
- `catalog` – katalog zbiorów danych
- `quality` – ocena jakości danych
- `compliance` – zgodność z AI Act i RODO
- `workflow` – wnioski i proces zatwierdzania
- `audit` – rejestrowanie operacji

Środowisko Docker Compose obejmuje pięć usług:

- `web` – aplikacja Django
- `worker` – zadania asynchroniczne Celery
- `migrate` – migracje i konfiguracja konta aplikacji w PostgreSQL
- `postgres` – baza danych PostgreSQL
- `redis` – broker wiadomości Celery

## Dokumentacja

Źródłem prawdy dla dokumentacji projektowej jest **Confluence** ([decyzja](https://devtools.wi.pb.edu.pl/confluence/pages/viewpage.action?pageId=69700510)). Zmiany wprowadzamy najpierw w Confluence, potem w Jirze, potem w kodzie.

- Wymagania funkcjonalne: [Confluence](https://devtools.wi.pb.edu.pl/confluence/pages/viewpage.action?pageId=69698244)
- Wymagania niefunkcjonalne: [Confluence](https://devtools.wi.pb.edu.pl/confluence/pages/viewpage.action?pageId=69698246)
- Reguły wyliczania jakości: [Confluence](https://devtools.wi.pb.edu.pl/confluence/pages/viewpage.action?pageId=69698248)
- Architektura i stos: [Confluence](https://devtools.wi.pb.edu.pl/confluence/pages/viewpage.action?pageId=69698250)
- Model danych: [Confluence](https://devtools.wi.pb.edu.pl/confluence/pages/viewpage.action?pageId=69698574)
- Decyzje architektoniczne (ADR): [Confluence](https://devtools.wi.pb.edu.pl/confluence/pages/viewpage.action?pageId=69698262), pliki źródłowe w [docs/adr/](docs/adr/)
- Plan sprintów: [Confluence](https://devtools.wi.pb.edu.pl/confluence/pages/viewpage.action?pageId=69698568)
- Working Agreement i Definition of Done: [Confluence](https://devtools.wi.pb.edu.pl/confluence/pages/viewpage.action?pageId=69701191)
- Role i odpowiedzialności: [Confluence](https://devtools.wi.pb.edu.pl/confluence/pages/viewpage.action?pageId=69701192)
- Wizja i zakres produktu: [Confluence](https://devtools.wi.pb.edu.pl/confluence/pages/viewpage.action?pageId=69701193)
- DPIA: [Confluence](https://devtools.wi.pb.edu.pl/confluence/pages/viewpage.action?pageId=69701194)
- Zadania: [Jira](https://devtools.wi.pb.edu.pl/jira/secure/RapidBoard.jspa?rapidView=505)

W repozytorium zostają dokumenty potrzebne do pracy z kodem:

- Zasady pracy z gitem: [docs/team/git-workflow.md](docs/team/git-workflow.md)
- Szablon pull requesta: [.github/pull_request_template.md](.github/pull_request_template.md)

Dawne pliki `docs/spec.md`, `docs/plan.md`, `docs/tasks.md`, `docs/requirements/`, `docs/sprints/` oraz Working Agreement, role, wizja i DPIA zostały usunięte z repozytorium, bo zastąpiły je Confluence i Jira (historia zostaje w gicie).

## Jak uruchomić

### Wymagania

- Git
- Docker Desktop z WSL 2 (Windows) lub Docker Engine z Docker Compose (Linux)

### Konfiguracja

1. Sklonuj repozytorium.
2. Skopiuj `.env.example` do `.env`.
3. W pliku `.env` uzupełnij `POSTGRES_PASSWORD`, `POSTGRES_APP_USER`, `POSTGRES_APP_PASSWORD` oraz `DJANGO_SECRET_KEY`. Oba hasła i klucz Django powinny być osobnymi, losowo wygenerowanymi wartościami. Przykładowa nazwa konta aplikacji: `app_runtime`.

Przykładowe generowanie wartości w PowerShell:

```powershell
$bytes = New-Object byte[] 48
$rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
$rng.GetBytes($bytes)
$rng.Dispose()

[BitConverter]::ToString($bytes).Replace("-", "")
```

Uruchom polecenie trzykrotnie, aby wygenerować osobne wartości dla obu haseł PostgreSQL i klucza Django.

Plik `.env` jest wykluczony z repozytorium przez `.gitignore` i nie powinien być commitowany.

### Uruchomienie

```bash
docker compose up --build -d
```

Usługa `migrate` wykonuje migracje kontem właściciela, tworzy konto aplikacji i nadaje mu uprawnienia. `web` i `worker` startują po jej zakończeniu i używają tylko konta aplikacji. Konto aplikacji może odczytywać i dopisywać wpisy do `audit_log`, ale PostgreSQL odrzuca jego `UPDATE` i `DELETE`. Skrypt w `db/init/` tworzy konto przy pierwszym uruchomieniu PostgreSQL; usługa `migrate` konfiguruje je także na istniejącym wolumenie.

Aplikacja dostępna jest pod adresem:

http://localhost:8000

### Zatrzymanie

```bash
docker compose down
```

Dane PostgreSQL przechowywane są w woluminie Dockera i pozostają zachowane po zatrzymaniu kontenerów.

## Praca z repozytorium

Zasady: [docs/team/git-workflow.md](docs/team/git-workflow.md).

Zmiany wprowadzane są na osobnych gałęziach i łączone z `develop` wyłącznie przez Pull Request.
