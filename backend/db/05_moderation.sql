-- Step 6: reviews, reports and moderation
ALTER TABLE reports
  ADD COLUMN booking_id uuid REFERENCES bookings(id),
  ADD COLUMN note       text CHECK (char_length(note) <= 500);
CREATE UNIQUE INDEX uq_report_per_booking ON reports (reporter_id, booking_id) WHERE booking_id IS NOT NULL AND status = 'open';
CREATE UNIQUE INDEX uq_flag_per_review    ON reports (reporter_id, review_id)  WHERE review_id  IS NOT NULL;
ALTER TABLE audit_logs ADD COLUMN details text;          -- BR-28: a suspension reason is recorded in the audit log
CREATE INDEX idx_reviews_status ON reviews (status);
