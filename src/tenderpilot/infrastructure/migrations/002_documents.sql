CREATE UNIQUE INDEX document_hash ON supporting_documents (business_id, (payload->>'sha256'));
CREATE UNIQUE INDEX current_document ON supporting_documents (business_id, lower(payload->>'name'))
    WHERE payload->>'superseded' = 'false' AND payload->>'sha256' IS NOT NULL;

CREATE TABLE document_files (
    business_id uuid NOT NULL,
    document_id uuid NOT NULL,
    original bytea NOT NULL,
    PRIMARY KEY (business_id, document_id),
    FOREIGN KEY (business_id, document_id) REFERENCES supporting_documents(business_id, id)
        ON DELETE CASCADE
);

CREATE TABLE document_chunks (
    business_id uuid NOT NULL,
    document_id uuid NOT NULL,
    ordinal integer NOT NULL,
    page integer CHECK (page > 0),
    content text NOT NULL,
    embedding vector(1536) NOT NULL,
    PRIMARY KEY (business_id, document_id, ordinal),
    FOREIGN KEY (business_id, document_id) REFERENCES document_files(business_id, document_id)
        ON DELETE CASCADE
);
REVOKE ALL ON document_files, document_chunks FROM PUBLIC;
