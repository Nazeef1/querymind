"""Identifier rules shared by the generator, the hub, the lookup lane and privacy mode.

``norm_msisdn`` and ``norm_ic`` mirror the SQL functions of the same name installed in the hub, so
Python and SQL agree on what "the same number" means.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

# ------------------------------------------------------------------------------- normalization


def norm_msisdn(raw: str | None) -> str | None:
    """Any Malaysian mobile number format -> E.164 (``+60123456789``)."""
    if raw is None:
        return None
    d = re.sub(r"\D", "", raw)
    if not d:
        return None
    if d.startswith("60"):
        return "+" + d
    if d.startswith("0"):
        return "+6" + d
    if d.startswith("1"):
        return "+60" + d
    return "+" + d


def norm_ic(raw: str | None) -> str | None:
    """IC or passport number -> upper-case letters and digits only (``850312145671``)."""
    if raw is None:
        return None
    s = re.sub(r"[^0-9A-Za-z]", "", raw).upper()
    return s or None


# The four ways the source systems write the same number (input: E.164 digits without '+').
def msisdn_crm(d: str) -> str:
    return "+" + d


def msisdn_billing(d: str) -> str:
    return "0" + d[2:]


def msisdn_network(d: str) -> str:
    return d


def msisdn_porting(d: str) -> str:
    rest = d[2:]
    prefix, sub = rest[:2], rest[2:]
    split = 4 if len(sub) == 8 else 3
    return f"+60 {prefix}-{sub[:split]} {sub[split:]}"


def is_valid_msisdn(e164: str | None) -> bool:
    if not e164 or not e164.startswith("+601"):
        return False
    d = e164[1:]
    if not d.isdigit() or d[3] in "05":  # 010 and 015 are not used for mobiles here
        return False
    return len(d) == (12 if d.startswith("6011") else 11)


# MyKad place-of-birth codes per state (real code ranges; the people are not).
STATE_PB_CODES: dict[str, list[str]] = {
    "Johor": ["01", "21", "22", "23", "24"],
    "Kedah": ["02", "25", "26", "27"],
    "Kelantan": ["03", "28", "29"],
    "Melaka": ["04", "30"],
    "Negeri Sembilan": ["05", "31", "59"],
    "Pahang": ["06", "32", "33"],
    "Pulau Pinang": ["07", "34", "35"],
    "Perak": ["08", "36", "37", "38", "39"],
    "Perlis": ["09", "40"],
    "Selangor": ["10", "41", "42", "43", "44"],
    "Terengganu": ["11", "45", "46"],
    "Sabah": ["12", "47", "48", "49"],
    "Sarawak": ["13", "50", "51", "52", "53"],
    "WP Kuala Lumpur": ["14", "54", "55", "56", "57"],
    "WP Labuan": ["15", "58"],
    "WP Putrajaya": ["16"],
}
PB_CODES = {c for codes in STATE_PB_CODES.values() for c in codes}


def is_valid_mykad(digits: str) -> bool:
    if len(digits) != 12 or not digits.isdigit():
        return False
    yy, mm, dd = int(digits[:2]), int(digits[2:4]), int(digits[4:6])
    try:
        date(1900 + yy, mm, dd)
    except ValueError:
        return False
    return digits[6:8] in PB_CODES


def luhn_digit(partial: str) -> str:
    total = 0
    for i, ch in enumerate(reversed(partial)):
        n = int(ch)
        if i % 2 == 0:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return str((10 - total % 10) % 10)


# ------------------------------------------------------------------------------------ masking


def mask_ic(value: str | None) -> str | None:
    if not value:
        return value
    d = norm_ic(value) or ""
    if len(d) == 12 and d.isdigit():
        return f"{d[:6]}-**-****"
    return d[:1] + "*" * max(len(d) - 3, 1) + d[-2:]


def mask_msisdn(value: str | None) -> str | None:
    e = norm_msisdn(value)
    if not e or len(e) < 8:
        return value
    return f"{e[:5]}-***-{e[-4:]}"


def mask_email(value: str | None) -> str | None:
    if not value or "@" not in value:
        return value
    user, domain = value.split("@", 1)
    return f"{user[:1]}***@{domain}"


def mask_name(value: str | None) -> str | None:
    if not value:
        return value
    words = value.split()
    return " ".join([words[0], *(w[0] + "." for w in words[1:])])


def mask_generic(value) -> str | None:
    if value is None:
        return None
    s = str(value)
    if len(s) <= 4:
        return "****"
    return "*" * (len(s) - 4) + s[-4:]


# ---------------------------------------------------------------------------------- detection

ID_TYPES = ("ic", "msisdn", "account", "iccid", "imsi", "imei", "legacy_id", "port_ref", "email")


@dataclass(frozen=True)
class Identifier:
    type: str  # one of ID_TYPES
    value: str  # normalized
    raw: str  # as written
    start: int = 0
    end: int = 0


_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("email", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    ("account", re.compile(r"\bACC\d{8}\b", re.I)),
    ("port_ref", re.compile(r"\bMNP-\d{6}-\d{5}\b", re.I)),
    ("legacy_id", re.compile(r"\bSUB\d{9}\b", re.I)),
    ("iccid", re.compile(r"(?<!\d)89\d{17,18}(?!\d)")),
    ("imsi", re.compile(r"(?<!\d)502\d{12}(?!\d)")),
    ("ic", re.compile(r"(?<!\d)\d{6}-\d{2}-\d{4}(?!\d)")),
    ("msisdn", re.compile(r"(?<![\w+])(?:\+?60[\s-]?|0)?1\d(?:[\s-]?\d){7,8}(?!\d)")),
    ("ic", re.compile(r"(?<!\d)\d{12}(?!\d)")),
    ("ic", re.compile(r"\b[A-Z]\d{8}\b")),  # passport
    ("imei", re.compile(r"(?<!\d)\d{15}(?!\d)")),
]


def _normalize(id_type: str, raw: str) -> str | None:
    if id_type == "msisdn":
        e = norm_msisdn(raw)
        return e if is_valid_msisdn(e) else None
    if id_type == "ic":
        v = norm_ic(raw)
        if v and v.isdigit() and not is_valid_mykad(v):
            return None
        return v
    if id_type in ("account", "legacy_id", "port_ref"):
        return raw.upper()
    if id_type == "email":
        return raw.lower()
    return raw


def find_identifiers(text: str) -> list[Identifier]:
    """Every identifier in free text, earliest match first; overlapping matches are dropped."""
    taken: list[tuple[int, int]] = []
    found: list[Identifier] = []
    for id_type, pattern in _PATTERNS:
        for m in pattern.finditer(text):
            s, e = m.span()
            if any(s < te and ts < e for ts, te in taken):
                continue
            value = _normalize(id_type, m.group(0))
            if value is None:
                continue
            taken.append((s, e))
            found.append(Identifier(id_type, value, m.group(0), s, e))
    found.sort(key=lambda i: i.start)
    return found


def classify(raw: str) -> list[Identifier]:
    """Possible readings of a single identifier typed into the lookup box.

    A 12-digit number starting with 601 can be an IC (born 1960) or a number written as
    60-1X-...; both readings are returned and the caller checks which one exists.
    """
    s = raw.strip()
    out: list[Identifier] = []
    compact = re.sub(r"[\s-]", "", s)
    for id_type, pattern in _PATTERNS:
        target = next((t for t in (s, compact) if pattern.fullmatch(t)), None)
        if target is None:
            continue
        value = _normalize(id_type, target)
        if value and all(not (o.type == id_type and o.value == value) for o in out):
            out.append(Identifier(id_type, value, s))
    if compact.isdigit() and len(compact) == 12 and compact.startswith("601"):
        for id_type in ("msisdn", "ic"):
            value = _normalize(id_type, compact)
            if value and all(o.type != id_type for o in out):
                out.append(Identifier(id_type, value, s))
    if compact.isdigit() and 5 <= len(compact) <= 7 and not out:
        out.append(Identifier("crm_customer_id", str(int(compact)), s))
    return out


PERSONAL_ID_TYPES = ("ic", "msisdn", "iccid", "imsi", "imei", "legacy_id", "email")


def mask_text(text: str | None) -> str | None:
    """Mask every personal identifier found in free text (answers, SQL, notes)."""
    if not text:
        return text
    out = text
    for ident in sorted(find_identifiers(text), key=lambda i: i.start, reverse=True):
        if ident.type not in PERSONAL_ID_TYPES:
            continue
        if ident.type == "ic":
            masked = mask_ic(ident.value)
        elif ident.type == "msisdn":
            masked = mask_msisdn(ident.value)
        elif ident.type == "email":
            masked = mask_email(ident.value)
        else:
            masked = mask_generic(ident.value)
        out = out[: ident.start] + masked + out[ident.end :]
    return out
