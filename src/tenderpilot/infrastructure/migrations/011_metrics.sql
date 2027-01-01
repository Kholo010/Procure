CREATE TABLE invocation_metrics (
    payload jsonb NOT NULL,
    id uuid GENERATED ALWAYS AS ((payload->>'id')::uuid) STORED PRIMARY KEY,
    business_id uuid GENERATED ALWAYS AS ((payload->>'business_id')::uuid) STORED NOT NULL,
    execution_id uuid GENERATED ALWAYS AS ((payload->>'execution_id')::uuid) STORED NOT NULL,
    FOREIGN KEY (business_id, execution_id) REFERENCES agent_executions(business_id, id)
);
CREATE INDEX invocation_scope ON invocation_metrics (business_id, execution_id);
