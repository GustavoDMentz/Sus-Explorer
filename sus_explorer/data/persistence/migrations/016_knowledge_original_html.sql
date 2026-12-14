-- Official HTML is retained with the canonical Markdown document, not on disk.
ALTER TABLE knowledge_documents ADD COLUMN original_html bytea;
ALTER TABLE knowledge_documents ADD CONSTRAINT knowledge_original_html_nonempty
    CHECK (original_html IS NULL OR octet_length(original_html) > 0);
