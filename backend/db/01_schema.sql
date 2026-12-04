-- TouristShield database schema (PostgreSQL 13+), from SRS Section 4 and the business rules.
CREATE EXTENSION IF NOT EXISTS btree_gist;

CREATE TABLE users (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name           text NOT NULL CHECK (char_length(name) BETWEEN 2 AND 60),
  phone          text NOT NULL UNIQUE CHECK (phone ~ '^01[3-9][0-9]{8}$'),      -- BR-01
  email          text UNIQUE CHECK (email ~ '^[^@\s]+@[^@\s]+\.[^@\s]+$'),
  password_hash  text NOT NULL,                                                 -- bcrypt/Argon2 only (NFR-SEC2)
  role           text NOT NULL CHECK (role IN ('tourist','guide','admin')),
  language       text NOT NULL DEFAULT 'en' CHECK (language IN ('bn','en')),
  status         text NOT NULL DEFAULT 'active' CHECK (status IN ('active','suspended')),
  phone_verified boolean NOT NULL DEFAULT false,
  created_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE guide_profiles (
  user_id             uuid PRIMARY KEY REFERENCES users(id),
  bio                 text CHECK (char_length(bio) <= 1000),
  areas_covered       text[] NOT NULL DEFAULT '{}' CHECK (cardinality(areas_covered) <= 10),
  languages           text[] NOT NULL DEFAULT '{}' CHECK (cardinality(languages) <= 5),
  price_per_day       integer CHECK (price_per_day > 0),                         -- BDT (BR-04)
  experience_years    integer CHECK (experience_years BETWEEN 0 AND 60),
  photo_ref           text,
  verification_status text NOT NULL DEFAULT 'not_submitted' CHECK (verification_status IN
                      ('not_submitted','pending','verified','rejected','more_info_needed','suspended')),
  rating_avg          numeric(2,1) NOT NULL DEFAULT 0,
  review_count        integer NOT NULL DEFAULT 0
);
CREATE INDEX idx_guides_verified ON guide_profiles (verification_status) WHERE verification_status = 'verified';
CREATE INDEX idx_guides_areas ON guide_profiles USING gin (areas_covered);

CREATE TABLE guide_availability (
  guide_id     uuid NOT NULL REFERENCES guide_profiles(user_id),
  available_on date NOT NULL,
  PRIMARY KEY (guide_id, available_on)
);

CREATE TABLE verification_documents (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  guide_id      uuid NOT NULL REFERENCES guide_profiles(user_id),
  doc_type      text NOT NULL CHECK (doc_type IN ('national_id','other_gov_id','selfie')),
  file_ref      text NOT NULL,                       -- path in private encrypted storage, never a public URL (NFR-SEC6)
  submitted_at  timestamptz NOT NULL DEFAULT now(),
  review_status text NOT NULL DEFAULT 'pending' CHECK (review_status IN ('pending','approved','rejected','more_info_needed')),
  reviewed_by   uuid REFERENCES users(id),
  reviewed_at   timestamptz,
  reason        text CHECK (char_length(reason) <= 500),
  CHECK (review_status <> 'rejected' OR reason IS NOT NULL)                       -- BR-21
);

CREATE TABLE bookings (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tourist_id     uuid NOT NULL REFERENCES users(id),
  guide_id       uuid NOT NULL REFERENCES guide_profiles(user_id),
  start_date     date NOT NULL,
  end_date       date NOT NULL,
  group_size     integer NOT NULL CHECK (group_size BETWEEN 1 AND 20),
  estimated_cost integer NOT NULL CHECK (estimated_cost > 0),
  status         text NOT NULL DEFAULT 'requested' CHECK (status IN
                 ('requested','accepted','declined','cancelled','completed','expired')),   -- BR-07
  decline_reason text CHECK (char_length(decline_reason) <= 300),
  created_at     timestamptz NOT NULL DEFAULT now(),
  responded_at   timestamptz,
  CHECK (end_date >= start_date),
  CHECK (end_date - start_date + 1 <= 30),                                        -- inclusive day count, max 30 days
  EXCLUDE USING gist (guide_id WITH =, daterange(start_date, end_date, '[]') WITH &&)
          WHERE (status = 'accepted')                                             -- BR-24 no overlapping accepted bookings
);
CREATE INDEX idx_bookings_tourist ON bookings (tourist_id);
CREATE INDEX idx_bookings_guide ON bookings (guide_id, status);

CREATE TABLE trusted_contacts (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tourist_id     uuid NOT NULL REFERENCES users(id),
  name           text NOT NULL CHECK (char_length(name) BETWEEN 2 AND 60),
  phone          text NOT NULL CHECK (phone ~ '^01[3-9][0-9]{8}$'),
  relation       text NOT NULL CHECK (relation IN ('sister','brother','parent','spouse','friend','other')),
  consent_status text NOT NULL DEFAULT 'pending' CHECK (consent_status IN ('pending','consented','opted_out')),
  created_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tourist_id, phone)
);
CREATE FUNCTION limit_contacts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (SELECT count(*) FROM trusted_contacts WHERE tourist_id = NEW.tourist_id) >= 5 THEN
    RAISE EXCEPTION 'A tourist may have at most 5 trusted contacts (BR-09)';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER trg_limit_contacts BEFORE INSERT ON trusted_contacts FOR EACH ROW EXECUTE FUNCTION limit_contacts();

CREATE TABLE booking_contacts (            -- BR-06: the application must insert at least one row per booking
  booking_id uuid NOT NULL REFERENCES bookings(id),
  contact_id uuid NOT NULL REFERENCES trusted_contacts(id),
  PRIMARY KEY (booking_id, contact_id)
);

CREATE TABLE trips (
  id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  booking_id           uuid NOT NULL UNIQUE REFERENCES bookings(id),
  started_at           timestamptz NOT NULL DEFAULT now(),
  ended_at             timestamptz,
  status               text NOT NULL DEFAULT 'active' CHECK (status IN ('active','completed')),
  check_in_hours       integer NOT NULL DEFAULT 3 CHECK (check_in_hours BETWEEN 1 AND 12),   -- BR-12
  share_location       boolean NOT NULL DEFAULT true,
  tracking_token       text NOT NULL UNIQUE DEFAULT replace(gen_random_uuid()::text, '-', ''),   -- 32 chars, 122 random bits; short so the SMS stays within 160 characters
  tracking_revoked_at  timestamptz,                                                           -- NFR-SEC7
  CHECK (status = 'active' OR ended_at IS NOT NULL)
);

CREATE TABLE location_points (
  id          bigserial PRIMARY KEY,
  trip_id     uuid NOT NULL REFERENCES trips(id),
  latitude    numeric(9,6) NOT NULL CHECK (latitude BETWEEN -90 AND 90),
  longitude   numeric(9,6) NOT NULL CHECK (longitude BETWEEN -180 AND 180),
  accuracy_m  real,
  recorded_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_location_trip_time ON location_points (trip_id, recorded_at DESC);
CREATE FUNCTION purge_old_location_points() RETURNS integer LANGUAGE sql AS $$   -- run daily (SRS Section 7: 30 days)
  WITH d AS (DELETE FROM location_points lp USING trips t
             WHERE lp.trip_id = t.id AND t.ended_at < now() - interval '30 days' RETURNING 1)
  SELECT count(*)::int FROM d $$;

CREATE TABLE check_ins (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  trip_id          uuid NOT NULL REFERENCES trips(id),
  due_at           timestamptz NOT NULL,
  grace_expires_at timestamptz NOT NULL,                       -- due_at + 15 minutes
  confirmed_at     timestamptz,
  status           text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','confirmed','missed','confirmed_late'))
);
CREATE INDEX idx_checkins_due ON check_ins (grace_expires_at) WHERE status = 'pending';   -- scheduler query (UC-07)

CREATE TABLE sos_events (
  id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  trip_id         uuid NOT NULL UNIQUE REFERENCES trips(id),   -- at most one SOS per trip (SRS Section 4)
  triggered_at    timestamptz NOT NULL DEFAULT now(),
  last_latitude   numeric(9,6),
  last_longitude  numeric(9,6),
  status          text NOT NULL DEFAULT 'triggered' CHECK (status IN ('triggered','notified','resolved')),
  resolved_by     uuid REFERENCES users(id),
  resolved_at     timestamptz,
  resolution_note text CHECK (char_length(resolution_note) <= 500)
);

CREATE TABLE reviews (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  booking_id  uuid NOT NULL UNIQUE REFERENCES bookings(id),    -- BR-25 one review per booking
  guide_id    uuid NOT NULL REFERENCES guide_profiles(user_id),
  tourist_id  uuid NOT NULL REFERENCES users(id),
  rating      integer NOT NULL CHECK (rating BETWEEN 1 AND 5),
  comment     text CHECK (char_length(comment) <= 1000),
  guide_reply text CHECK (char_length(guide_reply) <= 500),    -- BR-27 one reply per review
  status      text NOT NULL DEFAULT 'published' CHECK (status IN ('published','pending_moderation','removed')),
  created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE reports (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  reporter_id uuid NOT NULL REFERENCES users(id),
  guide_id   uuid REFERENCES guide_profiles(user_id),
  review_id  uuid REFERENCES reviews(id),
  reason     text NOT NULL CHECK (reason IN ('overcharging','unsafe_behaviour','fake_identity','other')),
  details    text CHECK (char_length(details) <= 1000),
  status     text NOT NULL DEFAULT 'open' CHECK (status IN ('open','dismissed','actioned')),
  handled_by uuid REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (guide_id IS NOT NULL OR review_id IS NOT NULL)
);

CREATE TABLE notifications (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id    uuid REFERENCES users(id),
  contact_id uuid REFERENCES trusted_contacts(id),
  channel    text NOT NULL CHECK (channel IN ('sms','email','in_app')),
  content    text NOT NULL,
  status     text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','sent','delivered','failed')),
  attempts   integer NOT NULL DEFAULT 0 CHECK (attempts <= 3),          -- retry up to 3 times
  sent_at    timestamptz,
  CHECK ((user_id IS NOT NULL)::int + (contact_id IS NOT NULL)::int = 1)
);

CREATE TABLE consents (                                                  -- NFR-SEC11
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id    uuid NOT NULL REFERENCES users(id),
  kind       text NOT NULL CHECK (kind IN ('location','sms_contact','terms')),
  granted_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE audit_logs (
  id          bigserial PRIMARY KEY,
  actor_id    uuid NOT NULL REFERENCES users(id),
  action      text NOT NULL,
  target_type text NOT NULL,
  target_id   text NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE FUNCTION audit_is_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'audit_logs is append-only (NFR-SEC9)'; END $$;
CREATE TRIGGER trg_audit_no_change BEFORE UPDATE OR DELETE ON audit_logs FOR EACH ROW EXECUTE FUNCTION audit_is_append_only();
