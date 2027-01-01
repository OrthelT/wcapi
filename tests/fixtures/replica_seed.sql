-- Small hand-made data set in the replica's storage formats (text timestamps with
-- microseconds, market_history.type_id as text, mixed int/real fits_on_mkt).
--
-- Cases covered:
--   * fit 39 is in two doctrines (21 and 30); its ship_targets target (20) differs from
--     doctrine_fits.target (10), and ship_targets is the one that counts.
--   * fit 40 has no ship_targets row: readiness must be reported as unknown, not defaulted.
--   * doctrine 30's name is Chinese; lead_ships.doctrine_name is mojibake, as upstream.
--   * doctrine 30's row for fit 39 names the wrong fit and ship ('Raven', 638), like upstream's
--     mis-keyed rows for fits 994-996: the fit's items and ship_targets say Hurricane.
--   * ship_targets.created_at uses several text formats, as upstream.
--   * module_equivalents holds one group of interchangeable faction modules. No other table has
--     them: a test that needs their stock adds the rows.

INSERT INTO updatelog (table_name, timestamp) VALUES
  ('marketstats',    '2026-11-25 07:26:41.223725'),
  ('marketorders',   '2026-11-25 07:26:40.250136'),
  ('doctrines',      '2026-11-25 07:26:41.701424'),
  ('jita_prices',    '2026-11-25 06:35:30.278479'),
  ('market_history', '2026-11-24 12:40:07.205286');

INSERT INTO marketstats VALUES
  (34,    1500000, 4.5,      5.0,      4.8,      478386477.0, 18,  'Tritanium',        'Mineral',              4, 'Material', 1.8,  '2026-11-25 07:26:40.898904'),
  (35,    800000,  9.0,      10.0,     9.5,      189110023.0, 18,  'Pyerite',          'Mineral',              4, 'Material', 1.1,  '2026-11-25 07:26:40.898904'),
  (2048,  300,     1100000.0, 1198900.0, 1150000.0, 25.0,     60,  'Damage Control II', 'Damage Control',      7, 'Module',   12.0, '2026-11-25 07:26:40.898904'),
  (24702, 15,      60000000.0, 61000000.0, 60500000.0, 2.5,   419, 'Hurricane',        'Combat Battlecruiser', 6, 'Ship',     6.0,  '2026-11-25 07:26:40.898904');

INSERT INTO marketorders (order_id, is_buy_order, type_id, type_name, duration, issued, price, volume_remain) VALUES
  (1001, 0, 34,    'Tritanium', 90, '2026-11-12 08:38:38.000000', 5.0,        1000000),
  (1002, 0, 34,    'Tritanium', 90, '2026-11-12 08:38:20.000000', 4.5,        500000),
  (1003, 1, 34,    'Tritanium', 90, '2026-10-18 10:58:38.000000', 3.9,        200000),
  (1004, 1, 34,    'Tritanium', 30, '2026-11-20 01:00:00.000000', 4.1,        100000),
  (1005, 0, 24702, 'Hurricane', 90, '2026-11-24 12:00:00.000000', 61000000.0, 15);

INSERT INTO market_history (date, type_id, type_name, average, volume, highest, lowest, order_count, timestamp) VALUES
  ('2026-11-22 00:00:00.000000', '34',    'Tritanium', 4.7,        900000, 4.9,        4.5,        120, '2026-11-24 12:40:07.205286'),
  ('2026-11-23 00:00:00.000000', '34',    'Tritanium', 4.8,        950000, 5.0,        4.6,        130, '2026-11-24 12:40:07.205286'),
  ('2026-11-24 00:00:00.000000', '34',    'Tritanium', 4.9,        990000, 5.1,        4.7,        125, '2026-11-24 12:40:07.205286'),
  ('2026-11-24 00:00:00.000000', '24702', 'Hurricane', 60500000.0, 3,      61000000.0, 60000000.0, 3,   '2026-11-24 12:40:07.205286');

INSERT INTO jita_prices (type_id, sell_price, buy_price, last_updated) VALUES
  (34,    4.212683591057176, 3.90466724884214, '2026-11-25 06:35:24.744715'),
  (24702, 55000000.0,        52000000.0,       '2026-11-25 06:35:24.744715');

INSERT INTO watchlist VALUES
  (34,    18,  'Tritanium', 'Mineral',              4, 'Material'),
  (24702, 419, 'Hurricane', 'Combat Battlecruiser', 6, 'Ship');

INSERT INTO doctrine_fits (doctrine_name, fit_name, ship_type_id, doctrine_id, fit_id, ship_name, target, market_flag, friendly_name) VALUES
  ('Hurricane Fleet', 'WC Hurricane',    24702, 21, 39, 'Hurricane', 10, 'primary',    'Hurricane'),
  ('Hurricane Fleet', 'WC Hurricane Alt', 24702, 21, 40, 'Hurricane', 5,  'both',       NULL),
  ('冬季飓风',         'Raven',           638,   30, 39, 'Raven',     10, 'deployment', 'Hurricane');

INSERT INTO ship_targets (fit_id, fit_name, ship_id, ship_name, ship_target, created_at) VALUES
  (39, 'WC Hurricane', 24702, 'Hurricane', 20, '2026-05-16 21:41:09');

INSERT INTO doctrines (fit_id, ship_id, ship_name, hulls, type_id, type_name, fit_qty, fits_on_mkt, total_stock, price, avg_vol, days, group_id, group_name, category_id, category_name, timestamp) VALUES
  (39, 24702, 'Hurricane', 15, 24702, 'Hurricane',         1, 15,  15,  61000000.0, 2,  6.0,  419, 'Combat Battlecruiser', 6, 'Ship',   '2026-11-25 07:26:40.898904'),
  (39, 24702, 'Hurricane', 15, 2048,  'Damage Control II', 1, 7.5, 300, 1198900.0,  25, 12.0, 60,  'Damage Control',       7, 'Module', '2026-11-25 07:26:40.898904'),
  (40, 24702, 'Hurricane', 15, 24702, 'Hurricane',         1, 15,  15,  61000000.0, 2,  6.0,  419, 'Combat Battlecruiser', 6, 'Ship',   '2026-11-25 07:26:40.898904'),
  (40, 24702, 'Hurricane', 15, 2048,  'Damage Control II', 2, 150, 300, 1198900.0,  25, 12.0, 60,  'Damage Control',       7, 'Module', '2026-11-25 07:26:40.898904');

INSERT INTO lead_ships (doctrine_name, doctrine_id, lead_ship, fit_id) VALUES
  ('Hurricane Fleet', 21, 24702, 39),
  ('å†¬å­£é£“é£Ž',       30, 24702, 39);

INSERT INTO module_equivalents (equiv_group_id, type_id, type_name) VALUES
  (1, 13984, 'Dark Blood Thermal Armor Hardener'),
  (1, 17838, 'Federation Navy Thermal Armor Hardener');
