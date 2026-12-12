"""Community: HR announcements to everyone (or a targeted audience), public channels, and each employee's private
HR desk thread. The HTTP layer is in api/community.py; this module holds the rules both it and start-up share."""
from __future__ import annotations

import re

from sqlalchemy import select

from .models import Channel, User

CATEGORIES = {"general": "General", "policy": "Policy update", "payroll": "Payroll", "event": "Event"}

DEFAULT_CHANNELS = [
    ("general", "General", "Company-wide conversation for everyone"),
    ("travel-and-claims", "Travel and claims", "Tips and questions about travel, expenses and reimbursements"),
]

_SLUG = re.compile(r"[^a-z0-9]+")


def slugify(name: str) -> str:
    return _SLUG.sub("-", name.lower()).strip("-")[:48] or "channel"


def clean_audience(raw: dict | None) -> dict:
    """Keep only the three filters we understand, as de-duplicated lists; an empty list means "everyone"."""
    out = {}
    for key in ("grades", "tiers", "departments"):
        vals = [str(v).strip()[:80] for v in (raw or {}).get(key) or [] if str(v).strip()]
        if vals:
            out[key] = sorted(set(vals))
    return out


def audience_matches(audience: dict | None, user: User, tier: str | None) -> bool:
    """Does this announcement reach this person? HR admins see every announcement."""
    if user.role == "admin":
        return True
    aud = audience or {}
    if aud.get("grades") and (user.grade or "") not in aud["grades"]:
        return False
    if aud.get("tiers") and (tier or "") not in aud["tiers"]:
        return False
    if aud.get("departments") and (user.department or "").strip().lower() not in {d.lower() for d in aud["departments"]}:
        return False
    return True


def audience_text(audience: dict | None, tier_label) -> str:
    aud = audience or {}
    parts = []
    if aud.get("grades"):
        parts.append("grades " + ", ".join(aud["grades"]))
    if aud.get("tiers"):
        parts.append(", ".join(tier_label(t) for t in aud["tiers"]) + " cities")
    if aud.get("departments"):
        parts.append(", ".join(aud["departments"]))
    return "Everyone" if not parts else "; ".join(parts)


def seed_channels(s) -> int:
    """Create the default public channels on a fresh database. Idempotent."""
    have = set(s.scalars(select(Channel.slug)))
    added = 0
    for slug, name, desc in DEFAULT_CHANNELS:
        if slug not in have:
            s.add(Channel(kind="public", slug=slug, name=name, description=desc))
            added += 1
    return added
