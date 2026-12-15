"""Pure validation helpers: phone and vehicle numbers, dates, required fields, and
detection of data the agent must never store (Aadhaar, OTP, card numbers, ...)."""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

SERVICES = ("ll", "dl", "rc_transfer", "duplicate_rc", "hypothecation_removal", "rc_address_change",
            "challan", "insurance", "other")
LANGUAGES = ("te", "hi", "en")

SERVICE_LABELS = {
    "ll": "Learner licence",
    "dl": "Driving licence",
    "rc_transfer": "RC transfer",
    "duplicate_rc": "Duplicate RC",
    "hypothecation_removal": "Loan removal on RC",
    "rc_address_change": "RC address change",
    "challan": "Challan",
    "insurance": "Insurance",
    "other": "Other",
}
RC_SERVICES = {"rc_transfer", "duplicate_rc", "hypothecation_removal", "rc_address_change"}
LICENCE_SERVICES = {"ll", "dl"}
CARD_SERVICES = RC_SERVICES | LICENCE_SERVICES

# Required fields per service (doc 03). A tuple inside the list means "any one of these".
REQUIRED_FIELDS: dict[str, list] = {
    "ll": ["full_name", "date_of_birth", "vehicle_class", "rto_office_or_area", "preferred_dates"],
    "dl": ["full_name", "ll_application_number", "date_of_birth", "vehicle_class", "preferred_dates"],
    "rc_transfer": ["vehicle_number", "seller_name", "buyer_name", "buyer_phone", "vehicle_type", "rto_office"],
    "duplicate_rc": ["vehicle_number", "owner_name", "what_is_needed"],
    "hypothecation_removal": ["vehicle_number", "owner_name", "what_is_needed"],
    "rc_address_change": ["vehicle_number", "owner_name", "what_is_needed"],
    "challan": [("vehicle_number", "challan_number")],
    "insurance": ["vehicle_number", "vehicle_type", "new_or_renewal"],
    "other": ["message"],
}

FIELD_LABELS = {
    "full_name": "full name",
    "date_of_birth": "date of birth",
    "rto_office_or_area": "RTO office or area",
    "rto_office": "RTO office",
    "vehicle_class": "vehicle class (two-wheeler, four-wheeler or both)",
    "preferred_dates": "preferred dates",
    "ll_application_number": "learner licence application number",
    "ll_number": "learner licence number",
    "vehicle_number": "vehicle number",
    "challan_number": "challan number",
    "seller_name": "seller's name",
    "buyer_name": "buyer's name",
    "buyer_phone": "buyer's phone number",
    "vehicle_type": "vehicle type",
    "message": "message",
    "owner_name": "vehicle owner's name",
    "what_is_needed": "what is needed",
    "new_or_renewal": "new policy or renewal",
}

# Fields that hold official reference numbers (not personal secrets).
IDENTIFIER_FIELDS = {
    "vehicle_number", "challan_number", "application_number", "ll_application_number",
    "ll_number", "dl_number", "chassis_number", "engine_number",
}

# The agent may never set these through fields; only the owner via the dashboard.
PROTECTED_KEYS = {"stage", "slot_datetime", "slot_office", "challan_amount_inr", "tracking_number", "urgent"}

_LANGUAGE_WORDS = {"telugu": "te", "hindi": "hi", "english": "en", "hinglish": "hi"}


def normalize_language(raw: Any) -> str | None:
    """'te-IN' / 'Telugu' / 'hi' -> 'te' / 'hi' / 'en'; None if unknown."""
    if not raw:
        return None
    s = str(raw).strip().lower()
    if s in _LANGUAGE_WORDS:
        return _LANGUAGE_WORDS[s]
    code = re.split(r"[-_]", s)[0]
    return code if code in LANGUAGES else None


# ---------------------------------------------------------------- digits

_DIGIT_MAP: dict[int, str] = {}
for _i in range(10):
    _DIGIT_MAP[0x0966 + _i] = str(_i)  # Devanagari ०-९
    _DIGIT_MAP[0x0C66 + _i] = str(_i)  # Telugu ౦-౯
    _DIGIT_MAP[0xFF10 + _i] = str(_i)  # full-width ０-９


def normalize_digits(text: str) -> str:
    return str(text).translate(_DIGIT_MAP)


# ---------------------------------------------------------------- phone

def normalize_phone(raw: Any) -> str | None:
    """Return E.164 (+91XXXXXXXXXX for Indian mobiles) or None if not a phone number."""
    if raw in (None, ""):
        return None
    s = normalize_digits(str(raw)).strip()
    digits = re.sub(r"\D", "", s)
    if s.startswith("+"):
        if digits.startswith("91"):
            return "+" + digits if len(digits) == 12 and digits[2] in "6789" else None
        return "+" + digits if 8 <= len(digits) <= 15 else None
    if len(digits) == 10 and digits[0] in "6789":
        return "+91" + digits
    if len(digits) == 11 and digits[0] == "0" and digits[1] in "6789":
        return "+91" + digits[1:]
    if len(digits) == 12 and digits.startswith("91") and digits[2] in "6789":
        return "+" + digits
    if len(digits) == 13 and digits.startswith("091") and digits[3] in "6789":
        return "+" + digits[1:]
    return None


def mask_phone(phone: str | None) -> str:
    """'+919876543552' -> '98xxx xx552' (doc 02: masked in logs and on screen)."""
    if not phone:
        return "-"
    digits = re.sub(r"\D", "", phone)
    local = digits[2:] if phone.startswith("+91") and len(digits) == 12 else digits
    if len(local) < 6:
        return "xxx"
    return f"{local[:2]}xxx xx{local[-3:]}"


# ---------------------------------------------------------------- vehicle number

_VEHICLE_RE = re.compile(r"^[A-Z]{2}\d{1,2}[A-Z]{0,3}\d{1,4}$")
_BH_RE = re.compile(r"^\d{2}BH\d{4}[A-Z]{1,2}$")  # Bharat series, e.g. 22BH1234AB


def normalize_vehicle_number(raw: Any) -> str | None:
    if raw in (None, ""):
        return None
    s = normalize_digits(str(raw)).upper()
    s = re.sub(r"[\s\-./]", "", s)
    if _VEHICLE_RE.match(s) or _BH_RE.match(s):
        return s
    return None


_SPOKEN = {str(i): w for i, w in enumerate("zero one two three four five six seven eight nine".split())}


def speak_identifier(value: str) -> str:
    """'AP09XY1234' -> 'A P, zero nine, X Y, one two three four' (for read-back)."""
    groups = re.findall(r"[A-Z]+|\d+|[^A-Z\d]+", value.upper(), flags=re.ASCII)
    out = []
    for g in groups:
        if g.isdigit():
            out.append(" ".join(_SPOKEN[c] for c in g))
        elif g.isalpha():
            out.append(" ".join(g))
    return ", ".join(out)


# ---------------------------------------------------------------- sensitive data

_VD = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5], [2, 3, 4, 0, 1, 7, 8, 9, 5, 6],
    [3, 4, 0, 1, 2, 8, 9, 5, 6, 7], [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
    [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3], [8, 7, 6, 5, 9, 3, 2, 1, 0, 4],
    [9, 8, 7, 6, 5, 4, 3, 2, 1, 0],
]
_VP = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4], [5, 8, 0, 3, 7, 9, 6, 1, 4, 2],
    [8, 9, 1, 6, 0, 4, 3, 5, 2, 7], [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
    [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8],
]
_VINV = [0, 4, 3, 2, 1, 5, 6, 7, 8, 9]


def verhoeff_valid(num: str) -> bool:
    c = 0
    for i, ch in enumerate(reversed(num)):
        c = _VD[c][_VP[i % 8][int(ch)]]
    return c == 0


def verhoeff_check_digit(num: str) -> str:
    c = 0
    for i, ch in enumerate(reversed(num)):
        c = _VD[c][_VP[(i + 1) % 8][int(ch)]]
    return str(_VINV[c])


def luhn_valid(num: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(num)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


_SENSITIVE_KEY_TOKENS = {
    "aadhaar", "aadhar", "adhaar", "adhar", "uid", "otp", "password", "passwd", "pwd", "pin", "mpin",
    "cvv", "upi", "card", "bank", "ifsc", "account", "pan",
}
_AADHAAR_RE = re.compile(r"(?<![\d+])(\d{4})[ -]?(\d{4})[ -]?(\d{4})(?![ -]?\d)")
_CARD_RE = re.compile(r"(?<![\d+])(?:\d{13,19}|\d{4}(?:[ -]\d{4}){2,3}(?:[ -]\d{1,3})?)(?![ -]?\d)")
_OTP_WORD_RE = re.compile(r"\bo\.?t\.?p\b", re.I)
_SHORT_CODE_RE = re.compile(r"(?<!\d)\d{4,6}(?!\d)")
_UPI_RE = re.compile(r"\bupi\b|@(?:ok\w+|ybl|ibl|axl|apl|paytm|upi)\b", re.I)
_SENSITIVE_WORD_RE = re.compile(r"\b(?:aadhaa?r|adhaa?r|cvv|password)\b", re.I)
_PAN_RE = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")


def sensitive_kind_in_key(key: str) -> str | None:
    tokens = re.split(r"[^a-z]+", key.lower())
    for t in tokens:
        if t in _SENSITIVE_KEY_TOKENS:
            return t
    return None


def find_sensitive(text: str, identifier: bool = False) -> str | None:
    """Return the kind of sensitive data found in `text` ("aadhaar", "otp", "card", "upi", ...) or None.

    For identifier fields (vehicle/application/challan numbers) only a checksum-valid Aadhaar
    number counts, so official reference numbers are not rejected by mistake."""
    s = normalize_digits(text)
    if not identifier and re.search(r"(?<!\d)(?:\d[ .\-]){11,}\d(?!\d)", s):
        return "aadhaar"
    for m in _CARD_RE.finditer(s):
        digits = re.sub(r"\D", "", m.group(0))
        if not identifier and luhn_valid(digits) and len(digits) != 12:
            return "card"
    for m in _AADHAAR_RE.finditer(s):
        digits = "".join(m.groups())
        if re.fullmatch(r"91[6-9]\d{9}", digits):  # phone number with country code
            continue
        if identifier:
            if digits[0] in "23456789" and verhoeff_valid(digits):
                return "aadhaar"
        else:
            return "aadhaar"
    if _OTP_WORD_RE.search(s) and _SHORT_CODE_RE.search(s):
        return "otp"
    if _PAN_RE.search(s.upper()) and not identifier:
        return "pan"
    if not identifier and _UPI_RE.search(s):
        return "upi"
    if not identifier and _SENSITIVE_WORD_RE.search(s):
        return "sensitive_word"
    return None


def scan_fields_for_sensitive(fields: dict) -> list[tuple[str, str]]:
    """Return [(field, kind)] for every field that looks like it holds forbidden data."""
    problems: list[tuple[str, str]] = []

    def walk(key: str, value: Any, identifier: bool):
        if isinstance(value, dict):
            for k, v in value.items():
                kind = sensitive_kind_in_key(str(k))
                if kind:
                    problems.append((f"{key}.{k}" if key else str(k), kind))
                else:
                    walk(f"{key}.{k}" if key else str(k), v, str(k) in IDENTIFIER_FIELDS)
        elif isinstance(value, (list, tuple)):
            for v in value:
                walk(key, v, identifier)
        elif value is not None:
            if key.endswith("phone") and normalize_phone(value):
                return
            kind = find_sensitive(str(value), identifier=identifier)
            if kind:
                problems.append((key, kind))

    walk("", fields, False)
    return problems


def strip_sensitive(fields: dict) -> tuple[dict, list[str]]:
    """Remove every top-level field that holds (or contains) forbidden data.
    Returns (clean_fields, removed_field_names). Values are never logged."""
    bad_keys = {p[0].split(".")[0] for p in scan_fields_for_sensitive(fields)}
    clean = {k: v for k, v in fields.items() if k not in bad_keys}
    return clean, sorted(bad_keys)


# ---------------------------------------------------------------- redaction (free text we store)

REMOVED = "[removed]"
_LONG_DIGITS_RE = re.compile(r"(?<![\d+])\d(?:[ .\-]{0,2}\d){11,18}(?!\d)")
_PAN_ANY_RE = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b", re.I)
_UPI_ID_RE = re.compile(r"[\w.\-]+@(?:ok\w+|ybl|ibl|axl|apl|paytm|upi)\b", re.I)
_OTP_ANY_RE = re.compile(r"\bo\.?t\.?p\b|ఓటీపీ|ओटीपी", re.I)
_CODE_RE = re.compile(r"(?<!\d)\d(?:[ \-]?\d){3,7}(?!\d)")
_ID_KEY_RE = re.compile(r"(id|sid|url|phone|number|from|to|caller|_at|time|stamp|recording)$", re.I)


def mentions_otp(text: Any) -> bool:
    return bool(_OTP_ANY_RE.search(str(text)))


def redact_sensitive(text: str | None, otp_context: bool = False) -> str | None:
    """Mask Aadhaar / card / PAN / UPI values, and short codes on lines about an OTP."""
    if not text:
        return text

    def digits(m):
        d = re.sub(r"\D", "", m.group(0))
        return m.group(0) if re.fullmatch(r"91[6-9]\d{9}", d) else REMOVED

    lines = []
    for line in normalize_digits(text).split("\n"):
        out = _LONG_DIGITS_RE.sub(digits, line)
        out = _UPI_ID_RE.sub(REMOVED, _PAN_ANY_RE.sub(REMOVED, out))
        if otp_context or mentions_otp(line):
            out = _CODE_RE.sub(REMOVED, out)
        lines.append(out)
    result = "\n".join(lines)
    return text if result == normalize_digits(text) else result


def redact_payload(value: Any, key: str = "", otp_context: bool = False) -> Any:
    """redact_sensitive over a whole webhook payload; ids, phones, URLs and times are kept."""
    if isinstance(value, dict):
        return {k: REMOVED if sensitive_kind_in_key(str(k)) else redact_payload(v, str(k), otp_context)
                for k, v in value.items()}
    if isinstance(value, list):
        return [redact_payload(v, key, i > 0 and mentions_otp(value[i - 1])) for i, v in enumerate(value)]
    if _ID_KEY_RE.search(key):
        return value
    if isinstance(value, str):
        return redact_sensitive(value, otp_context)
    if isinstance(value, int) and 12 <= len(str(abs(value))) <= 19:
        return REMOVED
    return value


# ---------------------------------------------------------------- dates

def parse_date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    if not value:
        return None
    s = normalize_digits(str(value)).strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


_VEHICLE_CLASS = {
    "two_wheeler": {"two_wheeler", "2_wheeler", "2w", "twowheeler", "bike", "scooter", "motorcycle", "mcwg"},
    "four_wheeler": {"four_wheeler", "4_wheeler", "4w", "fourwheeler", "car", "lmv"},
    "both": {"both", "two_and_four_wheeler", "2w_4w", "2w_and_4w"},
}


def normalize_vehicle_class(raw: Any) -> str | None:
    if not raw:
        return None
    s = re.sub(r"[\s\-]+", "_", str(raw).strip().lower())
    for canon, names in _VEHICLE_CLASS.items():
        if s in names:
            return canon
    return None


def _present(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict)):
        return len(value) > 0
    return True


def validate_request_fields(service: str, fields: dict, today: date) -> tuple[dict, list[str], list[dict]]:
    """Clean and check fields for a new request.

    Returns (clean_fields, missing_fields, errors). `errors` items are {"field", "message"}
    with a short sentence the agent can use to ask again."""
    clean: dict[str, Any] = {}
    errors: list[dict] = []
    for k, v in (fields or {}).items():
        key = str(k).strip()
        if not key or key in PROTECTED_KEYS:
            continue
        clean[key] = v.strip() if isinstance(v, str) else v

    for key in ("vehicle_number",):
        if _present(clean.get(key)):
            norm = normalize_vehicle_number(clean[key])
            if norm:
                clean[key] = norm
            else:
                errors.append({"field": key, "message": "The vehicle number does not look right. Please ask the customer to say it again, letter by letter."})

    for key in [k for k in clean if k.endswith("phone")]:
        if _present(clean.get(key)):
            norm = normalize_phone(clean[key])
            if norm:
                clean[key] = norm
            else:
                errors.append({"field": key, "message": f"The {FIELD_LABELS.get(key, key)} does not look like a valid mobile number. Please ask again."})

    if _present(clean.get("vehicle_class")):
        vc = normalize_vehicle_class(clean["vehicle_class"])
        if vc:
            clean["vehicle_class"] = vc
        else:
            errors.append({"field": "vehicle_class", "message": "Please ask if it is for a two-wheeler, a four-wheeler, or both."})

    if _present(clean.get("date_of_birth")):
        dob = parse_date(clean["date_of_birth"])
        if dob is None or dob >= today:
            errors.append({"field": "date_of_birth", "message": "Please confirm the date of birth with day, month and year."})
        else:
            clean["date_of_birth"] = dob.isoformat()

    if _present(clean.get("ll_issue_date")):
        d = parse_date(clean["ll_issue_date"])
        if d is None or d > today:
            errors.append({"field": "ll_issue_date", "message": "Please confirm the date the learner licence was issued."})
        else:
            clean["ll_issue_date"] = d.isoformat()

    if _present(clean.get("preferred_dates")):
        items = clean["preferred_dates"] if isinstance(clean["preferred_dates"], list) else [clean["preferred_dates"]]
        out = []
        for item in items:
            d = parse_date(item)
            if d is not None:
                if d <= today:
                    errors.append({"field": "preferred_dates", "message": "The preferred date must be a future date. Please ask for another date."})
                    break
                out.append(d.isoformat())
            else:
                out.append(str(item))  # free text such as "any weekday next week"
        clean["preferred_dates"] = out

    missing: list[str] = []
    for req in REQUIRED_FIELDS.get(service, []):
        if isinstance(req, tuple):
            if not any(_present(clean.get(k)) for k in req):
                missing.append("_or_".join(req))
        elif not _present(clean.get(req)):
            missing.append(req)
    return clean, missing, errors


def describe_missing(missing: list[str]) -> str:
    parts = []
    for m in missing:
        if "_or_" in m:
            parts.append(" or ".join(FIELD_LABELS.get(x, x) for x in m.split("_or_")))
        else:
            parts.append(FIELD_LABELS.get(m, m.replace("_", " ")))
    return ", ".join(parts)
