CREATE UNIQUE INDEX execution_thread ON agent_executions (business_id, (payload->>'thread_id'));
CREATE UNIQUE INDEX execution_application ON agent_executions (business_id, application_id)
    WHERE application_id IS NOT NULL AND payload->>'agent'='supervisor';
CREATE INDEX execution_timeline ON agent_events (business_id, execution_id, (payload->>'created_at'));
