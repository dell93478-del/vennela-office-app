"""Telangana RTA / DTO / unit offices, for the Register office list.

Compiled Nov 2026 from vahanx.in and rtolist.com (no official list was found online).
Codes are filled in only where both sources agree; the owner can set the rest on the Register page.
Existing offices with the same name or code are skipped, so this is safe to run more than once.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.db.models import RtoOffice
from app.domain import activity

OFFICES: list[tuple[str, str | None]] = [
    # Hyderabad and surroundings
    ("Hyderabad Central (Khairatabad)", "TS09"),
    ("Hyderabad North", "TS10"),
    ("Hyderabad East (Malakpet)", "TS11"),
    ("Hyderabad South", "TS12"),
    ("Hyderabad West", "TS13"),
    ("Rangareddy (Attapur)", None),
    ("Rangareddy East (Uppal)", None),
    ("Medchal", None),
    ("Ibrahimpatnam", None),
    ("Kukatpally", None),
    ("Kondapur", None),
    ("Shadnagar", None),
    ("Pargi", None),
    ("Patancheru", None),
    # District RTAs / DTOs
    ("Adilabad", "TS01"),
    ("Karimnagar", "TS02"),
    ("Warangal", "TS03"),
    ("Khammam", "TS04"),
    ("Nalgonda", "TS05"),
    ("Mahabubnagar", "TS06"),
    ("Sangareddy (Medak)", "TS15"),
    ("Nizamabad", "TS16"),
    ("Kamareddy", None),
    ("Nirmal", None),
    ("Mancherial", None),
    ("Komaram Bheem Asifabad", None),
    ("Jagtial", None),
    ("Peddapalli", None),
    ("Rajanna Sircilla", None),
    ("Warangal Rural (Hanamkonda)", None),
    ("Jayashankar Bhupalpally", None),
    ("Mahabubabad", None),
    ("Jangaon", None),
    ("Bhadradri Kothagudem", None),
    ("Suryapet", None),
    ("Yadadri Bhuvanagiri (Bhongir)", None),
    ("Nagarkurnool", None),
    ("Wanaparthy", None),
    ("Jogulamba Gadwal", None),
    ("Vikarabad", None),
    ("Medak", None),
    ("Siddipet", None),
    ("Mulugu", None),
    ("Narayanpet", None),
    # Unit offices
    ("Huzurabad", None),
    ("Bhadrachalam", None),
    ("Armoor", None),
    ("Bodhan", None),
    ("Zahirabad", None),
    ("Kodad", None),
    ("Miryalaguda", None),
    ("Kalwakurthy", None),
    ("Pebbair", None),
    ("Sattupalli", None),
    ("Wyra", None),
    ("Ramagundam", None),
    ("Korutla", None),
]


def _key(name: str) -> str:
    return name.split("(")[0].strip().lower()


def ensure_telangana_offices(db: Session, who: str | None = "system") -> int:
    """Add any Telangana office not yet in the list. Returns how many were added."""
    existing = db.query(RtoOffice).all()
    names = {_key(o.name) for o in existing} | {o.name.strip().lower() for o in existing}
    codes = {o.code for o in existing if o.code}
    added = 0
    for name, code in OFFICES:
        alias = name.split("(")[1].rstrip(")").strip().lower() if "(" in name else None
        if _key(name) in names or name.lower() in names or (alias and alias in names) or (code and code in codes):
            continue
        db.add(RtoOffice(name=name, code=code, active=True))
        names.add(_key(name))
        added += 1
    if added:
        activity.log(db, actor="system", who=who, action="offices_imported", entity="rto_office",
                     after={"added": added, "source": "Telangana office list"})
        db.commit()
    return added


