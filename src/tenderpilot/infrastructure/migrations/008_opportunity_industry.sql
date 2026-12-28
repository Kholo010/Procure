UPDATE tender_opportunities SET payload = payload || '{"industry":null}'::jsonb
WHERE NOT (payload ? 'industry');
