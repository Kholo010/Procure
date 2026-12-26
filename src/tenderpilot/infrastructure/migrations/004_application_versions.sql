CREATE TABLE application_versions (
    payload jsonb NOT NULL,
    id uuid GENERATED ALWAYS AS ((payload->>'id')::uuid) STORED PRIMARY KEY,
    business_id uuid GENERATED ALWAYS AS ((payload->>'business_id')::uuid) STORED NOT NULL,
    application_id uuid GENERATED ALWAYS AS ((payload->>'application_id')::uuid) STORED NOT NULL,
    revision integer GENERATED ALWAYS AS ((payload->>'revision')::integer) STORED NOT NULL,
    UNIQUE (business_id, id),
    UNIQUE (business_id, application_id, revision),
    FOREIGN KEY (business_id, application_id) REFERENCES tender_applications(business_id, id)
);
CREATE TABLE application_archives (
    business_id uuid NOT NULL,
    version_id uuid NOT NULL,
    content bytea NOT NULL,
    PRIMARY KEY (business_id,version_id),
    FOREIGN KEY (business_id,version_id) REFERENCES application_versions(business_id,id)
);
REVOKE ALL ON application_archives, application_versions FROM PUBLIC;
