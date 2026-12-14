-- Preserve complete source documents independently of the derived vector index.
ALTER TABLE knowledge_documents ADD COLUMN content text;
ALTER TABLE knowledge_documents ADD CONSTRAINT knowledge_documents_content_nonempty
    CHECK (content IS NULL OR length(content) > 0);
-- Existing rows are backfilled by index-docs; NULL identifies legacy rows awaiting migration.
-- Technical documentation and retired paths are not user-facing knowledge.
DELETE FROM knowledge_documents
WHERE original_reference = 'README.md' OR original_reference LIKE 'docs/%';
