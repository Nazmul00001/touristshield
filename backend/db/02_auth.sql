-- Step 2: sign-up, OTP and sessions
ALTER TABLE users
  ADD COLUMN failed_logins integer NOT NULL DEFAULT 0,
  ADD COLUMN locked_until  timestamptz;                       -- NFR-SEC4: lock 15 min after 5 failed logins

CREATE TABLE otp_codes (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id      uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  code_hash    text NOT NULL,                                 -- the 6-digit code is never stored in clear
  created_at   timestamptz NOT NULL DEFAULT now(),
  expires_at   timestamptz NOT NULL,                          -- BR-02: valid 5 minutes
  attempts     integer NOT NULL DEFAULT 0,                    -- BR-02: at most 5 attempts
  locked_until timestamptz,                                   -- UC-01 AF1: blocked 15 minutes after 5 wrong tries
  used_at      timestamptz
);
CREATE INDEX idx_otp_user ON otp_codes (user_id, created_at DESC);

CREATE TABLE sessions (
  token_hash   text PRIMARY KEY,                              -- only the SHA-256 of the token is stored
  user_id      uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at   timestamptz NOT NULL DEFAULT now(),
  last_seen_at timestamptz NOT NULL DEFAULT now()             -- NFR-SEC4: expire after 30 min of inactivity
);
CREATE INDEX idx_sessions_user ON sessions (user_id);
