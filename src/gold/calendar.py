"""One row per German day. Plain Python, because it is only a few thousand rows."""

from datetime import date, timedelta

SCHEMA = """german_date date, year int, month int, month_name string, weekday int,
weekday_name string, is_weekend boolean, is_holiday boolean, holiday_name string"""

MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def easter_sunday(year: int) -> date:
    """The standard Gregorian calculation (Meeus/Jones/Butcher)."""
    a, (b, c) = year % 19, divmod(year, 100)
    d, e = divmod(b, 4)
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month, day = divmod(h + m - 7 * n + 114, 31)
    return date(year, month, day + 1)


def holidays(year: int) -> dict[date, str]:
    """The nine holidays shared by all German states. Regional ones are left out."""
    easter = easter_sunday(year)
    return {
        date(year, 1, 1): "New Year's Day",
        easter - timedelta(2): "Good Friday",
        easter + timedelta(1): "Easter Monday",
        date(year, 5, 1): "Labour Day",
        easter + timedelta(39): "Ascension Day",
        easter + timedelta(50): "Whit Monday",
        date(year, 10, 3): "German Unity Day",
        date(year, 12, 25): "Christmas Day",
        date(year, 12, 26): "Second Day of Christmas",
    }


def rows(first: date, last: date) -> list[tuple]:
    named = {day: name for year in range(first.year, last.year + 1) for day, name in holidays(year).items()}
    days = [first + timedelta(i) for i in range((last - first).days + 1)]
    return [
        (
            day, day.year, day.month, MONTHS[day.month - 1], day.isoweekday(),
            WEEKDAYS[day.weekday()], day.isoweekday() >= 6, day in named, named.get(day),
        )
        for day in days
    ]
