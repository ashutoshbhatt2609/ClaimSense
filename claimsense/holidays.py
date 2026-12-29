"""The year's festivals and public holidays, and the automatic wish HR's announcements carry on each of them.

Dates come from the government holiday lists for 2026 and 2027: Karnataka's general holidays first (the 2027 list is
notification DPAR 12 HHL 2026 of 21 November 2026), then the central government's list for festivals Karnataka does
not declare. Festivals that fall on a Sunday are kept, because people still celebrate them; Sundays and second or
fourth Saturdays themselves are never listed. When a new list is published, add the year to DATES.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .models import Announcement

INDIA = timezone(timedelta(hours=5, minutes=30))      # India has one time zone and no daylight saving

# key: (name, title of the wish, message). Days of mourning or remembrance are marked without a "Happy".
HOLIDAYS = {
    "new-year": ("New Year's Day", "Happy New Year",
                 "Wishing you and your family a happy, healthy and successful new year."),
    "sankranti": ("Makara Sankranti", "Happy Makara Sankranti",
                  "Wishing you a joyful harvest festival. May the season bring you warmth, sweetness and good health."),
    "republic-day": ("Republic Day", "Happy Republic Day",
                     "Today we celebrate the Constitution of India and the people who gave it to us. Happy Republic Day to all of you."),
    "shivaratri": ("Maha Shivaratri", "Happy Maha Shivaratri",
                   "Wishing you and your family peace, strength and good health on Maha Shivaratri."),
    "holi": ("Holi", "Happy Holi", "Wishing you a bright and safe Holi, full of colour and good company."),
    "ramzan": ("Ramzan (Eid al-Fitr)", "Eid Mubarak",
               "Eid Mubarak to everyone celebrating. May the day bring peace, happiness and time with the people you love."),
    "ugadi": ("Ugadi", "Happy Ugadi",
              "Wishing you a happy Ugadi. May the new year bring you good health, good work and good news."),
    "ram-navami": ("Ram Navami", "Happy Ram Navami", "Wishing you and your family peace and happiness on Ram Navami."),
    "mahavir-jayanti": ("Mahavir Jayanti", "Happy Mahavir Jayanti",
                        "Wishing you a peaceful Mahavir Jayanti. May kindness and truth guide the year ahead."),
    "good-friday": ("Good Friday", "Remembering Good Friday",
                    "Our thoughts are with everyone observing Good Friday today. We wish you a day of peace and reflection."),
    "ambedkar-jayanti": ("Dr. B.R. Ambedkar Jayanti", "Remembering Dr. B.R. Ambedkar",
                         "Today we remember Dr. B.R. Ambedkar and his work for equality, education and the Constitution of India."),
    "basava-jayanti": ("Basava Jayanti", "Happy Basava Jayanti",
                       "Today we remember Basavanna, who taught that work is worship and that all people are equal. Happy Basava Jayanti."),
    "may-day": ("May Day (Labour Day)", "Happy Labour Day",
                "Thank you for the work you do every day. Wishing all of you a happy Labour Day."),
    "buddha-purnima": ("Buddha Purnima", "Happy Buddha Purnima", "Wishing you peace, calm and kindness on Buddha Purnima."),
    "bakrid": ("Bakrid (Eid al-Adha)", "Eid al-Adha Mubarak",
               "Eid Mubarak to everyone celebrating Bakrid. Wishing you and your family peace and happiness."),
    "muharram": ("Muharram", "Observing Muharram",
                 "Our thoughts are with everyone observing Muharram today. We wish you a day of peace and reflection."),
    "independence-day": ("Independence Day", "Happy Independence Day",
                         "Today we remember the people who won India its freedom. Happy Independence Day to all of you."),
    "eid-milad": ("Eid Milad", "Eid Milad Mubarak",
                  "Eid Milad Mubarak to everyone celebrating. Wishing you and your family peace and good health."),
    "raksha-bandhan": ("Raksha Bandhan", "Happy Raksha Bandhan",
                       "Wishing brothers and sisters everywhere a happy Raksha Bandhan."),
    "janmashtami": ("Krishna Janmashtami", "Happy Krishna Janmashtami",
                    "Wishing you and your family joy and good health on Krishna Janmashtami."),
    "ganesha-chaturthi": ("Ganesha Chaturthi", "Happy Ganesha Chaturthi",
                          "Wishing you a happy Ganesha Chaturthi. May every new beginning go well for you and your family."),
    "mahalaya": ("Mahalaya Amavasya", "Observing Mahalaya Amavasya",
                 "Today many families remember those who came before them. We wish you a day of peace and gratitude."),
    "gandhi-jayanti": ("Gandhi Jayanti", "Remembering Mahatma Gandhi",
                       "Today we remember Mahatma Gandhi and his message of truth and non-violence."),
    "ayudha-pooja": ("Mahanavami and Ayudha Pooja", "Happy Ayudha Pooja",
                     "Wishing you a happy Mahanavami and Ayudha Pooja. Today we give thanks for our work and the tools we do it with."),
    "vijayadashami": ("Vijayadashami (Dasara)", "Happy Dasara",
                      "Wishing you and your family a happy Vijayadashami. May good win in everything you do."),
    "valmiki-jayanti": ("Maharshi Valmiki Jayanti", "Remembering Maharshi Valmiki",
                        "Today we remember Maharshi Valmiki, the poet of the Ramayana."),
    "naraka-chaturdashi": ("Naraka Chaturdashi", "Happy Naraka Chaturdashi",
                           "The festival of lights begins. Wishing you and your family a bright and safe Naraka Chaturdashi."),
    "deepavali": ("Deepavali", "Happy Deepavali",
                  "Wishing you and your family a bright, happy and safe Deepavali."),
    "balipadyami": ("Balipadyami", "Happy Balipadyami",
                    "Wishing you and your family a happy Balipadyami and a prosperous year ahead."),
    "rajyotsava": ("Kannada Rajyotsava", "Happy Kannada Rajyotsava",
                   "Today we celebrate Karnataka, its language and its people. Happy Kannada Rajyotsava to all of you."),
    "guru-nanak-jayanti": ("Guru Nanak Jayanti", "Happy Guru Nanak Jayanti",
                           "Wishing you and your family peace and happiness on Guru Nanak Jayanti."),
    "kanakadasa-jayanti": ("Kanakadasa Jayanti", "Remembering Kanakadasa",
                           "Today we remember Kanakadasa, the poet and saint who sang of equality."),
    "christmas": ("Christmas", "Merry Christmas",
                  "Merry Christmas to you and your family. Wishing you joy, rest and good company."),
}

# The same date every year.
FIXED = {"new-year": "01-01", "republic-day": "01-26", "ambedkar-jayanti": "04-14", "may-day": "05-01",
         "independence-day": "08-15", "gandhi-jayanti": "10-02", "rajyotsava": "11-01", "christmas": "12-25"}

# Festivals that move from year to year.
DATES = {
    2026: {"sankranti": "01-15", "shivaratri": "02-15", "holi": "03-04", "ugadi": "03-19", "ramzan": "03-21",
           "ram-navami": "03-26", "mahavir-jayanti": "03-31", "good-friday": "04-03", "basava-jayanti": "04-20",
           "buddha-purnima": "05-01", "bakrid": "05-28", "muharram": "06-26", "eid-milad": "08-26",
           "raksha-bandhan": "08-28", "janmashtami": "09-04", "ganesha-chaturthi": "09-14", "mahalaya": "10-10",
           "ayudha-pooja": "10-20", "vijayadashami": "10-21", "valmiki-jayanti": "10-25", "deepavali": "11-08",
           "balipadyami": "11-10", "guru-nanak-jayanti": "11-24", "kanakadasa-jayanti": "11-27"},
    2027: {"sankranti": "01-15", "shivaratri": "03-06", "ramzan": "03-10", "holi": "03-23", "good-friday": "03-26",
           "ugadi": "04-07", "ram-navami": "04-15", "mahavir-jayanti": "04-18", "basava-jayanti": "05-09",
           "bakrid": "05-17", "buddha-purnima": "05-20", "muharram": "06-16", "eid-milad": "08-15",
           "raksha-bandhan": "08-17", "janmashtami": "08-25", "ganesha-chaturthi": "09-04", "mahalaya": "09-29",
           "ayudha-pooja": "10-09", "vijayadashami": "10-10", "valmiki-jayanti": "10-15",
           "naraka-chaturdashi": "10-28", "deepavali": "10-29", "balipadyami": "10-30",
           "guru-nanak-jayanti": "11-14", "kanakadasa-jayanti": "11-16"},
}
MOON = {"ramzan", "bakrid", "muharram", "eid-milad"}      # can move by a day when the moon is sighted


def today_in_india() -> date:
    return datetime.now(INDIA).date()


def years(today: date) -> list[int]:
    return sorted({today.year, *DATES})


def for_year(year: int) -> list[dict]:
    """Every holiday of the year in date order. A year without a government list yet has only the fixed dates."""
    days = {**FIXED, **DATES.get(year, {})}
    rows = [{"key": k, "name": HOLIDAYS[k][0], "date": date.fromisoformat(f"{year}-{md}"), "may_move": k in MOON}
            for k, md in days.items()]
    return sorted(rows, key=lambda r: (r["date"], r["name"]))


def post_wishes(s, today: date) -> int:
    """Post today's festival wishes as announcements, each one once: `auto_key` is unique, so a restart, a second
    worker or a wish HR has archived never brings a second copy. Returns how many were posted."""
    due = [h for h in for_year(today.year) if h["date"] == today]
    keys = {f"wish:{today.year}:{h['key']}": h["key"] for h in due}
    if not keys:
        return 0
    have = set(s.scalars(select(Announcement.auto_key).where(Announcement.auto_key.in_(keys))))
    posted = 0
    for auto_key, key in keys.items():
        if auto_key in have:
            continue
        _, title, body = HOLIDAYS[key]
        try:
            with s.begin_nested():
                s.add(Announcement(title=title, body=body, category="event", audience={}, auto_key=auto_key))
        except IntegrityError:                       # another worker posted it a moment ago
            continue
        posted += 1
    return posted
