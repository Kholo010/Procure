CREATE TABLE response_inbox (
    payload jsonb NOT NULL,
    id uuid GENERATED ALWAYS AS ((payload->>'id')::uuid) STORED PRIMARY KEY,
    business_id uuid GENERATED ALWAYS AS ((payload->>'business_id')::uuid) STORED NOT NULL,
    submission_id uuid GENERATED ALWAYS AS ((payload->>'submission_id')::uuid) STORED NOT NULL,
    UNIQUE (business_id,id),
    FOREIGN KEY (business_id,submission_id) REFERENCES submission_records(business_id,id)
);
CREATE INDEX inbox_pending ON response_inbox(business_id, (payload->>'created_at'))
    WHERE payload->>'processed_at' IS NULL;
ALTER TABLE tender_responses
    ADD COLUMN event_id uuid GENERATED ALWAYS AS ((payload->>'event_id')::uuid) STORED,
    ADD COLUMN workflow_id uuid GENERATED ALWAYS AS ((payload->>'workflow_id')::uuid) STORED,
    ADD COLUMN follow_up_id uuid GENERATED ALWAYS AS ((payload->>'follow_up_id')::uuid) STORED,
    ADD UNIQUE (business_id,event_id),
    ADD FOREIGN KEY (business_id,event_id) REFERENCES response_inbox(business_id,id),
    ADD FOREIGN KEY (business_id,workflow_id) REFERENCES agent_executions(business_id,id),
    ADD FOREIGN KEY (business_id,follow_up_id) REFERENCES agent_executions(business_id,id);
CREATE TABLE notifications (
    payload jsonb NOT NULL,
    id uuid GENERATED ALWAYS AS ((payload->>'id')::uuid) STORED PRIMARY KEY,
    business_id uuid GENERATED ALWAYS AS ((payload->>'business_id')::uuid) STORED NOT NULL,
    response_id uuid GENERATED ALWAYS AS ((payload->>'response_id')::uuid) STORED NOT NULL,
    UNIQUE (business_id,response_id),
    FOREIGN KEY (business_id,response_id) REFERENCES tender_responses(business_id,id)
);
REVOKE ALL ON response_inbox, notifications FROM PUBLIC;
