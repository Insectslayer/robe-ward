-- Small key/value store for app state (e.g. the locale the FTS index was built in).
CREATE TABLE app_meta (
    key    TEXT PRIMARY KEY,
    value  TEXT
);
