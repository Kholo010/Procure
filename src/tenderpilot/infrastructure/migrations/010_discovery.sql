UPDATE tender_opportunities SET payload = '{
  "description":null,"published_at":null,"location":null,"document_urls":[],
  "submission_instructions":null,"eligibility_criteria":null,"mandatory_requirements":[],
  "optional_requirements":[],"release_date":null,"ocid":null
}'::jsonb || payload;
