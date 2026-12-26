CREATE TABLE human_requests (
    payload jsonb NOT NULL,
    id uuid GENERATED ALWAYS AS ((payload->>'id')::uuid) STORED PRIMARY KEY,
    business_id uuid GENERATED ALWAYS AS ((payload->>'business_id')::uuid) STORED NOT NULL,
    workflow_id uuid GENERATED ALWAYS AS ((payload#>>'{context,workflow_id}')::uuid) STORED NOT NULL,
    tender_id uuid GENERATED ALWAYS AS ((payload#>>'{context,tender_id}')::uuid) STORED,
    version_id uuid GENERATED ALWAYS AS ((payload#>>'{context,version_id}')::uuid) STORED,
    FOREIGN KEY (business_id,workflow_id) REFERENCES agent_executions(business_id,id),
    FOREIGN KEY (business_id,tender_id) REFERENCES tender_opportunities(business_id,id),
    FOREIGN KEY (business_id,version_id) REFERENCES application_versions(business_id,id)
);
CREATE INDEX workflow_requests ON human_requests (business_id,workflow_id);
CREATE TABLE submission_operations (
    payload jsonb NOT NULL,
    id uuid GENERATED ALWAYS AS ((payload->>'id')::uuid) STORED PRIMARY KEY,
    business_id uuid GENERATED ALWAYS AS ((payload->>'business_id')::uuid) STORED NOT NULL,
    application_id uuid GENERATED ALWAYS AS ((payload->>'application_id')::uuid) STORED NOT NULL,
    version_id uuid GENERATED ALWAYS AS ((payload->>'version_id')::uuid) STORED NOT NULL,
    approval_id uuid GENERATED ALWAYS AS ((payload->>'approval_id')::uuid) STORED NOT NULL,
    UNIQUE (business_id,version_id),
    FOREIGN KEY (business_id,application_id) REFERENCES tender_applications(business_id,id),
    FOREIGN KEY (business_id,version_id) REFERENCES application_versions(business_id,id),
    FOREIGN KEY (business_id,approval_id) REFERENCES approval_requests(business_id,id)
);
REVOKE ALL ON human_requests, submission_operations FROM PUBLIC;
