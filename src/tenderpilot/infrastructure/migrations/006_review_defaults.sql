-- Optimistic updates compare the entire JSON payload against the hydrated model.
UPDATE business_profiles SET payload = payload || '{"unverified_fields":[]}'::jsonb
WHERE NOT (payload ? 'unverified_fields');

UPDATE eligibility_assessments SET payload = payload || '{"superseded":false}'::jsonb
WHERE NOT (payload ? 'superseded');
