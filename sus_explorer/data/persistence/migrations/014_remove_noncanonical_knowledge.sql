-- Retire technical documentation and historical path aliases from user RAG.
-- Canonical legal documents are imported from versioned source files after migration.
DELETE FROM knowledge_documents
WHERE original_reference NOT LIKE 'data/knowledge/legislation/%';
