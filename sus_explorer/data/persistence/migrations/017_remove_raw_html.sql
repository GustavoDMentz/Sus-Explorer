-- The curated legal text and source fingerprint are sufficient for RAG provenance.
ALTER TABLE knowledge_documents DROP CONSTRAINT knowledge_original_html_nonempty;
ALTER TABLE knowledge_documents DROP COLUMN original_html;
