-- Upstream DDL of the SDE database (sdelite2), copied from a pulled replica on 2026-12-31: only the
-- table the API reads.

CREATE TABLE sdetypes (
    typeID INTEGER PRIMARY KEY NOT NULL,
    typeName TEXT,
    groupID INTEGER,
    groupName TEXT,
    categoryID INTEGER,
    categoryName TEXT,
    volume REAL,
    metaGroupID INTEGER,
    metaGroupName TEXT,
    published INTEGER,
    repackagedVolume REAL
, is_buildable INTEGER);
