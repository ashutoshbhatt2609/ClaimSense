"""Policy parameters: grade scheme, city tiers and claim categories.

They are *derived from HR's documents* on every draft (``derive``) and HR can override any of them in the admin
portal (``merge``). Nothing about grades or cities is hard-coded in the assistant: it all comes from here.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

DEFAULT_GRADES = ["L1", "L2", "L3", "L4", "L5"]
DEFAULT_TIERS = ["tier1", "tier2"]
DEFAULT_TIER1 = ["bengaluru", "mumbai", "delhi", "new delhi", "chennai", "hyderabad", "pune", "kolkata",
                 "gurugram", "noida"]

CITY_ALIASES = {
    "bangalore": "bengaluru", "bombay": "mumbai", "gurgaon": "gurugram", "mysore": "mysuru",
    "mangalore": "mangaluru", "calcutta": "kolkata", "madras": "chennai", "vizag": "visakhapatnam",
    "trivandrum": "thiruvananthapuram", "cochin": "kochi", "poona": "pune", "baroda": "vadodara",
    "belgaum": "belagavi", "hubballi": "hubli", "ncr": "delhi",
}
# Reference list used only to *recognise* a city in a question. Which tier it belongs to comes from the policy.
GAZETTEER = set(DEFAULT_TIER1) | {
    "mysuru", "mangaluru", "hubli", "coimbatore", "kochi", "jaipur", "lucknow", "indore", "nagpur",
    "bhubaneswar", "visakhapatnam", "chandigarh", "ahmedabad", "surat", "vadodara", "madurai", "trichy",
    "belagavi", "davanagere", "thiruvananthapuram", "bhopal", "patna", "ranchi", "guwahati", "dehradun",
    "nashik", "aurangabad", "rajkot", "vijayawada", "warangal", "goa", "panaji", "udaipur", "jodhpur",
    "amritsar", "ludhiana", "kanpur", "varanasi", "agra", "noida", "ghaziabad", "faridabad", "raipur",
    "salem", "tiruppur", "vellore", "pondicherry", "puducherry", "shimla", "jammu", "srinagar", "kozhikode",
    "thrissur", "gurugram", "navi mumbai", "thane",
}

CATEGORY_LABELS = {
    "cab": "Local cab", "mileage": "Own vehicle mileage", "commute": "Daily commute", "flight": "Flights",
    "train": "Train travel", "hotel": "Hotel stay", "per_diem": "Per diem (meals on travel)", "meal": "Meals",
    "laundry": "Laundry", "process": "Claim process", "lost_receipt": "Lost receipts",
    "entertainment": "Client entertainment", "exclusions": "Not reimbursable", "internet": "Home internet",
    "mobile": "Mobile bill", "learning": "Learning and certifications", "relocation": "Relocation",
    "leave": "Leave", "wfh": "Work from home", "insurance": "Health insurance",
    "health_checkup": "Health check-up", "payroll": "Payroll", "onboarding": "Onboarding",
    "city_classification": "City classification", "general": "General",
}

_SPAN_JOIN = r"\s*(?:to|through|-|–|—)\s*"


def _norm_label(s: str) -> str:
    return re.sub(r"[\s\-_]", "", s).upper()


@dataclass
class Params:
    grades: list[str] = field(default_factory=lambda: list(DEFAULT_GRADES))
    tiers: list[str] = field(default_factory=lambda: list(DEFAULT_TIERS))
    cities: dict[str, str] = field(default_factory=lambda: {c: "tier1" for c in DEFAULT_TIER1})
    default_tier: str = "tier2"
    categories: dict[str, dict] = field(default_factory=dict)
    sources: dict[str, str] = field(default_factory=dict)      # field -> documents | manual | default

    def __post_init__(self):
        self._compile()

    # ---------- serialisation ----------
    def to_dict(self) -> dict:
        return {"grades": self.grades, "tiers": self.tiers, "cities": self.cities, "default_tier": self.default_tier,
                "categories": self.categories, "sources": self.sources}

    @classmethod
    def from_dict(cls, d: dict | None) -> "Params":
        d = d or {}
        p = cls()
        for k in ("grades", "tiers", "cities", "default_tier", "categories", "sources"):
            if d.get(k):
                setattr(p, k, d[k])
        p._compile()
        return p

    # ---------- compiled matchers ----------
    def _compile(self) -> None:
        self._grade_by_norm = {_norm_label(g): g for g in self.grades}
        alts = []
        for g in sorted(self.grades, key=len, reverse=True):
            m = re.match(r"^([A-Za-z]+)\s*-?\s*(\d+)$", g)
            alts.append(rf"{re.escape(m.group(1))}\s?-?{m.group(2)}" if m else re.escape(g))
        g = "(?:" + "|".join(alts) + ")" if alts else r"(?!x)x"
        self._grade_one = re.compile(rf"(?<![A-Za-z0-9-]){g}(?![A-Za-z0-9]|\.\d)", re.I)
        self._grade_span = re.compile(
            rf"(?<![A-Za-z0-9-])(?P<a>{g})(?:{_SPAN_JOIN}(?P<b>{g}))?(?![A-Za-z0-9]|\.\d)"
            rf"(?P<above>\s+(?:and|or)\s+(?:above|higher))?(?P<below>\s+(?:and|or)\s+(?:below|lower))?", re.I)
        prefixes = {re.match(r"^([A-Za-z]+)", x).group(1) for x in self.grades if re.match(r"^[A-Za-z]+\d+$", x)}
        self._grade_prefix = prefixes.pop() if len(prefixes) == 1 else None
        self._tier_rx = []
        for t in self.tiers:
            m = re.match(r"^tier[\s-]?(\d+)$", t, re.I)
            pat = rf"\btier[\s-]?{m.group(1)}\b" if m else rf"\b{re.escape(t)}\b"
            self._tier_rx.append((t, re.compile(pat, re.I)))
        self._city_index = {}
        for c in set(self.cities) | GAZETTEER:
            self._city_index[c] = c
        for alias, canon in CITY_ALIASES.items():
            self._city_index[alias] = canon
        names = sorted(self._city_index, key=len, reverse=True)
        self._city_rx = re.compile(r"\b(" + "|".join(re.escape(n) for n in names) + r")\b", re.I) if names else None

    # ---------- grades ----------
    def canonical_grade(self, label: str) -> str | None:
        return self._grade_by_norm.get(_norm_label(label))

    def grade_index(self, grade: str) -> int:
        return self.grades.index(grade) if grade in self.grades else -1

    def find_grade(self, text: str) -> str | None:
        m = self._grade_one.search(text)
        if m:
            return self.canonical_grade(m.group(0))
        if self._grade_prefix:
            m = re.search(r"\b(?:grade|level|band)\s*(\d{1,2})\b", text, re.I)
            if m:
                return self.canonical_grade(self._grade_prefix + m.group(1))
        return None

    def grade_spans(self, text: str) -> list[list[str]]:
        """Every grade or grade range mentioned, e.g. 'grades L1 to L3' -> [['L1','L2','L3']]."""
        out = []
        for m in self._grade_span.finditer(text):
            a = self.canonical_grade(m.group("a"))
            b = self.canonical_grade(m.group("b")) if m.group("b") else None
            if a is None:
                continue
            ia = self.grade_index(a)
            if b:
                ib = self.grade_index(b)
                lo, hi = min(ia, ib), max(ia, ib)
            elif m.group("above"):
                lo, hi = ia, len(self.grades) - 1
            elif m.group("below"):
                lo, hi = 0, ia
            else:
                lo = hi = ia
            out.append(self.grades[lo:hi + 1])
        return out

    def expand_grade_spec(self, spec: str) -> list[str] | None:
        """'all' -> None (every grade); 'L1-L3' / 'L4,L5' -> explicit list."""
        spec = spec.strip()
        if not spec or spec.lower() == "all":
            return None
        out: list[str] = []
        for part in re.split(r"[,;]", spec):
            spans = self.grade_spans(part)
            for s in spans:
                out += [g for g in s if g not in out]
        return out or None

    def grade_range_text(self, grades: list[str]) -> str:
        if not grades:
            return ""
        idx = sorted(self.grade_index(g) for g in grades if g in self.grades)
        if idx and idx == list(range(idx[0], idx[-1] + 1)):
            return grades[0] if len(idx) == 1 else f"{self.grades[idx[0]]} to {self.grades[idx[-1]]}"
        return ", ".join(grades)

    # ---------- tiers and cities ----------
    def tier_label(self, tier: str | None) -> str:
        if not tier:
            return "unknown tier"
        m = re.match(r"^tier[\s-]?(\d+)$", tier, re.I)
        return f"Tier-{m.group(1)}" if m else tier.replace("_", " ").title()

    def tier_mentions(self, text: str) -> list[tuple[int, str]]:
        out = []
        for t, rx in self._tier_rx:
            out += [(m.start(), t) for m in rx.finditer(text)]
        return sorted(out)

    def tiers_in(self, text: str) -> list[str]:
        seen = []
        for _, t in self.tier_mentions(text):
            if t not in seen:
                seen.append(t)
        return seen

    def canonical_city(self, name: str | None) -> str | None:
        if not name:
            return None
        low = " ".join(name.lower().split())
        return CITY_ALIASES.get(low, low)

    def tier_of(self, city: str | None) -> str | None:
        if not city:
            return None
        low = city.strip().lower()
        for t in self.tiers:
            if low == f"{self.tier_label(t).lower()} city":
                return t
        return self.cities.get(self.canonical_city(low), self.default_tier)

    def find_city(self, text: str) -> str | None:
        if self._city_rx:
            m = self._city_rx.search(text)
            if m:
                return self._city_index[m.group(1).lower()].title()
        for t, rx in self._tier_rx:
            if rx.search(text):
                return f"{self.tier_label(t)} city"
        return None

    def category_label(self, name: str) -> str:
        meta = self.categories.get(name) or {}
        return meta.get("label") or CATEGORY_LABELS.get(name) or name.replace("_", " ").capitalize()


# ---------------------------------------------------------------------------------------------------------------
# Derivation from document text

_GRADE_CTX = re.compile(r"(?i:grades?|bands?|levels?)\s+([A-Z]{1,2})\s?-?(\d{1,2})\b"
                        r"(?:\s*(?:to|through|-|–|—|and|or)\s*(?:\1)?\s?-?(\d{1,2})\b)?")
_TIER_ANY = re.compile(r"\btier[\s-]?(\d)\b", re.I)
_CITY_LIST = re.compile(r"\btier[\s-]?(\d)\s+cities\s*(?:are|include|includes|comprise|:|—|–|-)\s*([^.\n]+)", re.I)
_OTHER_CITIES = re.compile(r"\btier[\s-]?(\d)\b(?:\s+cities)?\s*(?:are|is|include|includes|covers|:|—|–|-)\s*"
                           r"(?:all|any)\s+other\s+cit", re.I)
_OTHER_CITIES_REV = re.compile(r"\b(?:all|any)\s+other\s+cities\b[^.\n;]{0,25}\btier[\s-]?(\d)\b", re.I)


def derive(texts: list[str], categories: list[str]) -> tuple[Params, list[str]]:
    """Read the grade scheme, city tiers and categories out of the documents. Returns (params, notes)."""
    corpus = "\n".join(texts)
    p = Params()
    notes: list[str] = []
    sources: dict[str, str] = {}

    # Grade scheme: the most common prefix used with the words grade/band/level, min..max of its numbers.
    fam = Counter()
    for m in _GRADE_CTX.finditer(corpus):
        fam[m.group(1)] += 1
    if fam:
        prefix = fam.most_common(1)[0][0]
        nums = {int(n) for n in re.findall(rf"\b{re.escape(prefix)}\s?-?(\d{{1,2}})\b", corpus) if 0 < int(n) <= 30}
        if nums:
            p.grades = [f"{prefix}{n}" for n in range(min(nums), max(nums) + 1)]
            sources["grades"] = "documents"
            notes.append(f"Grade scheme {p.grades[0]} to {p.grades[-1]} found in the documents")
    if "grades" not in sources:
        sources["grades"] = "default"
        notes.append("No grade scheme found in the documents; using the default L1 to L5")

    # City tiers
    tiers = sorted({int(n) for n in _TIER_ANY.findall(corpus)})
    if tiers:
        p.tiers = [f"tier{n}" for n in range(min(tiers), max(tiers) + 1)]
        sources["tiers"] = "documents"
    else:
        sources["tiers"] = "default"

    cities: dict[str, str] = {}
    for m in _CITY_LIST.finditer(corpus):
        tier = f"tier{m.group(1)}"
        listed = re.split(r",|\band\b|/|;", re.sub(r"\(.*?\)", "", m.group(2)))
        for raw in listed:
            name = " ".join(raw.strip().strip(".").split()).lower()
            if not name or len(name) > 30 or re.search(r"\b(all|other|any|cities|city)\b", name):
                continue
            cities[CITY_ALIASES.get(name, name)] = tier
    if cities:
        p.cities = cities
        sources["cities"] = "documents"
        notes.append(f"{len(cities)} cities classified into tiers from the documents")
    else:
        p.cities = {c: "tier1" for c in DEFAULT_TIER1} if "tier1" in p.tiers else {}
        sources["cities"] = "default"
        notes.append("No city list found in the documents; using the default Tier-1 metro list")

    m = _OTHER_CITIES_REV.search(corpus) or _OTHER_CITIES.search(corpus)
    if m and f"tier{m.group(1)}" in p.tiers:
        p.default_tier = f"tier{m.group(1)}"
        sources["default_tier"] = "documents"
    else:
        p.default_tier = p.tiers[-1]
        sources["default_tier"] = "default"

    p.categories = {c: {"label": CATEGORY_LABELS.get(c, c.replace("_", " ").capitalize())}
                    for c in sorted(set(categories))}
    sources["categories"] = "documents"
    p.sources = sources
    p._compile()
    return p, notes


def merge(extracted: Params, overrides: dict | None) -> Params:
    """HR overrides win over what was read from the documents."""
    o = overrides or {}
    p = Params.from_dict(extracted.to_dict())
    src = dict(extracted.sources)
    if o.get("grades"):
        p.grades, src["grades"] = list(o["grades"]), "manual"
    if o.get("tiers"):
        p.tiers, src["tiers"] = list(o["tiers"]), "manual"
    if o.get("cities"):
        cities = dict(p.cities)
        for city, tier in o["cities"].items():
            if tier in (None, "", "remove"):
                cities.pop(city, None)
            else:
                cities[city] = tier
        p.cities, src["cities"] = cities, "manual"
    if o.get("default_tier"):
        p.default_tier, src["default_tier"] = o["default_tier"], "manual"
    if o.get("categories"):
        cats = {k: dict(v) for k, v in p.categories.items()}
        for name, meta in o["categories"].items():
            cats.setdefault(name, {}).update(meta or {})
        p.categories = cats
    if p.default_tier not in p.tiers:
        p.default_tier = p.tiers[-1]
    p.cities = {c: t for c, t in p.cities.items() if t in p.tiers}
    p.sources = src
    p._compile()
    return p
