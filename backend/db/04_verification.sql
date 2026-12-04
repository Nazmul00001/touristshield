-- Step 5: guide profile, document storage and verification review
ALTER TABLE verification_documents ADD COLUMN mime text NOT NULL DEFAULT 'image/jpeg';
CREATE UNIQUE INDEX uq_one_doc_per_type ON verification_documents (guide_id, doc_type);   -- a re-upload replaces the old file
CREATE INDEX idx_verif_pending ON verification_documents (submitted_at) WHERE review_status = 'pending';
