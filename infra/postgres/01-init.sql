CREATE EXTENSION IF NOT EXISTS vector;
\getenv app_password DB_PASSWORD
CREATE ROLE tenderpilot LOGIN PASSWORD :'app_password';
CREATE SCHEMA tenderpilot AUTHORIZATION tenderpilot;
ALTER ROLE tenderpilot SET search_path TO tenderpilot, public;
