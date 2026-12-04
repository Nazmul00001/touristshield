-- Step 4: trips, check-in escalation, SOS and notification tracking
ALTER TABLE check_ins
  ADD COLUMN reminder_sent_at timestamptz,
  ADD COLUMN escalated_at     timestamptz;
ALTER TABLE notifications
  ADD COLUMN trip_id uuid REFERENCES trips(id),
  ADD COLUMN kind    text;                 -- trip_start, reminder, missed_checkin, safe, trip_end, sos, sos_resolved, admin_alert
CREATE INDEX idx_notifications_trip ON notifications (trip_id, kind);
