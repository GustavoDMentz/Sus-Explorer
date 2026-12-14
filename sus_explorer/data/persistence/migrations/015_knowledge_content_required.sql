-- Existing deployments can backfill legacy rows with index-docs before validation.
ALTER TABLE knowledge_documents ADD CONSTRAINT knowledge_documents_content_required
    CHECK (content IS NOT NULL) NOT VALID;
