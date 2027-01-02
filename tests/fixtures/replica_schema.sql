-- DDL for the replica tables the API reads, copied verbatim from sqlite_master of
-- wcmktnewkeep.db on 2026-11-25. mkts_backend owns this schema; re-copy it when upstream changes.

CREATE TABLE doctrine_fits (id INTEGER PRIMARY KEY AUTOINCREMENT, doctrine_name TEXT, fit_name TEXT, ship_type_id INTEGER, doctrine_id INTEGER, fit_id INTEGER, ship_name TEXT, target INTEGER, market_flag TEXT, friendly_name TEXT DEFAULT NULL);

CREATE TABLE "doctrines" (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    fit_id INTEGER,
                    ship_id INTEGER,
                    ship_name TEXT,
                    hulls INTEGER,
                    type_id INTEGER,
                    type_name TEXT,
                    fit_qty INTEGER,
                    fits_on_mkt INTEGER,
                    total_stock INTEGER,
                    price FLOAT,
                    avg_vol INTEGER,
                    days FLOAT,
                    group_id INTEGER,
                    group_name TEXT,
                    category_id INTEGER,
                    category_name TEXT,
                    timestamp TEXT
                );

CREATE TABLE jita_prices (
                    type_id INTEGER PRIMARY KEY,
                    sell_price REAL,
                    buy_price REAL,
                    last_updated TEXT
                );

CREATE TABLE lead_ships (id INTEGER PRIMARY KEY AUTOINCREMENT, doctrine_name TEXT, doctrine_id INTEGER, lead_ship INTEGER, fit_id INTEGER);

CREATE TABLE market_history (
                        date DATETIME NOT NULL,
                        type_id VARCHAR(10) NOT NULL,
                        type_name VARCHAR(100) NOT NULL,
                        average FLOAT NOT NULL,
                        volume INTEGER NOT NULL,
                        highest FLOAT NOT NULL,
                        lowest FLOAT NOT NULL,
                        order_count INTEGER NOT NULL,
                        timestamp DATETIME NOT NULL,
                        PRIMARY KEY (date, type_id)
                    );

CREATE INDEX ix_market_history_type_id_date ON market_history (type_id, date);

CREATE TABLE marketorders (
	order_id INTEGER NOT NULL, 
	is_buy_order BOOLEAN, 
	type_id INTEGER, 
	type_name VARCHAR, 
	duration INTEGER, 
	issued DATETIME, 
	price FLOAT, 
	volume_remain INTEGER, 
	PRIMARY KEY (order_id)
);

CREATE TABLE "marketstats" (
	type_id INTEGER NOT NULL, 
	total_volume_remain INTEGER NOT NULL, 
	min_price FLOAT NOT NULL, 
	price FLOAT NOT NULL, 
	avg_price FLOAT NOT NULL, 
	avg_volume FLOAT NOT NULL, 
	group_id INTEGER NOT NULL, 
	type_name VARCHAR NOT NULL, 
	group_name VARCHAR NOT NULL, 
	category_id INTEGER NOT NULL, 
	category_name VARCHAR NOT NULL, 
	days_remaining FLOAT NOT NULL, 
	last_update DATETIME NOT NULL, 
	PRIMARY KEY (type_id)
);

-- Copied on 2026-12-31.
CREATE TABLE module_equivalents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            equiv_group_id INTEGER NOT NULL,
            type_id INTEGER NOT NULL,
            type_name VARCHAR(255) NOT NULL
        );

CREATE TABLE ship_targets (
	fit_id INTEGER NOT NULL, 
	fit_name VARCHAR NOT NULL, 
	ship_id INTEGER NOT NULL, 
	ship_name VARCHAR NOT NULL, 
	ship_target INTEGER NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (fit_id)
);

CREATE TABLE updatelog (table_name VARCHAR NOT NULL, timestamp DATETIME NOT NULL, PRIMARY KEY (table_name));

CREATE TABLE "watchlist" (
	type_id INTEGER NOT NULL, 
	group_id INTEGER NOT NULL, 
	type_name VARCHAR NOT NULL, 
	group_name VARCHAR NOT NULL, 
	category_id INTEGER NOT NULL, 
	category_name VARCHAR NOT NULL, 
	PRIMARY KEY (type_id)
);
