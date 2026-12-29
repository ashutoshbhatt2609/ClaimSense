"""Festivals: the year's list, the automatic wish in Announcements, and the Newsletter page."""
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select, text

from claimsense import holidays
from claimsense.models import Announcement

XMAS = date(2026, 12, 25)


def _wish(svc, day):
    with svc.db.session() as s:
        return holidays.post_wishes(s, day)


def _titles(svc):
    with svc.db.session() as s:
        return list(s.scalars(select(Announcement.title).order_by(Announcement.id)))


@pytest.mark.parametrize("year", [2026, 2027])
def test_the_year_lists_festivals_and_never_a_plain_sunday(year):
    rows = holidays.for_year(year)
    assert [r["date"] for r in rows] == sorted(r["date"] for r in rows)
    names = {r["name"] for r in rows}
    assert {"Republic Day", "Ugadi", "Ganesha Chaturthi", "Deepavali", "Christmas", "Kannada Rajyotsava"} <= names
    assert not any(word in n for n in names for word in ("Sunday", "Saturday"))
    assert set(holidays.DATES[year]) <= set(holidays.HOLIDAYS) and not set(holidays.DATES[year]) & set(holidays.FIXED)


def test_dates_match_the_government_lists():
    day = {(y, r["key"]): r["date"] for y in (2026, 2027) for r in holidays.for_year(y)}
    # weekdays as printed in the notifications, which catches a mistyped date
    for (year, key), weekday in {(2026, "ugadi"): "Thursday", (2026, "bakrid"): "Thursday", (2026, "deepavali"): "Sunday",
                                 (2026, "ganesha-chaturthi"): "Monday", (2026, "kanakadasa-jayanti"): "Friday",
                                 (2027, "ugadi"): "Wednesday", (2027, "ramzan"): "Wednesday", (2027, "bakrid"): "Monday",
                                 (2027, "ganesha-chaturthi"): "Saturday", (2027, "vijayadashami"): "Sunday",
                                 (2027, "deepavali"): "Friday", (2027, "kanakadasa-jayanti"): "Tuesday"}.items():
        assert day[year, key].strftime("%A") == weekday, (year, key)


def test_every_wish_is_plain_text_that_fits():
    for name, title, body in holidays.HOLIDAYS.values():
        assert name and 0 < len(title) <= 160 and body and "\u2014" not in title + body
    for solemn in ("good-friday", "muharram", "mahalaya"):
        assert "Happy" not in holidays.HOLIDAYS[solemn][1]


def test_a_festival_is_wished_once_and_ordinary_days_are_quiet(svc):
    assert _wish(svc, date(2026, 12, 27)) == 0            # a Sunday
    assert _wish(svc, date(2026, 12, 12)) == 0            # a second Saturday
    assert _titles(svc) == []
    assert _wish(svc, XMAS) == 1 and _wish(svc, XMAS) == 0 and _titles(svc) == ["Merry Christmas"]
    with svc.db.session() as s:                            # HR archived it: it must not come back
        s.scalars(select(Announcement)).one().archived_at = datetime(2026, 12, 25)
    assert _wish(svc, XMAS) == 0
    assert _wish(svc, date(2027, 8, 15)) == 2             # Independence Day and Eid Milad share the day


def test_startup_wishes_only_when_the_setting_is_on(svc, monkeypatch):
    monkeypatch.setattr(holidays, "today_in_india", lambda: XMAS)
    assert svc.festival_wishes() == 0
    svc.settings.festival_wishes = True
    assert svc.festival_wishes() == 1 and svc.festival_wishes() == 0


def test_an_older_database_gets_the_new_column(svc):
    with svc.db.engine.begin() as c:
        c.execute(text("DROP TABLE announcements"))
        c.execute(text("CREATE TABLE announcements (id INTEGER PRIMARY KEY, title VARCHAR(160) NOT NULL, body TEXT NOT NULL, "
                       "category VARCHAR(24) NOT NULL, important BOOLEAN NOT NULL, requires_ack BOOLEAN NOT NULL, "
                       "pinned BOOLEAN NOT NULL, audience JSON NOT NULL, author_id INTEGER, created_at DATETIME NOT NULL, "
                       "updated_at DATETIME NOT NULL, archived_at DATETIME)"))
    svc.db._add_missing_columns()
    assert _wish(svc, XMAS) == 1 and _wish(svc, XMAS) == 0


def test_employees_see_the_wish_from_the_hr_team(app, employee_api, admin_api):
    assert _wish(app.state.services, XMAS) == 1
    a = employee_api.get("/api/community/announcements").json()["items"][0]
    assert (a["title"], a["category"], a["audience_text"], a["read"]) == ("Merry Christmas", "event", "Everyone", False)
    assert a["author"]["name"] == "HR team" and a["author"]["department"] == "Sent automatically"
    r = admin_api.patch(f"/api/community/announcements/{a['id']}", json={"archived": True})
    assert r.status_code == 200 and employee_api.get("/api/community/announcements").json()["items"] == []


def test_newsletter_has_the_year_and_only_news_meant_for_the_reader(app, client, employee_api, admin_api, monkeypatch):
    monkeypatch.setattr(holidays, "today_in_india", lambda: date(2026, 12, 29))
    for title, aud in (("Office closes early", None), ("Sales offsite", {"departments": ["Sales"]}), ("Old news", None)):
        body = {"title": title, "body": "Details inside."} | ({"audience": aud} if aud else {})
        assert admin_api.post("/api/community/announcements", json=body).status_code == 200
    with app.state.services.db.session() as s:
        for a in s.scalars(select(Announcement)):           # 2026 ends at 18:30 UTC on 31 December
            a.created_at = datetime(2026, 12, 31, 18, 29) + timedelta(minutes=a.title == "Old news")
        holidays.post_wishes(s, XMAS)
    y26 = employee_api.get("/api/community/newsletter").json()
    assert y26["year"] == 2026 and y26["years"] == [2026, 2027] and y26["complete"]
    assert [n["title"] for n in y26["news"]] == ["Office closes early"]        # not Sales', not the wish, not 2027's
    assert y26["news"][0]["date"] == "2026-12-31"
    assert y26["next"]["name"] == "New Year's Day" and y26["next"]["date"] == "2027-01-01"
    assert y26["coming"][0] == y26["next"] and len(y26["coming"]) == 4               # runs on into the next year
    assert [h["date"] for h in y26["coming"]] == sorted(h["date"] for h in y26["coming"])
    assert {"key": "christmas", "name": "Christmas", "date": "2026-12-25", "may_move": False} in y26["holidays"]
    y27 = admin_api.get("/api/community/newsletter", params={"year": 2027}).json()
    assert [n["title"] for n in y27["news"]] == ["Old news"] and y27["news"][0]["date"] == "2027-01-01"
    assert admin_api.get("/api/community/newsletter", params={"year": 1999}).status_code == 404


def test_newsletter_needs_a_sign_in(client):
    assert client.get("/api/community/newsletter").status_code == 401


def test_a_year_without_a_government_list_still_shows_fixed_dates():
    assert holidays.years(date(2029, 1, 1)) == [2026, 2027, 2029]
    assert {r["key"] for r in holidays.for_year(2029)} == set(holidays.FIXED)
