-- Read-only access to the deploy history, for the investigator.
\getenv reader_password DEMO_READER_PASSWORD
CREATE ROLE investigator_reader LOGIN PASSWORD :'reader_password';
ALTER ROLE investigator_reader SET statement_timeout = '5s';
GRANT SELECT ON deploys TO investigator_reader;
-- Every user has this right by default.
REVOKE TEMPORARY ON DATABASE demo FROM PUBLIC;
