"""Testy automatycznej klasyfikacji kolumn (IAP-11, FR-1.3).

Wszystkie wartości są syntetyczne: PESEL-e mają poprawną albo celowo zepsutą cyfrę kontrolną,
numery kont to przykładowe IBAN-y z dokumentacji bankowej.
"""
from __future__ import annotations

import io
import json
import tempfile
import time
from pathlib import Path

import pandas as pd
from django.test import SimpleTestCase

from apps.catalog.classification import (
    CLASSIFICATION_INTERNAL,
    DTYPE_BOOLEAN,
    CLASSIFICATION_PII,
    CLASSIFICATION_SENSITIVE,
    MATCH_THRESHOLD,
    TYPE_BANK_ACCOUNT,
    TYPE_EMAIL,
    TYPE_NIP,
    TYPE_PESEL,
    TYPE_PHONE,
    classify_column,
    load_dictionaries,
    name_tokens,
)
from apps.catalog.models import DatasetColumn
from apps.catalog.profiling import DTYPE_BOOLEAN as PROFILING_DTYPE_BOOLEAN
from apps.catalog.profiling import profile_csv

VALID_PESELS = ("44051401359", "02270803624", "90090515836", "85010112345")
INVALID_PESELS = ("44051401358", "02270803628", "90090515830", "85010112340")
VALID_NIPS = ("7877893282", "792-174-21-83", "096-79-29-086", "PL1003390752")
INVALID_NIPS = ("7877893283", "792-174-21-84", "096-79-29-087", "PL1003390753")
VALID_ACCOUNTS = ("PL61109010140000071219812874", "61 1090 1014 0000 0712 1981 2874")


def _values(*values: str) -> pd.Series:
    return pd.Series(list(values), dtype=str)


def _classify(name: str, *values: str):
    return classify_column(name, _values(*values))


class PeselDetectorTests(SimpleTestCase):
    def test_valid_pesels_are_pii(self) -> None:
        result = _classify("kolumna_a", *VALID_PESELS)

        self.assertEqual(result.classification, CLASSIFICATION_PII)
        self.assertEqual(result.detected_type, TYPE_PESEL)
        self.assertEqual(result.confidence, 1.0)

    def test_wrong_checksum_is_not_pesel(self) -> None:
        result = _classify("kolumna_a", *INVALID_PESELS)

        self.assertEqual(result.classification, CLASSIFICATION_INTERNAL)
        self.assertEqual(result.detected_type, "")

    def test_non_ascii_digits_do_not_crash_and_are_not_pesel(self) -> None:
        # Cyfry arabsko-indyjskie pasują do \d, ale nie są numerem PESEL.
        result = _classify("kolumna_a", "٤٤٠٥١٤٠١٣٥٩")

        self.assertEqual(result.classification, CLASSIFICATION_INTERNAL)


class NipDetectorTests(SimpleTestCase):
    def test_valid_nips_in_various_formats_are_pii(self) -> None:
        result = _classify("kolumna_a", *VALID_NIPS)

        self.assertEqual((result.classification, result.detected_type), (CLASSIFICATION_PII, TYPE_NIP))
        self.assertEqual(result.confidence, 1.0)

    def test_wrong_checksum_is_not_nip(self) -> None:
        self.assertEqual(_classify("kolumna_a", *INVALID_NIPS).classification, CLASSIFICATION_INTERNAL)

    def test_checksum_equal_to_ten_is_invalid(self) -> None:
        # 123456789: suma ważona mod 11 = 10, więc żadna cyfra kontrolna nie jest poprawna.
        self.assertEqual(
            _classify("kolumna_a", *(f"123456789{d}" for d in range(10))).classification,
            CLASSIFICATION_INTERNAL,
        )

    def test_nip_name_with_some_matching_values_stays_pii(self) -> None:
        result = _classify("nip", "7877893282", "brak")

        self.assertEqual((result.classification, result.detected_type), (CLASSIFICATION_PII, TYPE_NIP))
        self.assertEqual(result.confidence, 0.5)


class EmailDetectorTests(SimpleTestCase):
    def test_emails_with_polish_letters_are_pii(self) -> None:
        result = _classify("kontakt", "łukasz@example.pl", "żaneta.ćwik@poczta.pl")

        self.assertEqual(result.detected_type, TYPE_EMAIL)

    def test_emails_are_pii(self) -> None:
        result = _classify("kontakt", "jan.kowalski@example.com", "a.nowak+test@firma.com.pl")

        self.assertEqual((result.classification, result.detected_type), (CLASSIFICATION_PII, TYPE_EMAIL))

    def test_text_with_at_sign_is_not_email(self) -> None:
        result = _classify("uwagi", "spotkanie @ biuro", "cena@", "@firma.pl")

        self.assertEqual(result.classification, CLASSIFICATION_INTERNAL)


class PhoneDetectorTests(SimpleTestCase):
    def test_formatted_phone_numbers_are_pii(self) -> None:
        result = _classify("kontakt", "+48 600 100 200", "600-100-200", "0048600100200", "12 345 67 89")

        self.assertEqual((result.classification, result.detected_type), (CLASSIFICATION_PII, TYPE_PHONE))

    def test_bare_nine_digits_without_phone_name_are_not_phone(self) -> None:
        # Gołe 9 cyfr to zwykle identyfikator (numer klienta, numer zamówienia).
        result = _classify("numer_klienta", "600100200", "123456789")

        self.assertEqual(result.classification, CLASSIFICATION_INTERNAL)

    def test_bare_nine_digits_with_phone_name_are_phone_with_confidence(self) -> None:
        result = _classify("telefon_kontaktowy", "600100200", "123456789")

        self.assertEqual((result.classification, result.detected_type), (CLASSIFICATION_PII, TYPE_PHONE))
        self.assertEqual(result.confidence, 1.0)

    def test_amounts_with_thousand_separators_are_not_phone(self) -> None:
        result = _classify("kwota", "100 000 000", "123 456 789")

        self.assertEqual(result.classification, CLASSIFICATION_INTERNAL)

    def test_three_three_three_format_with_phone_name_is_phone(self) -> None:
        result = _classify("telefon", "600 100 200", "601 200 300")

        self.assertEqual((result.detected_type, result.confidence), (TYPE_PHONE, 1.0))

    def test_three_three_three_format_with_country_prefix_is_phone(self) -> None:
        self.assertEqual(_classify("kontakt", "+48 600 100 200").detected_type, TYPE_PHONE)

    def test_prefix_in_parentheses_and_dot_separators_are_phone(self) -> None:
        # Formaty z drugiego review PR #20.
        result = _classify("kontakt", "(+48) 600 100 200", "(0048) 601-200-300", "+48.602.300.400")

        self.assertEqual((result.detected_type, result.confidence), (TYPE_PHONE, 1.0))

    def test_dot_format_with_phone_name_is_phone(self) -> None:
        self.assertEqual(_classify("telefon", "600.100.200", "601.200.300").detected_type, TYPE_PHONE)

    def test_amounts_with_dot_thousand_separators_are_not_phone(self) -> None:
        self.assertEqual(_classify("kwota", "100.000.000", "123.456.789").classification, CLASSIFICATION_INTERNAL)

    def test_wrong_digit_count_is_not_phone(self) -> None:
        result = _classify("kontakt", "600-100-20", "600 100 200 1")

        self.assertEqual(result.classification, CLASSIFICATION_INTERNAL)


class BankAccountDetectorTests(SimpleTestCase):
    def test_nrb_and_iban_are_pii(self) -> None:
        result = _classify("kolumna_a", *VALID_ACCOUNTS)

        self.assertEqual(
            (result.classification, result.detected_type), (CLASSIFICATION_PII, TYPE_BANK_ACCOUNT)
        )

    def test_wrong_checksum_is_not_account(self) -> None:
        result = _classify("kolumna_a", "PL61109010140000071219812875", "61109010140000071219812870")

        self.assertEqual(result.classification, CLASSIFICATION_INTERNAL)

    def test_iban_with_letters_and_different_lengths(self) -> None:
        result = _classify(
            "kolumna_a", "GB82 WEST 1234 5698 7654 32", "DE89 3704 0044 0532 0130 00",
            "FR14 2004 1010 0505 0001 3M02 606",
        )

        self.assertEqual((result.detected_type, result.confidence), (TYPE_BANK_ACCOUNT, 1.0))


class ThresholdTests(SimpleTestCase):
    def test_threshold_is_80_percent(self) -> None:
        self.assertEqual(MATCH_THRESHOLD, 0.8)

    def test_exactly_threshold_is_enough(self) -> None:
        result = _classify("kolumna_a", *VALID_PESELS, "brak")  # 4 z 5 = 80%

        self.assertEqual(result.detected_type, TYPE_PESEL)
        self.assertEqual(result.confidence, 0.8)

    def test_filter_does_not_skip_matches_after_initial_values(self) -> None:
        values = ["brak"] * 100 + [VALID_PESELS[0]] * 400

        result = classify_column("kolumna_a", pd.Series(values, dtype=str))

        self.assertEqual((result.detected_type, result.confidence), (TYPE_PESEL, 0.8))

    def test_below_threshold_is_not_enough(self) -> None:
        result = _classify("kolumna_a", *VALID_PESELS[:3], "brak", "brak")  # 3 z 5 = 60%

        self.assertEqual(result.classification, CLASSIFICATION_INTERNAL)

    def test_threshold_uses_raw_ratio_not_rounded(self) -> None:
        # 19 999 z 25 000 = 79,996%: po zaokrągleniu do 4 miejsc byłoby 0.8, ale to poniżej progu.
        values = [VALID_PESELS[0]] * 19_999 + ["brak"] * 5_001

        result = _classify("kolumna_a", *values)

        self.assertEqual(result.classification, CLASSIFICATION_INTERNAL)

    def test_confidence_is_rounded_for_storage(self) -> None:
        result = _classify("kolumna_a", *VALID_PESELS, *VALID_PESELS, "brak")  # 8 z 9

        self.assertEqual(result.confidence, 0.8889)

    def test_values_are_compared_after_stripping_spaces(self) -> None:
        result = _classify("kolumna_a", " 44051401359 ", "02270803624")

        self.assertEqual(result.detected_type, TYPE_PESEL)


class ColumnNameTests(SimpleTestCase):
    def test_name_tokens_handle_case_polish_letters_and_separators(self) -> None:
        cases = {
            "Nazwisko": ("nazwisko",),
            "imięNazwisko": ("imie", "nazwisko"),
            "E-mail klienta": ("e", "mail", "klienta"),
            "Wyznanie religijne": ("wyznanie", "religijne"),
            "Łódź_ZDROWIE": ("lodz", "zdrowie"),
            # Skrót wielkimi literami przed kolejnym słowem (review PR #20)
            "PESELOjca": ("pesel", "ojca"),
            "IBANKlienta": ("iban", "klienta"),
            "NIPFirmy": ("nip", "firmy"),
            "peselOjca": ("pesel", "ojca"),
            "ID": ("id",),
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(name_tokens(name), expected)

    def test_pii_names_without_values_detector(self) -> None:
        cases = {
            "nazwisko": "LAST_NAME",
            "firstName": "FIRST_NAME",
            "imie_i_nazwisko": "FULL_NAME",
            "adres_zamieszkania": "ADDRESS",
            "data_urodzenia": "BIRTH_DATE",
            "nr_dowodu": "ID_DOCUMENT",
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                result = _classify(name, "x")
                self.assertEqual(result.classification, CLASSIFICATION_PII)
                self.assertEqual(result.detected_type, expected)
                self.assertIsNone(result.confidence)

    def test_name_match_reports_measured_confidence_when_values_disagree(self) -> None:
        # Nazwa mówi PESEL, ale tylko połowa wartości to poprawne PESEL-e: zostaje PII,
        # a pewność 0.5 podpowiada Stewardowi, że warto sprawdzić kolumnę.
        result = _classify("pesel", "44051401359", "123")

        self.assertEqual((result.classification, result.detected_type), (CLASSIFICATION_PII, TYPE_PESEL))
        self.assertEqual(result.confidence, 0.5)

    def test_values_win_over_name_when_above_threshold(self) -> None:
        result = _classify("telefon", "jan@example.com", "anna@example.com")

        self.assertEqual(result.detected_type, TYPE_EMAIL)

    def test_longest_dictionary_entry_wins(self) -> None:
        # "adres" (ADDRESS) i "adres_email" (EMAIL) pasują; dłuższy wpis jest bardziej konkretny.
        # Pusta kolumna: wartości nie przeczą nazwie, więc decyduje słownik.
        self.assertEqual(_classify("adres_email").detected_type, TYPE_EMAIL)

    def test_words_are_matched_whole_not_as_substrings(self) -> None:
        for name in ("hotel", "nazwa_partii_towaru", "pochodzenie_danych"):
            with self.subTest(name=name):
                self.assertEqual(_classify(name, "x").classification, CLASSIFICATION_INTERNAL)

    def test_sensitive_names(self) -> None:
        cases = {
            "stan_zdrowia": "HEALTH",
            "diagnozy": "HEALTH",
            "wyznanie": "RELIGION",
            "pochodzenie_etniczne": "ETHNIC_ORIGIN",
            "poglady_polityczne": "POLITICAL_OPINION",
            "zwiazek_zawodowy": "TRADE_UNION",
            "orientacja_seksualna": "SEXUAL_ORIENTATION",
            "dane_genetyczne": "GENETIC",
            "dane_biometryczne": "BIOMETRIC",
            "swiatopoglad": "PHILOSOPHICAL_BELIEF",
            "przekonania_filozoficzne": "PHILOSOPHICAL_BELIEF",
            "philosophical_beliefs": "PHILOSOPHICAL_BELIEF",
            "partia_polityczna": "POLITICAL_OPINION",
            "health_status": "HEALTH",
            "health": "HEALTH",
            "Health": "HEALTH",
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                result = _classify(name, "x")
                self.assertEqual(result.classification, CLASSIFICATION_SENSITIVE)
                self.assertEqual(result.detected_type, expected)

    def test_business_names_are_not_sensitive(self) -> None:
        # Fałszywe SENSITIVE zgłoszone w review PR #20.
        for name in ("partia", "partia_produkcyjna", "rasa_psa", "race_id", "health_score"):
            with self.subTest(name=name):
                self.assertNotEqual(_classify(name, "x").classification, CLASSIFICATION_SENSITIVE)

    def test_acronym_names_match_dictionary(self) -> None:
        cases = {
            ("PESELOjca", VALID_PESELS[0]): TYPE_PESEL,
            ("IBANKlienta", VALID_ACCOUNTS[0]): TYPE_BANK_ACCOUNT,
            ("NIPFirmy", VALID_NIPS[0]): TYPE_NIP,
        }
        for (name, value), expected in cases.items():
            with self.subTest(name=name):
                # Tylko jedna wartość, więc wynik wynika z nazwy albo wartości; obie wskazują typ.
                self.assertEqual(_classify(name, "brak", value).detected_type, expected)

    def test_phone_names_from_review(self) -> None:
        for name in ("telephone", "mobile_number", "nr_komorkowy", "telefon_komorkowy", "nr_kontaktowy"):
            with self.subTest(name=name):
                result = _classify(name, "600100200", "601200300")
                self.assertEqual(result.detected_type, TYPE_PHONE)

    def test_ip_address_is_separate_type(self) -> None:
        for name in ("adres_ip", "ip_address", "ip", "IP"):
            with self.subTest(name=name):
                result = _classify(name, "192.168.0.1")
                self.assertEqual((result.classification, result.detected_type), (CLASSIFICATION_PII, "IP_ADDRESS"))

    def test_ip_word_inside_name_is_not_ip_address(self) -> None:
        for name in ("ip_kamery", "ip_serwera", "adres_kamery_ip"):
            with self.subTest(name=name):
                self.assertNotEqual(_classify(name, "10.0.0.1").detected_type, "IP_ADDRESS")

    def test_mobile_app_columns_are_not_phone(self) -> None:
        for name in ("mobile_app_version", "mobile_os"):
            with self.subTest(name=name):
                self.assertEqual(_classify(name, "1.2.3", "android").classification, CLASSIFICATION_INTERNAL)

    def test_mobile_phone_names_are_phone(self) -> None:
        for name in ("mobile", "mobile_phone", "mobile_number", "mobileNo"):
            with self.subTest(name=name):
                self.assertEqual(_classify(name, "600100200").detected_type, TYPE_PHONE)

    def test_ignored_names_are_not_pii_by_name(self) -> None:
        for name in ("adres_url", "adres_www", "adres_strony"):
            with self.subTest(name=name):
                result = _classify(name, "https://example.com")
                self.assertEqual(result.classification, CLASSIFICATION_INTERNAL)

    def test_url_word_does_not_hide_personal_name(self) -> None:
        for name, expected in (("nazwisko_url", "LAST_NAME"), ("email_website", TYPE_EMAIL)):
            with self.subTest(name=name):
                result = _classify(name)
                self.assertEqual((result.classification, result.detected_type), (CLASSIFICATION_PII, expected))

    def test_ignored_name_still_uses_value_detectors(self) -> None:
        result = _classify("adres_url", "jan@example.com", "anna@example.com")

        self.assertEqual(result.detected_type, TYPE_EMAIL)


class NameContradictedByValuesTests(SimpleTestCase):
    """Review PR #20: nazwa nie daje PII, gdy wartości są wyraźnie innego rodzaju (flaga albo,
    dla typów numerycznych, krótkie liczby). Inne niepasujące wartości nie przeczą nazwie."""

    def test_flags_and_short_numbers_contradict_name(self) -> None:
        cases = {
            "email_verified": ("true", "false"),
            "zgoda_mail": ("TRUE", "False"),
            "liczba_telefonow": ("1", "2", "0"),
            "telefon_potwierdzony": ("tak", "nie"),
            "pesel_podany": ("Y", "N"),
            "nip_liczba_zmian": ("3", "120"),
        }
        for name, values in cases.items():
            with self.subTest(name=name):
                result = _classify(name, *values)
                self.assertEqual(result.classification, CLASSIFICATION_INTERNAL)
                self.assertEqual(result.detected_type, "")
                self.assertIsNone(result.confidence)

    def test_values_of_other_form_do_not_contradict_name(self) -> None:
        # Drugie review PR #20: takie kolumny to wciąż dane osobowe, nie mogą ominąć etapu IOD.
        cases = {
            "telefon": (TYPE_PHONE, ("+44 20 7946 0958", "+1 212 555 0100")),
            "nip": (TYPE_NIP, ("DE123456789", "FR40303265045")),
            "email": (TYPE_EMAIL, ("j***@example.com", "a***@firma.pl")),
            "pesel": (TYPE_PESEL, ("440514*****", "022708*****")),
        }
        for name, (expected, values) in cases.items():
            with self.subTest(name=name):
                result = _classify(name, *values)
                self.assertEqual(
                    (result.classification, result.detected_type, result.confidence),
                    (CLASSIFICATION_PII, expected, 0.0),
                )

    def test_short_numbers_do_not_contradict_non_numeric_type(self) -> None:
        result = _classify("email", "1", "2")

        self.assertEqual((result.classification, result.detected_type), (CLASSIFICATION_PII, TYPE_EMAIL))

    def test_long_numbers_do_not_contradict_numeric_type(self) -> None:
        # 7 cyfr to już nie "krótka liczba" (np. numer stacjonarny bez kierunkowego).
        result = _classify("telefon", "7946095", "5550100")

        self.assertEqual((result.classification, result.detected_type), (CLASSIFICATION_PII, TYPE_PHONE))

    def test_mixed_flags_and_other_values_do_not_contradict_name(self) -> None:
        result = _classify("email", "true", "j***@example.com")

        self.assertEqual(result.classification, CLASSIFICATION_PII)

    def test_flag_values_without_detector_are_internal(self) -> None:
        result = _classify("nazwisko_zweryfikowane", "tak", "nie")

        self.assertEqual(result.classification, CLASSIFICATION_INTERNAL)

    def test_boolean_column_without_detector_is_internal(self) -> None:
        result = classify_column("nazwisko_zweryfikowane", _values("true", "false"), dtype="boolean")

        self.assertEqual(result.classification, CLASSIFICATION_INTERNAL)

    def test_numeric_column_without_detector_stays_pii(self) -> None:
        # Numer domu to liczba, ale razem z adresem identyfikuje osobę.
        result = classify_column("nr_domu", _values("12", "7"), dtype="integer")

        self.assertEqual((result.classification, result.detected_type), (CLASSIFICATION_PII, "ADDRESS"))

    def test_empty_column_keeps_name_classification(self) -> None:
        self.assertEqual(_classify("email").detected_type, TYPE_EMAIL)

    def test_boolean_sensitive_column_stays_sensitive(self) -> None:
        # "choroba: tak/nie" to wciąż dane o zdrowiu.
        result = classify_column("choroba_przewlekla", _values("true", "false"), dtype="boolean")

        self.assertEqual(result.classification, CLASSIFICATION_SENSITIVE)

    def test_dtype_boolean_constant_matches_profiling(self) -> None:
        self.assertEqual(DTYPE_BOOLEAN, PROFILING_DTYPE_BOOLEAN)


class SensitivePriorityTests(SimpleTestCase):
    def test_sensitive_name_wins_over_personal_values(self) -> None:
        result = _classify("choroba", *VALID_PESELS)

        self.assertEqual(result.classification, CLASSIFICATION_SENSITIVE)


class DefaultClassificationTests(SimpleTestCase):
    def test_unknown_column_is_internal_not_public(self) -> None:
        result = _classify("kwota_kredytu", "4500,50", "1200")

        self.assertEqual(result.classification, CLASSIFICATION_INTERNAL)
        self.assertEqual(result.detected_type, "")
        self.assertIsNone(result.confidence)

    def test_empty_column_is_internal(self) -> None:
        self.assertEqual(_classify("kolumna_a").classification, CLASSIFICATION_INTERNAL)

    def test_classifications_exist_in_model_choices(self) -> None:
        choices = set(DatasetColumn.Classification.values)
        for value in (CLASSIFICATION_INTERNAL, CLASSIFICATION_PII, CLASSIFICATION_SENSITIVE):
            with self.subTest(value=value):
                self.assertIn(value, choices)


class DictionaryFileTests(SimpleTestCase):
    def test_repo_dictionary_loads_and_types_fit_model_field(self) -> None:
        dictionaries = load_dictionaries()
        max_length = DatasetColumn._meta.get_field("detected_type").max_length

        self.assertTrue(dictionaries.sensitive)
        self.assertTrue(dictionaries.pii)
        for entry in dictionaries.sensitive + dictionaries.pii:
            with self.subTest(entry=entry):
                self.assertLessEqual(len(entry.category), max_length)

    def test_whole_name_entry_cannot_be_prefix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "slownik.json"
            data = {"sensitive": {"HEALTH": ["=health*"]}, "pii": {"PESEL": ["pesel"]}}
            path.write_text(json.dumps(data), encoding="utf-8")

            with self.assertRaisesMessage(ValueError, "=health*"):
                load_dictionaries.__wrapped__(path)

    def test_ignore_section_must_be_list(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "slownik.json"
            data = {"sensitive": {"HEALTH": ["zdrowie"]}, "pii": {"PESEL": ["pesel"]}, "ignore": "url"}
            path.write_text(json.dumps(data), encoding="utf-8")

            with self.assertRaisesMessage(ValueError, "ignore"):
                load_dictionaries.__wrapped__(path)

    def test_dictionary_without_section_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "slownik.json"
            path.write_text(json.dumps({"pii": {"PESEL": ["pesel"]}}), encoding="utf-8")

            with self.assertRaisesMessage(ValueError, "sensitive"):
                load_dictionaries.__wrapped__(path)


class ProfileCsvClassificationTests(SimpleTestCase):
    """Klasyfikacja w profilu CSV: wynik zawiera tylko metadane, nigdy wartości."""

    CSV = (
        "id;nazwisko;pesel;nip;email;telefon;stan_zdrowia;kwota\n"
        "1;Kowalski;44051401359;7877893282;jan.kowalski@example.com;600100200;dobry;4500,50\n"
        "2;Nowak;02270803624;792-174-21-83;anna.nowak@example.com;+48 601 200 300;;1200\n"
    )

    def test_profile_contains_classification_per_column(self) -> None:
        profile = profile_csv(io.BytesIO(self.CSV.encode("utf-8")))

        self.assertEqual(
            [(c.name, c.classification, c.detected_type) for c in profile.columns],
            [
                ("id", CLASSIFICATION_INTERNAL, ""),
                ("nazwisko", CLASSIFICATION_PII, "LAST_NAME"),
                ("pesel", CLASSIFICATION_PII, TYPE_PESEL),
                ("nip", CLASSIFICATION_PII, TYPE_NIP),
                ("email", CLASSIFICATION_PII, TYPE_EMAIL),
                ("telefon", CLASSIFICATION_PII, TYPE_PHONE),
                ("stan_zdrowia", CLASSIFICATION_SENSITIVE, "HEALTH"),
                ("kwota", CLASSIFICATION_INTERNAL, ""),
            ],
        )

    def test_profile_does_not_contain_file_values(self) -> None:
        profile = profile_csv(io.BytesIO(self.CSV.encode("utf-8")))
        dumped = repr(profile)

        for secret in ("Kowalski", "44051401359", "7877893282", "jan.kowalski@example.com", "600100200", "dobry"):
            with self.subTest(secret=secret):
                self.assertNotIn(secret, dumped)

    def test_100k_rows_with_classification_well_under_nfr3_limit(self) -> None:
        rows = 100_000
        pesels = (VALID_PESELS * (rows // len(VALID_PESELS) + 1))[:rows]
        lines = ["id,pesel,email,telefon,kwota,opis"] + [
            f"{i},{pesels[i]},user{i}@example.com,+48 600 {i % 1000:03d} 200,{i}.50,tekst {i}"
            for i in range(rows)
        ]
        data = ("\n".join(lines) + "\n").encode("utf-8")

        started = time.perf_counter()
        profile = profile_csv(io.BytesIO(data))
        elapsed = time.perf_counter() - started

        self.assertEqual(profile.row_count, rows)
        self.assertEqual(
            [c.detected_type for c in profile.columns], ["", TYPE_PESEL, TYPE_EMAIL, TYPE_PHONE, "", ""]
        )
        self.assertLess(elapsed, 15)  # NFR-3: ocena do 100 000 wierszy w mniej niż 15 s
