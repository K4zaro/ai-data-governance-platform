from __future__ import annotations

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile, TemporaryUploadedFile
from django.test import SimpleTestCase, override_settings

from apps.catalog.validation import validate_dataset_csv


def upload(content: bytes, name: str = "dane.csv") -> SimpleUploadedFile:
    return SimpleUploadedFile(name, content, content_type="text/csv")


@override_settings(DATASET_MAX_UPLOAD_BYTES=1024)
class ValidateDatasetCsvTests(SimpleTestCase):
    def assertRejected(self, f, code: str) -> None:
        with self.assertRaises(ValidationError) as ctx:
            validate_dataset_csv(f)
        self.assertEqual(ctx.exception.code, code)

    def test_valid_comma_file(self) -> None:
        info = validate_dataset_csv(upload(b"id,imie\n1,Jan\n2,Anna\n"))
        self.assertEqual(info.delimiter, ",")
        self.assertEqual(info.columns, ["id", "imie"])

    def test_valid_semicolon_file(self) -> None:
        info = validate_dataset_csv(upload(b"id;imie\n1;Jan\n"))
        self.assertEqual(info.delimiter, ";")

    def test_utf8_with_bom_and_polish_chars(self) -> None:
        info = validate_dataset_csv(upload("id;imię\n1;Żółć\n".encode("utf-8-sig")))
        self.assertEqual(info.columns, ["id", "imię"])

    def test_file_position_is_reset(self) -> None:
        f = upload(b"a,b\n1,2\n")
        validate_dataset_csv(f)
        self.assertEqual(f.read(3), b"a,b")

    def test_empty_file(self) -> None:
        self.assertRejected(upload(b""), "empty")

    def test_header_only(self) -> None:
        self.assertRejected(upload(b"id,imie\n"), "empty")

    def test_wrong_extension(self) -> None:
        self.assertRejected(upload(b"a,b\n1,2\n", name="dane.txt"), "invalid_type")

    def test_too_large(self) -> None:
        self.assertRejected(upload(b"a,b\n" + b"1,2\n" * 1000), "too_large")

    def test_not_utf8(self) -> None:
        self.assertRejected(upload("a;b\nżółć;2\n".encode("cp1250")), "bad_encoding")

    def test_binary_file(self) -> None:
        self.assertRejected(upload(b"a,b\n\x00\x01\x02,2\n"), "corrupted")

    def test_inconsistent_columns(self) -> None:
        self.assertRejected(upload(b"a,b,c\n1,2,3\n4,5\n"), "corrupted")

    def test_unknown_delimiter(self) -> None:
        self.assertRejected(upload(b"a|b|c\n1|2|3\n"), "bad_delimiter")

    def test_blank_header_name(self) -> None:
        self.assertRejected(upload(b"a,,c\n1,2,3\n"), "corrupted")


@override_settings(DATASET_MAX_UPLOAD_BYTES=10 * 1024 * 1024)
class LargeFileTests(SimpleTestCase):
    def test_large_file_sampled_in_chunks(self) -> None:
        body = b"id;nazwa\n" + b"".join(
            f"{i};Zażółć gęślą jaźń {i}\n".encode() for i in range(20000)
        )
        tmp = TemporaryUploadedFile("duzy.csv", "text/csv", len(body), "utf-8")
        tmp.write(body)
        tmp.flush()
        tmp.seek(0)
        self.assertGreater(len(body), 3 * 64 * 1024)
        info = validate_dataset_csv(tmp)
        self.assertEqual(info.delimiter, ";")
        self.assertEqual(info.columns, ["id", "nazwa"])
        tmp.close()