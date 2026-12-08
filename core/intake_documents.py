"""Read the identity fields a DMV intake must take from a license and a title."""

import re


def normalize_gender(value):
    token = (value or "").strip().upper()
    if token.startswith("1") or token.startswith("M"):
        return "male"
    if token.startswith("2") or token.startswith("F"):
        return "female"
    if token[:1] in {"3", "9", "X", "O"}:
        return "other"
    return ""


def _iso_date(value):
    parts = (value or "").split("/")
    if len(parts) != 3:
        return ""
    month, day, year = parts
    if not (month.isdigit() and day.isdigit() and year.isdigit()):
        return ""
    if not (1 <= int(month) <= 12 and 1 <= int(day) <= 31 and len(year) == 4):
        return ""
    return f"{year}-{month}-{day}"


def apply_license_identity(data, text):
    """Fill name, date of birth, and gender from license text without wiping a better read."""
    found = dict(data or {})
    raw = text or ""

    if not found.get("gender"):
        match = re.search(r"\bSEX\b[:\s/|]*([MFX129])\b", raw, re.I)
        if not match:
            match = re.search(r"\b(MALE|FEMALE)\b", raw, re.I)
        if match:
            gender = normalize_gender(match.group(1))
            if gender:
                found["gender"] = gender

    labeled_dob = re.search(
        r"\b(?:DOB|DATE OF BIRTH|BIRTH DATE)\b[^\d]{0,16}(\d{2}/\d{2}/\d{4})",
        raw,
        re.I,
    )
    if labeled_dob:
        iso = _iso_date(labeled_dob.group(1))
        if iso:
            found["dob"] = iso
    elif not found.get("dob"):
        any_date = re.search(r"(\d{2}/\d{2}/\d{4})", raw)
        if any_date:
            iso = _iso_date(any_date.group(1))
            if iso:
                found["dob"] = iso

    if not found.get("last_name"):
        last = re.search(r"\b(?:LAST\s*NAME|LN)\b[:\s]+([A-Z][A-Z' \-]{1,40})", raw, re.I)
        if last:
            found["last_name"] = last.group(1).strip().title()
    if not found.get("first_name"):
        first = re.search(
            r"\b(?:FIRST\s*NAME|FN|GIVEN\s*NAME)\b[:\s]+([A-Z][A-Z' \-]{1,40})",
            raw,
            re.I,
        )
        if first:
            parts = first.group(1).strip().split()
            found["first_name"] = parts[0].title()
            if len(parts) > 1 and not found.get("middle_name"):
                found["middle_name"] = " ".join(part.title() for part in parts[1:])
    return found


def extract_title_vin(raw):
    """Return a 17-character VIN from title text, including a VIN printed with spaces."""
    text = (raw or "").upper()
    labeled = re.search(r"\bVIN\b[^A-Z0-9]{0,12}([A-Z0-9 \-]{17,28})", text)
    candidates = []
    if labeled:
        candidates.append(re.sub(r"[^A-Z0-9]", "", labeled.group(1))[:17])
    word = re.search(r"\b([1A-HJ-NPR-Z0-9]{17}|L[A-HJ-NPR-Z0-9]{16})\b", text)
    if word:
        candidates.append(word.group(1))
    if "VIN" in text:
        compact = re.sub(r"[^A-Z0-9]", "", text)
        for index in range(0, max(0, len(compact) - 16)):
            window = compact[index:index + 17]
            if re.fullmatch(r"[A-HJ-NPR-Z0-9]{17}", window):
                candidates.append(window)
                break
    for vin in candidates:
        if len(vin) != 17:
            continue
        if vin.startswith("L"):
            vin = "1" + vin[1:]
        if re.fullmatch(r"[A-HJ-NPR-Z0-9]{17}", vin):
            return vin
    return ""
