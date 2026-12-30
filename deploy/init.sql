\set ON_ERROR_STOP on
\getenv app_password APP_DB_PASSWORD
CREATE ROLE spectrum LOGIN PASSWORD :'app_password';
GRANT CONNECT ON DATABASE spectrum TO spectrum;
GRANT USAGE, CREATE ON SCHEMA public TO spectrum;
