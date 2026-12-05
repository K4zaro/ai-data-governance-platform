# ADR-0009: CI na GitHub Actions
- **Status:** Zaakceptowana
- **Kontekst:** Kod jest na GitHubie; import do Bitbucketa jest wymagany dopiero na koniec semestru.
- **Decyzja:** Testy na każdym PR w GitHub Actions; wynik jest warunkiem merge'a. Lint (ruff) usunięty z CI 18.11.2026.
- **Rozważane alternatywy:** Bitbucket Pipelines: wymagałoby wcześniejszego importu repozytorium.
- **Konsekwencje:** + CI działa od razu; − po imporcie trzeba przenieść lub wyłączyć konfigurację.
- **Autor i data:** Konrad Zajczyk, 05.11.2026