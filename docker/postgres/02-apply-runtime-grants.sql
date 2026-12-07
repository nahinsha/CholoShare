\getenv app_user DB_APP_USER
\getenv database_name POSTGRES_DB

GRANT CONNECT ON DATABASE :"database_name" TO :"app_user";
GRANT USAGE ON SCHEMA public TO :"app_user";

GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA public TO :"app_user";
REVOKE DELETE, TRUNCATE ON ALL TABLES IN SCHEMA public FROM :"app_user";

GRANT DELETE ON TABLE
  security_event,
  notification,
  otp_challenge,
  login_ip_state,
  rate_limit_counter,
  gender_change_history,
  ride_location_sample
TO :"app_user";

REVOKE UPDATE, DELETE, TRUNCATE ON TABLE admin_audit_log, ride_status_history FROM :"app_user";

GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO :"app_user";
