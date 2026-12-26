CREATE TABLE business_profiles (
    payload jsonb NOT NULL,
    id uuid GENERATED ALWAYS AS ((payload->>'id')::uuid) STORED PRIMARY KEY
);

CREATE TABLE supporting_documents (
    payload jsonb NOT NULL,
    id uuid GENERATED ALWAYS AS ((payload->>'id')::uuid) STORED PRIMARY KEY,
    business_id uuid GENERATED ALWAYS AS ((payload->>'business_id')::uuid) STORED NOT NULL REFERENCES business_profiles(id),
    UNIQUE (business_id, id)
);

CREATE TABLE tender_opportunities (
    payload jsonb NOT NULL,
    id uuid GENERATED ALWAYS AS ((payload->>'id')::uuid) STORED PRIMARY KEY,
    business_id uuid GENERATED ALWAYS AS ((payload->>'business_id')::uuid) STORED NOT NULL REFERENCES business_profiles(id),
    UNIQUE (business_id, id)
);

CREATE TABLE tender_requirements (
    payload jsonb NOT NULL,
    id uuid GENERATED ALWAYS AS ((payload->>'id')::uuid) STORED PRIMARY KEY,
    business_id uuid GENERATED ALWAYS AS ((payload->>'business_id')::uuid) STORED NOT NULL REFERENCES business_profiles(id),
    UNIQUE (business_id, id),
    opportunity_id uuid GENERATED ALWAYS AS ((payload->>'opportunity_id')::uuid) STORED NOT NULL,
    FOREIGN KEY (business_id, opportunity_id) REFERENCES tender_opportunities(business_id, id)
);

CREATE TABLE eligibility_assessments (
    payload jsonb NOT NULL,
    id uuid GENERATED ALWAYS AS ((payload->>'id')::uuid) STORED PRIMARY KEY,
    business_id uuid GENERATED ALWAYS AS ((payload->>'business_id')::uuid) STORED NOT NULL REFERENCES business_profiles(id),
    UNIQUE (business_id, id),
    requirement_id uuid GENERATED ALWAYS AS ((payload->>'requirement_id')::uuid) STORED NOT NULL,
    FOREIGN KEY (business_id, requirement_id) REFERENCES tender_requirements(business_id, id),
    document_id uuid GENERATED ALWAYS AS ((payload->>'document_id')::uuid) STORED,
    FOREIGN KEY (business_id, document_id) REFERENCES supporting_documents(business_id, id)
);

CREATE TABLE tender_applications (
    payload jsonb NOT NULL,
    id uuid GENERATED ALWAYS AS ((payload->>'id')::uuid) STORED PRIMARY KEY,
    business_id uuid GENERATED ALWAYS AS ((payload->>'business_id')::uuid) STORED NOT NULL REFERENCES business_profiles(id),
    UNIQUE (business_id, id),
    opportunity_id uuid GENERATED ALWAYS AS ((payload->>'opportunity_id')::uuid) STORED NOT NULL,
    FOREIGN KEY (business_id, opportunity_id) REFERENCES tender_opportunities(business_id, id),
    package_version integer GENERATED ALWAYS AS ((payload->>'package_version')::integer) STORED NOT NULL,
    UNIQUE (business_id, id, package_version)
);

CREATE TABLE approval_requests (
    payload jsonb NOT NULL,
    id uuid GENERATED ALWAYS AS ((payload->>'id')::uuid) STORED PRIMARY KEY,
    business_id uuid GENERATED ALWAYS AS ((payload->>'business_id')::uuid) STORED NOT NULL REFERENCES business_profiles(id),
    UNIQUE (business_id, id),
    application_id uuid GENERATED ALWAYS AS ((payload->>'application_id')::uuid) STORED NOT NULL,
    FOREIGN KEY (business_id, application_id) REFERENCES tender_applications(business_id, id),
    package_version integer GENERATED ALWAYS AS ((payload->>'package_version')::integer) STORED NOT NULL,
    package_digest text GENERATED ALWAYS AS (payload->>'package_digest') STORED NOT NULL,
    decision text GENERATED ALWAYS AS (payload->>'status') STORED NOT NULL,
    UNIQUE (business_id, id, application_id, package_version, package_digest, decision)
);

CREATE TABLE agent_executions (
    payload jsonb NOT NULL,
    id uuid GENERATED ALWAYS AS ((payload->>'id')::uuid) STORED PRIMARY KEY,
    business_id uuid GENERATED ALWAYS AS ((payload->>'business_id')::uuid) STORED NOT NULL REFERENCES business_profiles(id),
    UNIQUE (business_id, id),
    application_id uuid GENERATED ALWAYS AS ((payload->>'application_id')::uuid) STORED,
    FOREIGN KEY (business_id, application_id) REFERENCES tender_applications(business_id, id)
);

CREATE TABLE agent_events (
    payload jsonb NOT NULL,
    id uuid GENERATED ALWAYS AS ((payload->>'id')::uuid) STORED PRIMARY KEY,
    business_id uuid GENERATED ALWAYS AS ((payload->>'business_id')::uuid) STORED NOT NULL REFERENCES business_profiles(id),
    UNIQUE (business_id, id),
    execution_id uuid GENERATED ALWAYS AS ((payload->>'execution_id')::uuid) STORED NOT NULL,
    FOREIGN KEY (business_id, execution_id) REFERENCES agent_executions(business_id, id)
);

CREATE TABLE submission_records (
    payload jsonb NOT NULL,
    id uuid GENERATED ALWAYS AS ((payload->>'id')::uuid) STORED PRIMARY KEY,
    business_id uuid GENERATED ALWAYS AS ((payload->>'business_id')::uuid) STORED NOT NULL REFERENCES business_profiles(id),
    UNIQUE (business_id, id),
    approval_id uuid GENERATED ALWAYS AS ((payload->>'approval_id')::uuid) STORED NOT NULL,
    FOREIGN KEY (business_id, approval_id) REFERENCES approval_requests(business_id, id),
    application_id uuid GENERATED ALWAYS AS ((payload->>'application_id')::uuid) STORED NOT NULL,
    FOREIGN KEY (business_id, application_id) REFERENCES tender_applications(business_id, id),
    package_version integer GENERATED ALWAYS AS ((payload->>'package_version')::integer) STORED NOT NULL,
    package_digest text GENERATED ALWAYS AS (payload->>'package_digest') STORED NOT NULL,
    decision text GENERATED ALWAYS AS ('approved'::text) STORED,
    FOREIGN KEY (business_id, application_id, package_version)
        REFERENCES tender_applications(business_id, id, package_version),
    FOREIGN KEY (business_id, approval_id, application_id, package_version, package_digest, decision)
        REFERENCES approval_requests(business_id, id, application_id, package_version, package_digest, decision),
    UNIQUE (business_id, application_id, package_version)
);

CREATE TABLE tender_responses (
    payload jsonb NOT NULL,
    id uuid GENERATED ALWAYS AS ((payload->>'id')::uuid) STORED PRIMARY KEY,
    business_id uuid GENERATED ALWAYS AS ((payload->>'business_id')::uuid) STORED NOT NULL REFERENCES business_profiles(id),
    UNIQUE (business_id, id),
    submission_id uuid GENERATED ALWAYS AS ((payload->>'submission_id')::uuid) STORED NOT NULL,
    FOREIGN KEY (business_id, submission_id) REFERENCES submission_records(business_id, id)
);
