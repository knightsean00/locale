-- +goose Up
-- The default currency for prices a source does not label, taken from the
-- city instead of a constant. Backfilled from country; the map mirrors
-- COUNTRY_CURRENCY in seed/city.py. A country outside it leaves NULL and the
-- SET NOT NULL below fails the migration rather than guessing.
ALTER TABLE city ADD COLUMN currency char(3);

UPDATE city SET currency = CASE country
  WHEN 'GB' THEN 'GBP' WHEN 'US' THEN 'USD' WHEN 'CA' THEN 'CAD'
  WHEN 'AU' THEN 'AUD' WHEN 'NZ' THEN 'NZD' WHEN 'IE' THEN 'EUR'
  WHEN 'FR' THEN 'EUR' WHEN 'DE' THEN 'EUR' WHEN 'ES' THEN 'EUR'
  WHEN 'IT' THEN 'EUR' WHEN 'NL' THEN 'EUR' WHEN 'BE' THEN 'EUR'
  WHEN 'PT' THEN 'EUR' WHEN 'AT' THEN 'EUR' WHEN 'FI' THEN 'EUR'
  WHEN 'CH' THEN 'CHF' WHEN 'SE' THEN 'SEK' WHEN 'NO' THEN 'NOK'
  WHEN 'DK' THEN 'DKK' WHEN 'JP' THEN 'JPY' WHEN 'IN' THEN 'INR'
  WHEN 'MX' THEN 'MXN' WHEN 'BR' THEN 'BRL' WHEN 'ZA' THEN 'ZAR'
  WHEN 'SG' THEN 'SGD'
END;

ALTER TABLE city ALTER COLUMN currency SET NOT NULL;

-- +goose Down
ALTER TABLE city DROP COLUMN currency;
