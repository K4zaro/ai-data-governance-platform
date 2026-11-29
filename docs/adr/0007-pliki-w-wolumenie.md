# ADR-0007: Pliki zbiorów w wolumenie Dockera (MinIO opcjonalnie w S6)
- **Status:** Zaakceptowana
- **Kontekst:** Surowe pliki nie mogą trafiać do bazy ani być dostępne publicznie (NFR-01); w MVP chcemy mało usług, a usługi `web` i `worker` muszą mieć dostęp do tych samych plików.
- **Decyzja:** Pliki zbiorów przechowywane są w nazwanym wolumenie Dockera (`datasets_data` podpiętym pod `/var/lib/governance/datasets` w `web` i `worker`, poza `MEDIA_ROOT` i `STATIC_ROOT`) za interfejsem `apps.catalog.storage` (`STORAGES["datasets"]`), z kluczami generowanymi z `UUID4` i bez bezpośredniego dostępu przez URL.
- **Rozważane alternatywy:** MinIO od pierwszego sprintu: dodatkowa usługa bez wartości w MVP (przejście na MinIO przez `django-storages` w S6 sprowadza się do zmiany `STORAGES["datasets"]` bez modyfikacji modułów biznesowych).
- **Konsekwencje:** + prostota wdrożenia i spójny dostęp w `web` oraz `worker`; − szyfrowanie w spoczynku przechodzi na S6 (NFR-1b).
- **Autor i data:** Radosław Kulesza, 2026-11-29
