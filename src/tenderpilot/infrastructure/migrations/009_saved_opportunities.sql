CREATE TABLE saved_opportunities (
    business_id uuid NOT NULL,
    opportunity_id uuid NOT NULL,
    saved_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (business_id, opportunity_id),
    FOREIGN KEY (business_id, opportunity_id)
        REFERENCES tender_opportunities (business_id, id) ON DELETE CASCADE
);
REVOKE ALL ON saved_opportunities FROM PUBLIC;
