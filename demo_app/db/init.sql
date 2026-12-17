BEGIN;

CREATE ROLE catalog_api LOGIN NOSUPERUSER PASSWORD 'catalog_api_local' CONNECTION LIMIT 5;
CREATE ROLE catalog_reader LOGIN NOSUPERUSER PASSWORD 'catalog_reader_local' CONNECTION LIMIT 2;

REVOKE CONNECT ON DATABASE catalog FROM PUBLIC;
GRANT CONNECT ON DATABASE catalog TO catalog_api, catalog_reader;

CREATE TABLE items (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 120)
);

INSERT INTO items (name) VALUES ('Notebook'), ('Pencil');
GRANT SELECT, INSERT ON items TO catalog_api;

COMMIT;
