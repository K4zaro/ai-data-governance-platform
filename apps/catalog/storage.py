from __future__ import annotations

import io
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import IO, Any
from urllib.parse import unquote
from uuid import UUID, uuid4

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, SuspiciousFileOperation
from django.core.files.base import ContentFile, File
from django.core.files.storage import FileSystemStorage, Storage, storages
from django.core.signals import setting_changed
from django.dispatch import receiver
from django.utils.deconstruct import deconstructible
from django.utils.functional import cached_property

DATASET_STORAGE_ALIAS = "datasets"
DEFAULT_ALLOWED_EXTENSIONS: frozenset[str] = frozenset({".csv", ".parquet", ".json"})
ALLOWED_OPEN_MODES: frozenset[str] = frozenset({"r", "rb", "rt"})


def _get_allowed_extensions() -> frozenset[str]:
    configured = getattr(settings, "DATASET_STORAGE_ALLOWED_EXTENSIONS", None)
    if configured is None:
        return DEFAULT_ALLOWED_EXTENSIONS
    return frozenset(
        ext.lower() if ext.startswith(".") else f".{ext.lower()}"
        for ext in configured
        if isinstance(ext, str) and ext.strip()
    )


def extract_safe_extension(filename: str | None) -> str:
    """Extract a whitelisted lowercase extension, discarding all path and stem parts."""
    if not filename or not isinstance(filename, str) or "\x00" in filename:
        return ""

    normalized = filename.replace("\\", "/")
    basename = normalized.rsplit("/", 1)[-1].strip()
    if not basename or basename in {".", ".."}:
        return ""

    suffix = PurePosixPath(basename).suffix.lower()
    if suffix in _get_allowed_extensions():
        return suffix
    return ""


def generate_dataset_storage_name(original_name: str | None = None) -> str:
    """Generate a UUID4-based storage key, never embedding user-supplied filenames."""
    extension = extract_safe_extension(original_name)
    return f"{uuid4()}{extension}"


def dataset_upload_to(instance: Any, filename: str) -> str:
    """Compatible ``upload_to`` callable for Django ``FileField``."""
    return generate_dataset_storage_name(filename)


def _is_canonical_uuid4_key(name: str) -> bool:
    """Return True iff ``name`` is already ``<uuid4>`` plus an optional allowed suffix."""
    if not isinstance(name, str) or not name or "/" in name or "\\" in name or "\x00" in name:
        return False
    if name != name.strip():
        return False

    path_obj = PurePosixPath(name)
    suffix = path_obj.suffix
    if suffix:
        if suffix != suffix.lower() or suffix not in _get_allowed_extensions():
            return False
        stem = name[: -len(suffix)]
    else:
        if "." in name:
            return False
        stem = name

    try:
        parsed = UUID(stem)
    except ValueError:
        return False
    return str(parsed) == stem and parsed.version == 4


def validate_storage_key(name: str) -> str:
    """Validate a storage key against path traversal and malformed inputs."""
    if not isinstance(name, str):
        raise TypeError("Klucz pliku w storage musi być ciągiem znaków (str).")

    if not name or name != name.strip() or "\x00" in name:
        raise SuspiciousFileOperation("Nieprawidłowy lub pusty klucz pliku w storage.")

    for candidate in (name, unquote(name)):
        if "\x00" in candidate or "\\" in candidate or ":" in candidate:
            raise SuspiciousFileOperation(
                f"Wykryto niedozwolone znaki ścieżki w kluczu storage: '{name}'."
            )
        if candidate.startswith("/") or candidate.endswith("/"):
            raise SuspiciousFileOperation(
                f"Klucz storage nie może zaczynać ani kończyć się ukośnikiem: '{name}'."
            )
        if PurePosixPath(candidate).is_absolute() or PureWindowsPath(candidate).is_absolute():
            raise SuspiciousFileOperation(
                f"Ścieżki bezwzględne są zabronione w storage: '{name}'."
            )
        parts = candidate.split("/")
        if any(part in {"", ".", ".."} for part in parts):
            raise SuspiciousFileOperation(
                f"Wykryto próbę wyjścia poza katalog storage (path traversal): '{name}'."
            )

    return name


def _validate_open_mode(mode: str) -> str:
    if not isinstance(mode, str) or mode not in ALLOWED_OPEN_MODES:
        allowed = ", ".join(sorted(ALLOWED_OPEN_MODES))
        raise ValueError(
            f"Niedozwolony tryb otwarcia pliku zbioru: '{mode}'. Dozwolone tryby: {allowed}."
        )
    return mode


def _coerce_binary_file(content: File | IO[bytes] | bytes | bytearray | memoryview) -> File:
    if content is None:
        raise TypeError("Zawartość pliku nie może być None.")
    if isinstance(content, str):
        raise TypeError(
            "Zawartość pliku musi być przekazana jako bajty lub strumień binarny, nie str."
        )
    if isinstance(content, io.TextIOBase):
        raise TypeError(
            "Strumień pliku musi być otwarty w trybie binarnym, nie tekstowym."
        )

    if isinstance(content, (bytes, bytearray, memoryview)):
        return ContentFile(bytes(content))

    if isinstance(content, File):
        underlying = getattr(content, "file", None)
        if isinstance(underlying, io.TextIOBase):
            raise TypeError(
                "Obiekt File opakowuje strumień tekstowy zamiast binarnego."
            )
        sample = content.read(0)
        if isinstance(sample, str):
            raise TypeError(
                "Obiekt ContentFile/File zawiera dane tekstowe (str) zamiast bajtów (bytes)."
            )
        _rewind_if_seekable(content)
        return content

    if hasattr(content, "read") and callable(content.read):
        sample = content.read(0)
        if isinstance(sample, str):
            raise TypeError(
                "Strumień pliku zwraca str zamiast bytes; wymagany jest strumień binarny."
            )
        _rewind_if_seekable(content)
        return File(content)

    raise TypeError(
        f"Nieobsługiwany typ zawartości pliku: {type(content).__name__}."
    )


def _rewind_if_seekable(stream: Any) -> None:
    seek = getattr(stream, "seek", None)
    if not callable(seek):
        return
    seekable = getattr(stream, "seekable", None)
    if callable(seekable):
        try:
            if not seekable():
                return
        except (OSError, ValueError):
            return
    try:
        seek(0)
    except (OSError, ValueError, io.UnsupportedOperation):
        return


def _paths_overlap(path_a: Path, path_b: Path) -> bool:
    return (
        path_a == path_b
        or path_a.is_relative_to(path_b)
        or path_b.is_relative_to(path_a)
    )


@deconstructible
class DatasetFileSystemStorage(FileSystemStorage):
    """Filesystem storage for raw dataset files isolated outside public directories."""

    def __init__(
        self,
        location: str | Path | None = None,
        base_url: str | None = None,
        file_permissions_mode: int | None = 0o600,
        directory_permissions_mode: int | None = 0o700,
    ) -> None:
        if base_url is not None:
            raise ImproperlyConfigured(
                "DatasetFileSystemStorage nie może mieć ustawionego base_url – "
                "pliki zbiorów nie mogą być dostępne przez bezpośredni URL (NFR-1)."
            )

        self._orig_location = location
        self._orig_file_permissions_mode = file_permissions_mode
        self._orig_directory_permissions_mode = directory_permissions_mode

        resolved_location = self._resolve_and_validate_location(location)

        super().__init__(
            location=str(resolved_location) if location is not None else None,
            base_url=None,
            file_permissions_mode=file_permissions_mode,
            directory_permissions_mode=directory_permissions_mode,
            allow_overwrite=False,
        )

    @classmethod
    def _resolve_and_validate_location(cls, explicit_location: str | Path | None) -> Path:
        configured_location = (
            explicit_location
            if explicit_location is not None
            else getattr(settings, "DATASET_STORAGE_ROOT", None)
        )
        if not configured_location or not str(configured_location).strip():
            raise ImproperlyConfigured(
                "Ustawienie DATASET_STORAGE_ROOT musi wskazywać katalog dla plików zbiorów."
            )
        resolved_location = Path(configured_location).resolve()
        cls._validate_isolated_location(resolved_location)
        return resolved_location

    @cached_property
    def base_location(self) -> str:
        return str(self._resolve_and_validate_location(self._orig_location))

    def deconstruct(self) -> tuple[str, tuple[Any, ...], dict[str, Any]]:
        path, args, _ = super().deconstruct()
        kwargs: dict[str, Any] = {}
        if self._orig_location is not None:
            kwargs["location"] = str(self._orig_location)
        if self._orig_file_permissions_mode != 0o600:
            kwargs["file_permissions_mode"] = self._orig_file_permissions_mode
        if self._orig_directory_permissions_mode != 0o700:
            kwargs["directory_permissions_mode"] = self._orig_directory_permissions_mode
        return path, args, kwargs

    @staticmethod
    def _validate_isolated_location(resolved_location: Path) -> None:
        base_dir = getattr(settings, "BASE_DIR", None)
        if base_dir:
            resolved_base_dir = Path(base_dir).resolve()
            if resolved_location == resolved_base_dir:
                raise ImproperlyConfigured(
                    "DATASET_STORAGE_ROOT nie może wskazywać głównego katalogu projektu (BASE_DIR)."
                )

        media_root = getattr(settings, "MEDIA_ROOT", None)
        if media_root and str(media_root).strip():
            resolved_media_root = Path(media_root).resolve()
            if _paths_overlap(resolved_location, resolved_media_root):
                raise ImproperlyConfigured(
                    "DATASET_STORAGE_ROOT musi znajdować się poza katalogiem MEDIA_ROOT (NFR-1)."
                )

        static_root = getattr(settings, "STATIC_ROOT", None)
        if static_root and str(static_root).strip():
            resolved_static_root = Path(static_root).resolve()
            if _paths_overlap(resolved_location, resolved_static_root):
                raise ImproperlyConfigured(
                    "DATASET_STORAGE_ROOT musi znajdować się poza katalogiem STATIC_ROOT (NFR-1)."
                )

    def generate_filename(self, filename: str) -> str:
        if _is_canonical_uuid4_key(filename):
            return filename
        return generate_dataset_storage_name(filename)

    def get_available_name(self, name: str, max_length: int | None = None) -> str:
        candidate = name if _is_canonical_uuid4_key(name) else generate_dataset_storage_name(name)
        while self.exists(candidate):
            candidate = generate_dataset_storage_name(candidate)
        if max_length is not None and len(candidate) > max_length:
            raise SuspiciousFileOperation(
                f"Wygenerowany klucz pliku przekracza max_length={max_length}."
            )
        return candidate

    def path(self, name: str) -> str:
        validated = validate_storage_key(name)
        joined_path = super().path(validated)
        storage_root = Path(self.location).resolve()
        resolved_target = Path(joined_path).resolve()
        if resolved_target == storage_root or not resolved_target.is_relative_to(storage_root):
            raise SuspiciousFileOperation(
                f"Ścieżka pliku '{name}' wskazuje poza katalog storage zbiorów."
            )
        return str(resolved_target)

    def open(self, name: str, mode: str = "rb") -> File:
        validated_name = validate_storage_key(name)
        validated_mode = _validate_open_mode(mode)
        return super().open(validated_name, validated_mode)

    def exists(self, name: str) -> bool:
        validated_name = validate_storage_key(name)
        return super().exists(validated_name)

    def delete(self, name: str) -> None:
        validated_name = validate_storage_key(name)
        super().delete(validated_name)

    def size(self, name: str) -> int:
        validated_name = validate_storage_key(name)
        return super().size(validated_name)

    def url(self, name: str | None) -> str:
        raise ValueError("Pliki zbiorów nie są dostępne przez bezpośredni URL (NFR-1).")


@deconstructible
class DatasetStorage(Storage):
    """Backend-agnostic storage facade used by all domain modules (ADR-0007).

    Delegates persistence to ``settings.STORAGES[alias]`` (filesystem volume in MVP,
    swappable to ``django-storages`` S3/MinIO in Semester VI without touching callers)
    while consistently enforcing UUID keys, path-traversal protection, read-only file
    access, and URL blocking regardless of the underlying storage backend.
    """

    def __init__(self, alias: str = DATASET_STORAGE_ALIAS) -> None:
        self.alias = alias

    @property
    def backend(self) -> Storage:
        return storages[self.alias]

    def generate_filename(self, filename: str) -> str:
        return generate_dataset_storage_name(filename)

    def save(
        self,
        name: str | None,
        content: File | IO[bytes] | bytes | bytearray | memoryview,
        max_length: int | None = None,
    ) -> str:
        file_obj = _coerce_binary_file(content)
        source_name = name if name is not None else getattr(content, "name", None)
        uuid_key = generate_dataset_storage_name(source_name)
        while self.backend.exists(uuid_key):
            uuid_key = generate_dataset_storage_name(source_name)
        if max_length is not None and len(uuid_key) > max_length:
            raise SuspiciousFileOperation(
                f"Wygenerowany klucz pliku przekracza max_length={max_length}."
            )
        saved_key = self.backend.save(uuid_key, file_obj, max_length=max_length)
        return validate_storage_key(saved_key)

    def open(self, name: str, mode: str = "rb") -> File:
        validated_name = validate_storage_key(name)
        validated_mode = _validate_open_mode(mode)
        return self.backend.open(validated_name, validated_mode)

    def exists(self, name: str) -> bool:
        validated_name = validate_storage_key(name)
        return self.backend.exists(validated_name)

    def delete(self, name: str) -> None:
        validated_name = validate_storage_key(name)
        self.backend.delete(validated_name)

    def size(self, name: str) -> int:
        validated_name = validate_storage_key(name)
        return self.backend.size(validated_name)

    def path(self, name: str) -> str:
        validated_name = validate_storage_key(name)
        return self.backend.path(validated_name)

    def url(self, name: str | None) -> str:
        raise ValueError("Pliki zbiorów nie są dostępne przez bezpośredni URL (NFR-1).")


dataset_storage = DatasetStorage()


def get_dataset_storage() -> DatasetStorage:
    """Return the shared dataset storage interface."""
    return dataset_storage


def save_dataset_file(
    content: File | IO[bytes] | bytes | bytearray | memoryview,
    filename: str | None = None,
) -> str:
    """Save raw dataset content under a generated UUID key and return the storage key."""
    inferred_name = filename if filename is not None else getattr(content, "name", None)
    return dataset_storage.save(inferred_name, content)


def open_dataset_file(file_path: str, mode: str = "rb") -> File:
    """Open a stored dataset file in read-only mode via the storage interface."""
    return dataset_storage.open(file_path, mode=mode)


def dataset_file_exists(file_path: str) -> bool:
    """Check whether a stored dataset file exists under the given storage key."""
    return dataset_storage.exists(file_path)


def delete_dataset_file(file_path: str) -> None:
    """Delete a stored dataset file by its storage key."""
    dataset_storage.delete(file_path)


@receiver(setting_changed)
def _reset_dataset_storage_on_setting_change(*, setting: str, **kwargs: Any) -> None:
    if setting in {
        "DATASET_STORAGE_ROOT",
        "DATASET_STORAGE_BACKEND",
        "DATASET_STORAGE_ALLOWED_EXTENSIONS",
        "MEDIA_ROOT",
        "STATIC_ROOT",
    }:
        cached_storages = getattr(storages, "_storages", None)
        if isinstance(cached_storages, dict):
            cached_storages.pop(DATASET_STORAGE_ALIAS, None)
        if setting == "DATASET_STORAGE_BACKEND":
            storages.__dict__.pop("backends", None)
            if hasattr(storages, "_backends"):
                storages._backends = None

