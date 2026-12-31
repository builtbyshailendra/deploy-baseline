-- One statement gives all tables the same read snapshot. This aggregates
-- every row in memory, so use it only for the small, idle demo database.
SELECT
  (SELECT count(*) FROM service_requests),
  (SELECT count(*) FROM audit_events),
  (SELECT encode(sha256(convert_to(jsonb_agg(r ORDER BY id)::text, 'UTF8')), 'hex')
     FROM service_requests AS r),
  (SELECT encode(sha256(convert_to(jsonb_agg(e ORDER BY id)::text, 'UTF8')), 'hex')
     FROM audit_events AS e),
  (SELECT encode(sha256(convert_to(jsonb_agg(k ORDER BY actor, key)::text, 'UTF8')), 'hex')
     FROM intake_keys AS k);
