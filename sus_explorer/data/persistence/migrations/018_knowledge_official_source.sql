-- Keep the exact government response alongside every indexed legal version.
ALTER TABLE knowledge_documents ADD COLUMN original_bytes bytea;
ALTER TABLE knowledge_documents ADD COLUMN original_sha256 char(64);
ALTER TABLE knowledge_documents ADD CONSTRAINT knowledge_original_pair
    CHECK ((original_bytes IS NULL) = (original_sha256 IS NULL));
CREATE INDEX knowledge_documents_source_version_idx
    ON knowledge_documents ((metadata->>'norm_id'), source);
