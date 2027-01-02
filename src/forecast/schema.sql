-- The forecast tables. Unlike Gold's, they are kept between runs. All times are in UTC.
CREATE TABLE IF NOT EXISTS price_forecast (
    hour_utc                timestamp PRIMARY KEY,
    german_date             date NOT NULL,
    german_hour             smallint NOT NULL,
    predicted_eur_mwh       double precision NOT NULL,
    low_eur_mwh             double precision,  -- the range between low and high aims to
    high_eur_mwh            double precision,  -- hold the real price 8 times out of 10
    simple_guess_eur_mwh    double precision NOT NULL,
    is_predicted_cheapest_4 boolean NOT NULL,
    model                   text NOT NULL,
    made_at_utc             timestamp NOT NULL,
    made_before_auction     boolean NOT NULL  -- false: the real prices could already be known
);

-- The fair test on past days.
CREATE TABLE IF NOT EXISTS forecast_test (
    hour_utc             timestamp PRIMARY KEY,
    german_date          date NOT NULL,
    german_hour          smallint NOT NULL,
    predicted_eur_mwh    double precision NOT NULL,
    low_eur_mwh          double precision,
    high_eur_mwh         double precision,
    simple_guess_eur_mwh double precision NOT NULL,
    price_eur_mwh        double precision NOT NULL
);

CREATE TABLE IF NOT EXISTS forecast_scores (
    year                 smallint NOT NULL,
    model                text NOT NULL,
    average_error        double precision NOT NULL,  -- EUR/MWh
    price_in_4_hours     double precision NOT NULL,  -- average real price in the 4 hours it picked
    best_possible_price  double precision NOT NULL,  -- the same, for the 4 truly cheapest hours
    right_hours_of_4     double precision NOT NULL,
    days                 smallint NOT NULL,
    PRIMARY KEY (year, model)
);

-- Databases made before the ranges existed.
ALTER TABLE price_forecast
    ADD COLUMN IF NOT EXISTS low_eur_mwh double precision, ADD COLUMN IF NOT EXISTS high_eur_mwh double precision;
ALTER TABLE forecast_test
    ADD COLUMN IF NOT EXISTS low_eur_mwh double precision, ADD COLUMN IF NOT EXISTS high_eur_mwh double precision;
