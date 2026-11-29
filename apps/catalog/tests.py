from __future__ import annotations

import io
import os
import tempfile
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured, SuspiciousFileOperation
from django.core.files.base import ContentFile, File
from django.core.files.storage import storages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from apps.catalog.storage import (
    DatasetFileSystemStorage,
    dataset_file_exists,
    dataset_storage,
    dataset_upload_to,
    delete_dataset_file,
    get_dataset_storage,
    open_dataset_file,
    save_dataset_file,
)

User = get_user_model()


class StorageTestCaseMixin:
    """Sets up an isolated temporary directory outside the project for each test."""

    def setUp(self) -> None:
        super().setUp()
        self._temp_dir = tempfile.TemporaryDirectory()
        self.temp_parent = Path(self._temp_dir.name).resolve()
        self.storage_root = self.temp_parent / "datasets_volume"
        self.storage_root.mkdir(parents=True, exist_ok=True)
        self._override = override_settings(DATASET_STORAGE_ROOT=self.storage_root)
        self._override.enable()

    def tearDown(self) -> None:
        self._override.disable()
        self._temp_dir.cleanup()
        super().tearDown()


class DatasetStorageReadWriteTests(StorageTestCaseMixin, TestCase):
    def test_save_and_read_uploaded_csv_file_with_utf8_polish_chars(self) -> None:
        csv_bytes = (
            "id;imie;opis\r\n"
            "1;Żaneta;Zażółć gęślą jaźń\r\n"
            "2;Łukasz;Dane syntetyczne, test\n"
        ).encode("utf-8")
        uploaded = SimpleUploadedFile(
            "wnioski_kredytowe.csv",
            csv_bytes,
            content_type="text/csv",
        )

        saved_key = save_dataset_file(uploaded)

        self.assertTrue(dataset_file_exists(saved_key))
        self.assertEqual(dataset_storage.size(saved_key), len(csv_bytes))

        with open_dataset_file(saved_key, "rb") as binary_handle:
            self.assertEqual(binary_handle.read(), csv_bytes)

        with open_dataset_file(saved_key, "rt") as text_handle:
            text_content = text_handle.read()
            self.assertIn("Zażółć gęślą jaźń", text_content)

    def test_save_accepts_bytes_bytearray_memoryview_bytesio_and_binary_file(self) -> None:
        raw_payload = b"col_a,col_b\n10,20\n30,40\n"
        buffered_path = self.temp_parent / "source_input.bin"
        buffered_path.write_bytes(raw_payload)

        with buffered_path.open("rb") as raw_file_handle:
            cases = [
                ("bytes", raw_payload),
                ("bytearray", bytearray(raw_payload)),
                ("memoryview", memoryview(raw_payload)),
                ("bytesio", io.BytesIO(raw_payload)),
                ("contentfile", ContentFile(raw_payload)),
                ("django_file", File(io.BytesIO(raw_payload), name="sample.csv")),
                ("buffered_reader", raw_file_handle),
            ]
            for label, payload in cases:
                with self.subTest(payload_kind=label):
                    key = save_dataset_file(payload, filename="dataset.csv")
                    with open_dataset_file(key, "rb") as stored:
                        self.assertEqual(stored.read(), raw_payload)

    def test_save_rewinds_partially_consumed_seekable_stream(self) -> None:
        raw_payload = b"header_1,header_2\nrow_1_a,row_1_b\nrow_2_a,row_2_b\n"
        uploaded = SimpleUploadedFile("validated_first.csv", raw_payload, content_type="text/csv")
        # Simulate CSV header validation advancing cursor to EOF before saving.
        _ = uploaded.read()
        self.assertEqual(uploaded.tell(), len(raw_payload))

        saved_key = save_dataset_file(uploaded)

        with open_dataset_file(saved_key, "rb") as stored:
            self.assertEqual(stored.read(), raw_payload)

    def test_save_and_read_empty_file(self) -> None:
        saved_key = save_dataset_file(b"", filename="empty.csv")

        self.assertTrue(dataset_file_exists(saved_key))
        self.assertEqual(dataset_storage.size(saved_key), 0)
        with open_dataset_file(saved_key, "rb") as stored:
            self.assertEqual(stored.read(), b"")

    def test_save_and_read_large_multichunk_file(self) -> None:
        chunk_line = b"1234567890,syntetyczny_wiersz_testowy_dla_strumieniowania,99.5\n"
        large_payload = chunk_line * 4000  # ~252 KB (> File.DEFAULT_CHUNK_SIZE = 64 KB)
        self.assertGreater(len(large_payload), File.DEFAULT_CHUNK_SIZE * 3)

        saved_key = save_dataset_file(io.BytesIO(large_payload), filename="large.csv")

        self.assertEqual(dataset_storage.size(saved_key), len(large_payload))
        with open_dataset_file(saved_key, "rb") as stored:
            self.assertEqual(stored.read(), large_payload)

    def test_file_can_be_read_multiple_times_and_deleted_idempotently(self) -> None:
        payload = b"a,b\n1,2\n"
        saved_key = save_dataset_file(payload, filename="reusable.csv")

        for _ in range(3):
            with open_dataset_file(saved_key, "rb") as handle:
                self.assertEqual(handle.read(), payload)

        delete_dataset_file(saved_key)
        self.assertFalse(dataset_file_exists(saved_key))

        # Deleting an already-removed valid key must be a safe no-op.
        delete_dataset_file(saved_key)
        self.assertFalse(dataset_file_exists(saved_key))

    def test_open_nonexistent_valid_key_raises_file_not_found(self) -> None:
        missing_key = f"{uuid4()}.csv"
        self.assertFalse(dataset_file_exists(missing_key))
        with self.assertRaises(FileNotFoundError):
            open_dataset_file(missing_key, "rb")

    def test_open_rejects_write_append_exclusive_and_plus_modes(self) -> None:
        original = b"col\nimmutable\n"
        saved_key = save_dataset_file(original, filename="immutable.csv")

        for forbidden_mode in ("w", "wb", "wt", "a", "ab", "x", "xb", "r+", "rb+", "w+", ""):
            with self.subTest(mode=forbidden_mode):
                with self.assertRaises(ValueError):
                    open_dataset_file(saved_key, mode=forbidden_mode)
                with self.assertRaises(ValueError):
                    storages["datasets"].open(saved_key, mode=forbidden_mode)

        with open_dataset_file(saved_key, "rb") as handle:
            self.assertEqual(handle.read(), original)

    def test_save_rejects_invalid_content_types_without_creating_files(self) -> None:
        invalid_inputs = [
            None,
            "tekst zamiast bajtów",
            io.StringIO("a,b\n1,2\n"),
            ContentFile("tekst w ContentFile"),
            File(io.StringIO("tekst w File")),
            12345,
            {"col": [1, 2]},
        ]
        for bad_input in invalid_inputs:
            with self.subTest(bad_input=type(bad_input).__name__):
                with self.assertRaises(TypeError):
                    save_dataset_file(bad_input, filename="bad.csv")  # type: ignore[arg-type]

        self.assertEqual(list(self.storage_root.iterdir()), [])


class DatasetStorageUuidNamingTests(StorageTestCaseMixin, TestCase):
    def test_generated_key_is_uuid4_and_never_contains_user_filename_or_pii(self) -> None:
        user_filename = "jan_kowalski_44051401359_kredyty_2026.CSV"
        saved_key = save_dataset_file(b"a,b\n1,2\n", filename=user_filename)

        self.assertTrue(saved_key.endswith(".csv"))
        stem = saved_key[: -len(".csv")]
        parsed_uuid = UUID(stem)
        self.assertEqual(parsed_uuid.version, 4)
        self.assertEqual(str(parsed_uuid), stem)

        for forbidden_fragment in ("jan", "kowalski", "44051401359", "kredyty"):
            self.assertNotIn(forbidden_fragment, saved_key.lower())

    def test_whitelisted_extensions_normalized_and_untrusted_extensions_discarded(self) -> None:
        whitelisted_cases = [
            ("dane.csv", ".csv"),
            ("DANE.CSV", ".csv"),
            ("raport.2026.Parquet", ".parquet"),
            ("eksport.JSON", ".json"),
        ]
        for input_name, expected_ext in whitelisted_cases:
            with self.subTest(input_name=input_name):
                key = save_dataset_file(b"x\n1\n", filename=input_name)
                self.assertTrue(key.endswith(expected_ext))
                self.assertEqual(UUID(key[: -len(expected_ext)]).version, 4)

        stripped_cases = [
            "skrypt.exe",
            "shell.php",
            "strona.html",
            "dane.csv.bak",
            "archiwum.tar.gz",
            "jan.kowalski@example.com",
            "plik_bez_rozszerzenia",
            "plik_z_kropka.",
            ".csv",
            "",
            "   ",
            None,
        ]
        for input_name in stripped_cases:
            with self.subTest(input_name=input_name):
                key = save_dataset_file(b"x\n1\n", filename=input_name)
                self.assertNotIn(".", key)
                self.assertEqual(UUID(key).version, 4)

    @override_settings(DATASET_STORAGE_ALLOWED_EXTENSIONS=["tsv", ".avro"])
    def test_allowed_extensions_respect_django_settings_override(self) -> None:
        tsv_key = save_dataset_file(b"a\tb\n1\t2\n", filename="table.TSV")
        avro_key = save_dataset_file(b"\x00\x01", filename="events.avro")
        csv_key = save_dataset_file(b"a,b\n1,2\n", filename="legacy.csv")

        self.assertTrue(tsv_key.endswith(".tsv"))
        self.assertTrue(avro_key.endswith(".avro"))
        self.assertNotIn(".", csv_key)

    def test_duplicate_uploads_with_identical_filename_create_distinct_files(self) -> None:
        key_v1 = save_dataset_file(b"col\nv1\n", filename="zbior.csv")
        key_v2 = save_dataset_file(b"col\nv2\n", filename="zbior.csv")

        self.assertNotEqual(key_v1, key_v2)
        with open_dataset_file(key_v1, "rb") as f1, open_dataset_file(key_v2, "rb") as f2:
            self.assertEqual(f1.read(), b"col\nv1\n")
            self.assertEqual(f2.read(), b"col\nv2\n")

    def test_uuid_collision_retries_and_never_overwrites_existing_file(self) -> None:
        first_uuid = UUID("11111111-2222-4333-8444-555555555555")
        second_uuid = UUID("66666666-7777-4888-9999-aaaaaaaaaaaa")

        with patch("apps.catalog.storage.uuid4", side_effect=[first_uuid, first_uuid, second_uuid]):
            key_1 = save_dataset_file(b"pierwszy", filename="plik.csv")
            key_2 = save_dataset_file(b"drugi", filename="plik.csv")

        self.assertEqual(key_1, f"{first_uuid}.csv")
        self.assertEqual(key_2, f"{second_uuid}.csv")
        with open_dataset_file(key_1, "rb") as f1, open_dataset_file(key_2, "rb") as f2:
            self.assertEqual(f1.read(), b"pierwszy")
            self.assertEqual(f2.read(), b"drugi")

    def test_direct_filesystem_backend_save_enforces_uuid_and_no_overwrite(self) -> None:
        backend = storages["datasets"]
        key_1 = backend.save("dowolna_nazwa.csv", ContentFile(b"one"))
        self.assertTrue(key_1.endswith(".csv"))
        self.assertEqual(UUID(key_1[:-4]).version, 4)

        # Passing an already-existing canonical UUID4 key must allocate a new UUID4.
        key_2 = backend.save(key_1, ContentFile(b"two"))
        self.assertNotEqual(key_1, key_2)
        self.assertEqual(UUID(key_2[:-4]).version, 4)
        with backend.open(key_1, "rb") as f1, backend.open(key_2, "rb") as f2:
            self.assertEqual(f1.read(), b"one")
            self.assertEqual(f2.read(), b"two")

    def test_max_length_shorter_than_uuid_raises_suspicious_file_operation(self) -> None:
        with self.assertRaises(SuspiciousFileOperation):
            dataset_storage.save("plik.csv", ContentFile(b"abc"), max_length=10)
        with self.assertRaises(SuspiciousFileOperation):
            storages["datasets"].save("plik.csv", ContentFile(b"abc"), max_length=10)

    def test_deconstruct_and_upload_to_helpers_are_migration_safe(self) -> None:
        self.assertIs(get_dataset_storage(), dataset_storage)

        fs_path, fs_args, fs_kwargs = DatasetFileSystemStorage().deconstruct()
        self.assertEqual(fs_path, "apps.catalog.storage.DatasetFileSystemStorage")
        self.assertEqual(fs_args, ())
        self.assertEqual(fs_kwargs, {})

        facade_path, facade_args, facade_kwargs = dataset_storage.deconstruct()
        self.assertEqual(facade_path, "apps.catalog.storage.DatasetStorage")
        self.assertEqual(facade_args, ())
        self.assertEqual(facade_kwargs, {})

        upload_key = dataset_upload_to(instance=None, filename="../../dane.CSV")
        self.assertTrue(upload_key.endswith(".csv"))
        self.assertEqual(UUID(upload_key[:-4]).version, 4)


class DatasetStorageUrlIsolationTests(StorageTestCaseMixin, TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.regular_user = User.objects.create_user(
            username="catalog_user",
            password="StrongTestPassword123!",
        )
        cls.superuser = User.objects.create_superuser(
            username="catalog_admin",
            email="admin@example.com",
            password="StrongAdminPassword123!",
        )

    def test_saved_file_is_inaccessible_via_direct_urls_returns_404(self) -> None:
        secret_marker = b"SYNTHETIC_SECRET_MARKER_987654321"
        saved_key = save_dataset_file(secret_marker, filename="sekret.csv")

        candidate_urls = [
            f"/{saved_key}",
            f"/media/{saved_key}",
            f"/datasets/{saved_key}",
            f"/storage/{saved_key}",
            f"/static/{saved_key}",
            f"/var/datasets/{saved_key}",
        ]

        for debug_flag in (True, False):
            with override_settings(DEBUG=debug_flag, ALLOWED_HOSTS=["testserver", "localhost"]):
                for actor_label, user in (
                    ("anonymous", None),
                    ("regular_user", self.regular_user),
                    ("superuser", self.superuser),
                ):
                    if user is None:
                        self.client.logout()
                    else:
                        self.client.force_login(user)

                    for url in candidate_urls:
                        with self.subTest(debug=debug_flag, actor=actor_label, url=url):
                            response = self.client.get(url)
                            self.assertEqual(response.status_code, 404)
                            self.assertNotIn(secret_marker, response.content)

    def test_url_method_always_raises_value_error(self) -> None:
        saved_key = save_dataset_file(b"a,b\n1,2\n", filename="test.csv")

        with self.assertRaises(ValueError):
            dataset_storage.url(saved_key)
        with self.assertRaises(ValueError):
            storages["datasets"].url(saved_key)

    def test_filesystem_storage_rejects_non_none_base_url(self) -> None:
        with self.assertRaises(ImproperlyConfigured):
            DatasetFileSystemStorage(location=self.storage_root, base_url="/media/")

    def test_project_default_storage_root_is_isolated_from_media_static_and_base_dir(self) -> None:
        # Disable the test mixin's override momentarily to inspect real project defaults.
        self._override.disable()
        try:
            default_root = Path(settings.DATASET_STORAGE_ROOT).resolve()
            media_root = Path(settings.MEDIA_ROOT).resolve()
            static_root = Path(settings.STATIC_ROOT).resolve()
            base_dir = Path(settings.BASE_DIR).resolve()

            self.assertNotEqual(default_root, base_dir)
            self.assertFalse(default_root.is_relative_to(media_root))
            self.assertFalse(media_root.is_relative_to(default_root))
            self.assertFalse(default_root.is_relative_to(static_root))
            self.assertFalse(static_root.is_relative_to(default_root))
        finally:
            self._override.enable()

    def test_storage_rejects_locations_overlapping_media_static_or_base_dir(self) -> None:
        fake_media = self.temp_parent / "public_media"
        fake_static = self.temp_parent / "public_static"
        fake_media.mkdir()
        fake_static.mkdir()

        with override_settings(MEDIA_ROOT=fake_media, STATIC_ROOT=fake_static):
            invalid_locations = [
                fake_media,
                fake_media / "datasets",
                self.temp_parent,  # parent containing fake_media and fake_static
                fake_static,
                fake_static / "datasets",
                Path(settings.BASE_DIR),
            ]
            for bad_location in invalid_locations:
                with self.subTest(bad_location=str(bad_location)):
                    with self.assertRaises(ImproperlyConfigured):
                        DatasetFileSystemStorage(location=bad_location)

        with override_settings(DATASET_STORAGE_ROOT=""):
            with self.assertRaises(ImproperlyConfigured):
                DatasetFileSystemStorage(location=None)


class DatasetStoragePathTraversalSecurityTests(StorageTestCaseMixin, TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.outside_sentinel = self.temp_parent / "outside_sentinel.csv"
        self.sentinel_bytes = b"DO_NOT_TOUCH_OR_READ"
        self.outside_sentinel.write_bytes(self.sentinel_bytes)

    def test_saving_with_path_traversal_filenames_never_escapes_storage_root(self) -> None:
        malicious_filenames = [
            "../outside_sentinel.csv",
            "../../outside_sentinel.csv",
            "../../../etc/passwd",
            "..\\outside_sentinel.csv",
            "..\\..\\windows\\win.ini",
            "/etc/passwd",
            "/outside_sentinel.csv",
            "C:\\Temp\\outside_sentinel.csv",
            "subdir/../../../outside_sentinel.csv",
            "....//....//outside_sentinel.csv",
            "%2e%2e/%2e%2e/outside_sentinel.csv",
            "evil\x00../../outside_sentinel.csv",
            "..",
            ".",
            "",
            "   ",
            ("a" * 600) + ".csv",
        ]

        for malicious_name in malicious_filenames:
            with self.subTest(filename=malicious_name):
                saved_key = save_dataset_file(b"safe_inside_payload", filename=malicious_name)

                self.assertNotIn("..", saved_key)
                self.assertNotIn("/", saved_key)
                self.assertNotIn("\\", saved_key)

                resolved_saved_path = Path(dataset_storage.path(saved_key)).resolve()
                self.assertEqual(resolved_saved_path.parent, self.storage_root.resolve())
                self.assertTrue(resolved_saved_path.is_relative_to(self.storage_root.resolve()))

                # Verify sentinel file and parent directory were never modified or polluted.
                self.assertEqual(self.outside_sentinel.read_bytes(), self.sentinel_bytes)
                self.assertEqual(
                    set(self.temp_parent.iterdir()),
                    {self.storage_root, self.outside_sentinel},
                )

    def test_operations_with_traversal_or_malformed_keys_raise_suspicious_file_operation(
        self,
    ) -> None:
        malicious_keys = [
            "../outside_sentinel.csv",
            "../../outside_sentinel.csv",
            "../../../etc/passwd",
            "..\\outside_sentinel.csv",
            "..\\..\\outside_sentinel.csv",
            "/etc/passwd",
            str(self.outside_sentinel),
            "C:\\outside_sentinel.csv",
            "subdir/../../outside_sentinel.csv",
            "%2e%2e/outside_sentinel.csv",
            "%2e%2e%2foutside_sentinel.csv",
            "%5coutside_sentinel.csv",
            "bad\x00key.csv",
            "",
            "   ",
            ".",
            "..",
            " leading_space.csv",
            "trailing_space.csv ",
            "double//slash.csv",
            "/leading_slash.csv",
            "trailing_slash/",
        ]

        backend = storages["datasets"]
        operations = [
            ("facade_open", lambda k: open_dataset_file(k, "rb")),
            ("facade_exists", dataset_file_exists),
            ("facade_delete", delete_dataset_file),
            ("facade_size", dataset_storage.size),
            ("facade_path", dataset_storage.path),
            ("backend_open", lambda k: backend.open(k, "rb")),
            ("backend_exists", backend.exists),
            ("backend_delete", backend.delete),
            ("backend_size", backend.size),
            ("backend_path", backend.path),
        ]

        for bad_key in malicious_keys:
            for op_name, op_callable in operations:
                with self.subTest(key=bad_key, operation=op_name):
                    with self.assertRaises(SuspiciousFileOperation):
                        op_callable(bad_key)

        # Sentinel file in parent directory must remain completely intact after delete attempts.
        self.assertTrue(self.outside_sentinel.exists())
        self.assertEqual(self.outside_sentinel.read_bytes(), self.sentinel_bytes)

    def test_non_string_keys_raise_type_error(self) -> None:
        for invalid_key in (None, 123, ["key.csv"]):
            with self.subTest(invalid_key=repr(invalid_key)):
                with self.assertRaises(TypeError):
                    open_dataset_file(invalid_key)  # type: ignore[arg-type]
                with self.assertRaises(TypeError):
                    dataset_file_exists(invalid_key)  # type: ignore[arg-type]
                with self.assertRaises(TypeError):
                    delete_dataset_file(invalid_key)  # type: ignore[arg-type]

    def test_symlink_escaping_storage_root_is_rejected(self) -> None:
        symlink_name = f"{uuid4()}.csv"
        symlink_path = self.storage_root / symlink_name
        try:
            os.symlink(self.outside_sentinel, symlink_path)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"Tworzenie symlinków niedostępne w tym środowisku OS: {exc}")

        with self.assertRaises(SuspiciousFileOperation):
            dataset_storage.path(symlink_name)
        with self.assertRaises(SuspiciousFileOperation):
            open_dataset_file(symlink_name, "rb")


class DatasetStorageBackendSwapAndComposeTests(StorageTestCaseMixin, TestCase):
    def test_swapping_backend_to_object_like_in_memory_storage_requires_no_code_changes(
        self,
    ) -> None:
        in_memory_storages = {
            **settings.STORAGES,
            "datasets": {
                "BACKEND": "django.core.files.storage.InMemoryStorage",
            },
        }
        with override_settings(STORAGES=in_memory_storages):
            payload = b"col1,col2\n100,200\n"
            saved_key = save_dataset_file(payload, filename="../../minio_ready.CSV")

            self.assertTrue(saved_key.endswith(".csv"))
            self.assertEqual(UUID(saved_key[:-4]).version, 4)
            self.assertTrue(dataset_file_exists(saved_key))
            self.assertEqual(dataset_storage.size(saved_key), len(payload))

            with open_dataset_file(saved_key, "rb") as stream:
                self.assertEqual(stream.read(), payload)

            # Even when backend is swapped, direct URLs and traversal stay blocked.
            with self.assertRaises(ValueError):
                dataset_storage.url(saved_key)
            with self.assertRaises(SuspiciousFileOperation):
                open_dataset_file("../outside.csv", "rb")

            delete_dataset_file(saved_key)
            self.assertFalse(dataset_file_exists(saved_key))

    def test_separate_web_and_worker_storage_instances_see_same_shared_volume_file(self) -> None:
        web_storage = DatasetFileSystemStorage(location=self.storage_root)
        worker_storage = DatasetFileSystemStorage(location=self.storage_root)

        csv_payload = b"id,wartosc\n1,42\n2,84\n"
        saved_key = web_storage.save("upload_z_web.csv", ContentFile(csv_payload))

        self.assertTrue(worker_storage.exists(saved_key))
        with worker_storage.open(saved_key, "rb") as worker_handle:
            self.assertEqual(worker_handle.read(), csv_payload)

    def test_docker_compose_shares_datasets_volume_between_web_and_worker(self) -> None:
        compose_path = Path(settings.BASE_DIR) / "docker-compose.yml"
        compose_text = compose_path.read_text(encoding="utf-8")

        expected_mount = "- datasets_data:/var/lib/governance/datasets"
        expected_env = "DATASET_STORAGE_ROOT: /var/lib/governance/datasets"

        self.assertIn("\nvolumes:\n", compose_text)
        self.assertIn("  datasets_data:", compose_text)
        self.assertGreaterEqual(compose_text.count(expected_mount), 2)
        self.assertGreaterEqual(compose_text.count(expected_env), 2)
