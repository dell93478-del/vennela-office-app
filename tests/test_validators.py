from datetime import date

from app.domain.validators import (
    find_sensitive, mask_phone, normalize_language, normalize_phone, normalize_vehicle_number,
    scan_fields_for_sensitive, speak_identifier, strip_sensitive, validate_request_fields, verhoeff_check_digit,
)

TODAY = date(2026, 11, 28)


def test_vehicle_number_normalised():
    assert normalize_vehicle_number("ts 07 ek 4521") == "TS07EK4521"
    assert normalize_vehicle_number("TG-09-E-5") == "TG09E5"
    assert normalize_vehicle_number("AP ०९ XY १२३४") == "AP09XY1234"
    assert normalize_vehicle_number("TS ౦౯ EA ౧౨౩౪") == "TS09EA1234"
    assert normalize_vehicle_number("22 BH 1234 AB") == "22BH1234AB"
    assert normalize_vehicle_number("hello") is None


def test_speak_identifier():
    assert speak_identifier("AP09XY1234") == "A P, zero nine, X Y, one two three four"


def test_phone_normalisation_and_masking():
    assert normalize_phone("98765 43552") == "+919876543552"
    assert normalize_phone("+91 98765-43552") == "+919876543552"
    assert normalize_phone("12345") is None
    assert mask_phone("+919876543552") == "98xxx xx552"


def test_language_codes():
    assert normalize_language("te-IN") == "te" and normalize_language("Hindi") == "hi"
    assert normalize_language("ta") is None


def _aadhaar_like() -> str:
    base = "23456789012"
    return base + verhoeff_check_digit(base)


def test_sensitive_values_detected():
    assert find_sensitive("my aadhaar is 2345 6789 0123") == "aadhaar"
    assert find_sensitive("the OTP is 482913") == "otp"
    assert find_sensitive("4111 1111 1111 1111") == "card"
    assert find_sensitive("pay to ravi@okhdfcbank") == "upi"
    assert find_sensitive("pan ABCDE1234F") == "pan"
    assert find_sensitive("call me on +91 98765 43210") is None


def test_identifier_fields_only_reject_checksum_valid_aadhaar():
    valid = _aadhaar_like()
    assert find_sensitive(valid, identifier=True) == "aadhaar"
    invalid = valid[:-1] + str((int(valid[-1]) + 1) % 10)
    assert find_sensitive(invalid, identifier=True) is None


def test_strip_sensitive_removes_only_bad_fields():
    clean, removed = strip_sensitive({"full_name": "Ravi", "aadhaar_number": "x", "notes": "otp 1234", "pan": "ABCDE1234F"})
    assert clean == {"full_name": "Ravi"} and removed == ["aadhaar_number", "notes", "pan"]
    assert scan_fields_for_sensitive({"buyer_phone": "919876543210", "vehicle_number": "AP09XY1234"}) == []


def test_required_fields_per_service():
    _, missing, _ = validate_request_fields("dl", {"full_name": "A", "ll_number": "X"}, TODAY)
    assert "ll_application_number" in missing  # doc 03: DL needs the LL application number
    _, missing, _ = validate_request_fields("insurance", {"vehicle_number": "TS07EK4521"}, TODAY)
    assert missing == ["vehicle_type", "new_or_renewal"]
    _, missing, _ = validate_request_fields("challan", {"challan_number": "X1"}, TODAY)
    assert missing == []


def test_dates_checked():
    clean, missing, errors = validate_request_fields("ll", {
        "full_name": "Ravi", "date_of_birth": "15/06/2004", "vehicle_class": "Two-Wheeler",
        "preferred_dates": ["2026-12-05", "any weekday"]}, TODAY)
    assert errors == [] and missing == ["rto_office_or_area"]
    assert clean["date_of_birth"] == "2004-06-15" and clean["vehicle_class"] == "two_wheeler"
    _, _, errors = validate_request_fields("ll", {"preferred_dates": "2026-11-01", "date_of_birth": "2030-01-01"}, TODAY)
    assert {e["field"] for e in errors} == {"preferred_dates", "date_of_birth"}
