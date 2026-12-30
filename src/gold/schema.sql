-- The PostgreSQL copy of Gold, for Power BI. Rebuilt on every run, in one transaction.
DROP TABLE IF EXISTS forecast_features, price_hours, calendar;

CREATE TABLE calendar (
    german_date  date PRIMARY KEY,
    year         smallint NOT NULL,
    month        smallint NOT NULL,
    month_name   text NOT NULL,
    weekday      smallint NOT NULL,  -- 1 is Monday, 7 is Sunday
    weekday_name text NOT NULL,
    is_weekend   boolean NOT NULL,
    is_holiday   boolean NOT NULL,   -- holidays shared by all German states
    holiday_name text
);

CREATE TABLE price_hours (
    hour_utc                    timestamp PRIMARY KEY,
    german_date                 date NOT NULL REFERENCES calendar,
    german_hour                 smallint NOT NULL,
    price_eur_mwh               double precision NOT NULL,
    lowest_price_eur_mwh        double precision NOT NULL,
    highest_price_eur_mwh       double precision NOT NULL,
    difference_from_day_average double precision NOT NULL,
    rank_in_day                 smallint NOT NULL,  -- 1 is the cheapest hour of the day
    is_cheapest_4               boolean NOT NULL,
    is_most_expensive_4         boolean NOT NULL,
    is_below_zero               boolean NOT NULL,
    temperature_c               double precision,   -- empty for the first hour of 2019
    wind_speed_100m_kmh         double precision,   -- empty for the first hour of 2019
    radiation_wm2               double precision
);

CREATE TABLE forecast_features (
    hour_utc            timestamp PRIMARY KEY,
    german_date         date NOT NULL REFERENCES calendar,
    german_hour         smallint NOT NULL,
    month               smallint NOT NULL,
    weekday             smallint NOT NULL,
    is_weekend          boolean NOT NULL,
    is_holiday          boolean NOT NULL,
    same_hour_yesterday double precision NOT NULL,
    same_hour_last_week double precision NOT NULL,
    yesterday_average   double precision NOT NULL,
    yesterday_lowest    double precision NOT NULL,
    yesterday_highest   double precision NOT NULL,
    price_eur_mwh       double precision NOT NULL   -- the answer to predict, not an input
);
