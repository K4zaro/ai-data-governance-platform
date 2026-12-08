from __future__ import annotations

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile, TemporaryUploadedFile
from django.test import SimpleTestCase, override_settings

from apps.catalog.validation import validate_dataset_csv


def upload(content: bytes, name: str = "dane.csv") -> SimpleUploadedFile:
    return SimpleUploadedFile(name, content, content_type="text/csv")


@override_settings(DATASET_MAX_UPLOAD_BYTES=1024)
class ValidateDatasetCsvTests(SimpleTestCase):
    def assertRejected(self, f, code: str) -> ValidationError:
        with self.assertRaises(ValidationError) as ctx:
            validate_dataset_csv(f)
        self.assertEqual(ctx.exception.code, code)
        return ctx.exception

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

    def test_crlf_and_blank_lines_are_accepted(self) -> None:
        info = validate_dataset_csv(upload(b"a,b\r\n1,2\r\n\r\n3,4"))
        self.assertEqual(info.columns, ["a", "b"])

    def test_quoted_field_with_newline_is_accepted(self) -> None:
        info = validate_dataset_csv(upload(b'a,b\n1,"linia 1\nlinia 2"\n'))
        self.assertEqual(info.columns, ["a", "b"])

    def test_unicode_line_separators_in_unquoted_field_are_plain_text(self) -> None:
        for char in ("\u2028", "\u2029", "\x0b", "\x0c", "\x85"):
            with self.subTest(char=repr(char)):
                content = f"a,b\n1,x{char}y\n2,z\n".encode()
                info = validate_dataset_csv(upload(content))
                self.assertEqual(info.columns, ["a", "b"])

    def test_unicode_line_separator_in_quoted_field_is_accepted(self) -> None:
        content = 'a,b\n1,"x\u2028y"\n2,z\n'.encode()
        self.assertEqual(validate_dataset_csv(upload(content)).columns, ["a", "b"])

    def test_lone_carriage_return_line_endings_are_accepted(self) -> None:
        info = validate_dataset_csv(upload(b"a,b\r1,2\r3,4\r"))
        self.assertEqual(info.columns, ["a", "b"])

    def test_wrong_row_is_still_found_with_lone_carriage_returns(self) -> None:
        error = self.assertRejected(upload(b"a,b\r1,2\r3\r"), "corrupted")
        self.assertIn("wiersz 3", error.message)

    def test_file_position_is_reset(self) -> None:
        f = upload(b"a,b\n1,2\n")
        validate_dataset_csv(f)
        self.assertEqual(f.read(3), b"a,b")

    def test_file_position_is_reset_after_error(self) -> None:
        f = upload(b"a,b\n1,2\n3\n")
        self.assertRejected(f, "corrupted")
        self.assertEqual(f.read(3), b"a,b")

    def test_empty_file(self) -> None:
        self.assertRejected(upload(b""), "empty")

    def test_only_blank_lines(self) -> None:
        self.assertRejected(upload(b"\n\n\n"), "empty")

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
        error = self.assertRejected(upload(b"a,b,c\n1,2,3\n4,5\n"), "corrupted")
        self.assertIn("wiersz 3", error.message)

    def test_unknown_delimiter(self) -> None:
        self.assertRejected(upload(b"a|b|c\n1|2|3\n"), "bad_delimiter")

    def test_single_column_file_gets_clear_message(self) -> None:
        error = self.assertRejected(upload(b"id\n1\n2\n"), "bad_delimiter")
        self.assertEqual(
            error.message,
            "Plik musi mieć co najmniej dwie kolumny oddzielone przecinkiem (,) "
            "lub średnikiem (;).",
        )

    def test_blank_header_name(self) -> None:
        self.assertRejected(upload(b"a,,c\n1,2,3\n"), "corrupted")

    # IAP-80: zduplikowane nazwy kolumn
    def test_duplicate_column_name_is_rejected(self) -> None:
        error = self.assertRejected(upload(b"id,email,email\n1,a,b\n"), "duplicate_column")
        self.assertIn("zduplikowaną nazwę kolumny", error.message)
        self.assertIn("„email”", error.message)

    def test_duplicate_differing_only_by_spaces_is_rejected(self) -> None:
        error = self.assertRejected(upload(b"id; nazwa;nazwa \n1;a;b\n"), "duplicate_column")
        self.assertIn("„nazwa”", error.message)

    def test_duplicate_differing_only_by_case_is_rejected(self) -> None:
        # Do potwierdzenia z PO: porównanie bez rozróżniania wielkości liter.
        error = self.assertRejected(upload(b"id,Email,email\n1,a,b\n"), "duplicate_column")
        self.assertIn("„email”", error.message)

    def test_similar_but_different_names_are_accepted(self) -> None:
        info = validate_dataset_csv(upload(b"email,email_2,e mail\n1,2,3\n"))
        self.assertEqual(info.columns, ["email", "email_2", "e mail"])


@override_settings(DATASET_MAX_UPLOAD_BYTES=10 * 1024 * 1024)
class LargeFileTests(SimpleTestCase):
    def make_file(self, body: bytes) -> TemporaryUploadedFile:
        tmp = TemporaryUploadedFile("duzy.csv", "text/csv", len(body), "utf-8")
        tmp.write(body)
        tmp.flush()
        tmp.seek(0)
        self.addCleanup(tmp.close)
        return tmp

    @staticmethod
    def valid_rows(count: int) -> bytes:
        return b"".join(f"{i};Zażółć gęślą jaźń {i}\n".encode() for i in range(count))

    def test_large_valid_file_is_accepted(self) -> None:
        body = b"id;nazwa\n" + self.valid_rows(20000)
        self.assertGreater(len(body), 3 * 64 * 1024)
        info = validate_dataset_csv(self.make_file(body))
        self.assertEqual(info.delimiter, ";")
        self.assertEqual(info.columns, ["id", "nazwa"])

    def test_unicode_separator_on_chunk_boundary_is_plain_text(self) -> None:
        # U+2028 w polach rozrzuconych po całym pliku, także na granicach fragmentów 64 KB
        body = b"id;opis\n" + b"".join(
            f"{i};tekst\u2028z\u2029przerwą {i}\n".encode() for i in range(20000)
        )
        self.assertGreater(len(body), 3 * 64 * 1024)
        info = validate_dataset_csv(self.make_file(body))
        self.assertEqual(info.columns, ["id", "opis"])

    def test_wrong_row_after_first_64kb_is_rejected(self) -> None:
        good = b"id;nazwa\n" + self.valid_rows(20000)
        self.assertGreater(len(good), 3 * 64 * 1024)
        body = good + b"bledny;wiersz;za;duzo\n" + self.valid_rows(10)
        with self.assertRaises(ValidationError) as ctx:
            validate_dataset_csv(self.make_file(body))
        self.assertEqual(ctx.exception.code, "corrupted")
        self.assertIn("wiersz 20002", ctx.exception.message)

    def test_wrong_last_row_without_newline_is_rejected(self) -> None:
        body = b"id;nazwa\n" + self.valid_rows(20000) + b"ostatni"
        with self.assertRaises(ValidationError) as ctx:
            validate_dataset_csv(self.make_file(body))
        self.assertEqual(ctx.exception.code, "corrupted")

    def test_invalid_utf8_after_first_64kb_is_rejected(self) -> None:
        body = b"id;nazwa\n" + self.valid_rows(20000) + "1;żółć\n".encode("cp1250")
        with self.assertRaises(ValidationError) as ctx:
            validate_dataset_csv(self.make_file(body))
        self.assertEqual(ctx.exception.code, "bad_encoding")
