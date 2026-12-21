-- =====================================================================
-- Засъя (zasya.db) — үндсэн 10 хүснэгт, анхны өгөгдөл
-- SQLite 3 · хувилбар 1.0 · 2026-12-14
-- Боловсруулсан: Д.Төгөлдөр, А.Цэцэнбилэг, Э.Ивээл
-- Захиалагч: Бенекрафт ХХК
-- Ажиллуулах: sqlite3 zasya.db < zasya.sql
-- Өгөгдлийн сангийн тодорхойлолт 1.0-ийн 4.1, 4.2-той ижил.
-- =====================================================================

-- Дахин ажиллуулахад хуучин хүснэгтийг устгана (хамааралтай нь эхэлж).
PRAGMA foreign_keys = OFF;
DROP TABLE IF EXISTS photo_flags;
DROP TABLE IF EXISTS issue_flags;
DROP TABLE IF EXISTS fix_claims;
DROP TABLE IF EXISTS account_likes;
DROP TABLE IF EXISTS reports;
DROP TABLE IF EXISTS issue_tags;
DROP TABLE IF EXISTS issues;
DROP TABLE IF EXISTS auth_tokens;
DROP TABLE IF EXISTS sessions;
DROP TABLE IF EXISTS users;

PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

BEGIN;

CREATE TABLE users (
  id                INTEGER PRIMARY KEY AUTOINCREMENT,
  username          TEXT    NOT NULL,
  username_key      TEXT    NOT NULL UNIQUE,
  email             TEXT    NOT NULL,
  email_key         TEXT    NOT NULL UNIQUE,
  password_hash     TEXT    NOT NULL,
  role              TEXT    NOT NULL DEFAULT 'user'
                    CHECK (role IN ('user', 'moderator')),
  email_verified    INTEGER NOT NULL DEFAULT 0,
  banned            INTEGER NOT NULL DEFAULT 0,
  terms_accepted_at TEXT,
  created_at        TEXT    NOT NULL
);

CREATE TABLE sessions (
  id         INTEGER PRIMARY KEY,
  token_hash TEXT    NOT NULL UNIQUE,
  user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  kind       TEXT    NOT NULL CHECK (kind IN ('web', 'app')),
  scope      TEXT    CHECK (scope IN ('app', 'user', 'moderator')),
  created_at TEXT    NOT NULL,
  expires_at TEXT    NOT NULL
);

CREATE TABLE auth_tokens (
  id         INTEGER PRIMARY KEY,
  user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  purpose    TEXT    NOT NULL
             CHECK (purpose IN ('verify_email', 'reset_password')),
  token_hash TEXT    NOT NULL UNIQUE,
  created_at TEXT    NOT NULL,
  expires_at TEXT    NOT NULL,
  used_at    TEXT
);

CREATE TABLE issues (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  lat          REAL    NOT NULL,
  lng          REAL    NOT NULL,
  province     TEXT    NOT NULL,
  district     TEXT,
  status       TEXT    NOT NULL DEFAULT 'open'
               CHECK (status IN ('open', 'fixed')),
  report_count INTEGER NOT NULL DEFAULT 0,
  like_count   INTEGER NOT NULL DEFAULT 0,
  fix_pending  INTEGER NOT NULL DEFAULT 0,
  hidden       INTEGER NOT NULL DEFAULT 0,
  cover_photo  TEXT,
  created_at   TEXT    NOT NULL,
  updated_at   TEXT    NOT NULL,
  fixed_at     TEXT
);

CREATE TABLE issue_tags (
  issue_id INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
  tag      TEXT    NOT NULL,
  PRIMARY KEY (issue_id, tag)
);

CREATE TABLE reports (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  issue_id      INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
  user_id       INTEGER REFERENCES users(id) ON DELETE SET NULL,
  photo         TEXT    NOT NULL,
  thumb         TEXT,
  description   TEXT    NOT NULL DEFAULT '',
  tags          TEXT    NOT NULL DEFAULT '',
  lat           REAL    NOT NULL,
  lng           REAL    NOT NULL,
  accuracy      REAL,
  device_id     TEXT    NOT NULL,
  hidden        INTEGER NOT NULL DEFAULT 0,
  hidden_reason TEXT,
  created_at    TEXT    NOT NULL
);

CREATE TABLE account_likes (
  issue_id   INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
  user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at TEXT    NOT NULL,
  PRIMARY KEY (issue_id, user_id)
);

CREATE TABLE fix_claims (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  issue_id      INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
  user_id       INTEGER REFERENCES users(id) ON DELETE SET NULL,
  photo         TEXT    NOT NULL DEFAULT '',
  lat           REAL    NOT NULL,
  lng           REAL    NOT NULL,
  distance_m    REAL    NOT NULL DEFAULT 0,
  status        TEXT    NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'approved', 'rejected', 'reopened')),
  reject_reason TEXT    CHECK (reject_reason IS NULL OR reject_reason IN
                ('not_fixed', 'different_place', 'unclear', 'inappropriate')),
  moderator_id  INTEGER REFERENCES users(id) ON DELETE SET NULL,
  reviewed_at   TEXT,
  created_at    TEXT    NOT NULL
);

CREATE TABLE issue_flags (
  issue_id   INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
  device_id  TEXT    NOT NULL,
  reason     TEXT    NOT NULL,
  created_at TEXT    NOT NULL,
  kept       INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (issue_id, device_id)
);

CREATE TABLE photo_flags (
  report_id  INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
  device_id  TEXT    NOT NULL,
  reason     TEXT    NOT NULL,
  created_at TEXT    NOT NULL,
  PRIMARY KEY (report_id, device_id)
);

CREATE INDEX idx_sessions_user      ON sessions(user_id);
CREATE INDEX idx_auth_tokens_user   ON auth_tokens(user_id, purpose);
CREATE INDEX idx_issues_latlng      ON issues(lat, lng);
CREATE INDEX idx_tags_tag           ON issue_tags(tag);
CREATE INDEX idx_reports_issue      ON reports(issue_id);
CREATE INDEX idx_reports_user       ON reports(user_id);
CREATE INDEX idx_account_likes_user ON account_likes(user_id);
CREATE INDEX idx_fix_claims_issue   ON fix_claims(issue_id, status);
CREATE INDEX idx_fix_claims_user    ON fix_claims(user_id, created_at);
-- Нэг асуудалд хүлээгдэж буй засварын зураг нэгээс олон байж болохгүй:
CREATE UNIQUE INDEX idx_fix_claims_one_pending
  ON fix_claims(issue_id) WHERE status = 'pending';

-- ------------------------------------------------------- анхны өгөгдөл

-- Бүх хэрэглэгчийн анхны нууц үг: zasya2026 (PBKDF2-SHA256, 600 000 давталт).
INSERT INTO users (id, username, username_key, email, email_key, password_hash,
                   role, email_verified, banned, terms_accepted_at, created_at) VALUES
  (1, 'Bat.Khyanagch', 'bat.khyanagch', 'moderator@example.com', 'moderator@example.com', 'pbkdf2_sha256$600000$p9SzqmmzT/D4Yw5pr3fa1g==$ThpeD+/E0DaiHVfdj7X463zd+RERmnIE+yZWKlOMwbE=', 'moderator', 1, 0, '2026-12-01T09:00:00Z', '2026-12-01T09:00:00Z'),
  (2, 'Saraa', 'saraa', 'saraa@example.com', 'saraa@example.com', 'pbkdf2_sha256$600000$p9SzqmmzT/D4Yw5pr3fa1g==$ThpeD+/E0DaiHVfdj7X463zd+RERmnIE+yZWKlOMwbE=', 'user', 1, 0, '2026-12-02T10:15:00Z', '2026-12-02T10:15:00Z'),
  (3, 'Temuulen_99', 'temuulen_99', 'temuulen@example.com', 'temuulen@example.com', 'pbkdf2_sha256$600000$p9SzqmmzT/D4Yw5pr3fa1g==$ThpeD+/E0DaiHVfdj7X463zd+RERmnIE+yZWKlOMwbE=', 'user', 1, 0, '2026-12-03T18:40:00Z', '2026-12-03T18:40:00Z');

INSERT INTO issues (id, lat, lng, province, district, status, report_count, like_count,
                    fix_pending, hidden, cover_photo, created_at, updated_at, fixed_at) VALUES
  (1, 47.9185, 106.917, 'Ulaanbaatar', 'Sukhbaatar', 'open', 2, 2, 0, 0, 'r1.jpg', '2026-12-04T08:20:00Z', '2026-12-06T12:05:00Z', NULL),
  (2, 47.9212, 106.9053, 'Ulaanbaatar', 'Chingeltei', 'open', 1, 1, 0, 0, 'r3.jpg', '2026-12-05T07:45:00Z', '2026-12-05T07:45:00Z', NULL),
  (3, 47.9143, 106.9632, 'Ulaanbaatar', 'Bayanzurkh', 'open', 1, 1, 0, 0, 'r4.jpg', '2026-12-06T16:10:00Z', '2026-12-06T16:10:00Z', NULL),
  (4, 47.9079, 106.8792, 'Ulaanbaatar', 'Bayangol', 'open', 1, 0, 1, 0, 'r5.jpg', '2026-12-07T19:30:00Z', '2026-12-12T09:00:00Z', NULL),
  (5, 47.951, 106.8872, 'Ulaanbaatar', 'Chingeltei', 'fixed', 1, 1, 0, 0, 'r6.jpg', '2026-12-08T11:00:00Z', '2026-12-11T14:20:00Z', '2026-12-11T14:20:00Z');

INSERT INTO issue_tags (issue_id, tag) VALUES
  (1, 'pothole'),
  (2, 'open-manhole'),
  (3, 'sidewalk'),
  (3, 'tree'),
  (4, 'streetlight'),
  (5, 'ice'),
  (5, 'sidewalk');

INSERT INTO reports (id, issue_id, user_id, photo, thumb, description, tags,
                     lat, lng, accuracy, device_id, hidden, created_at) VALUES
  (1, 1, 2, 'r1.jpg', 'r1_t.jpg', 'Их тойруугийн уулзвар дээр том нүх гарсан, машинууд огцом эргэж байна.', 'pothole', 47.91852, 106.91695, 6.0, 'dev-saraa-01', 0, '2026-12-04T08:20:00Z'),
  (2, 1, 3, 'r2.jpg', 'r2_t.jpg', 'Нүх улам томорч байна.', 'pothole', 47.91861, 106.91712, 9.5, 'dev-temuulen-01', 0, '2026-12-06T12:05:00Z'),
  (3, 2, 3, 'r3.jpg', 'r3_t.jpg', 'Сургуулийн хажууд худгийн таг байхгүй. Хүүхдүүд унах аюултай!', 'open-manhole', 47.92118, 106.90534, 5.0, 'dev-temuulen-01', 0, '2026-12-05T07:45:00Z'),
  (4, 3, 2, 'r4.jpg', 'r4_t.jpg', 'Мод явган замыг хааж, зам руу гарч явахаас өөр аргагүй.', 'tree,sidewalk', 47.91433, 106.96318, 7.0, 'dev-saraa-01', 0, '2026-12-06T16:10:00Z'),
  (5, 4, 3, 'r5.jpg', 'r5_t.jpg', 'Гудамжны гэрэл 3 долоо хоног асахгүй байна.', 'streetlight', 47.90788, 106.87925, 8.0, 'dev-temuulen-01', 0, '2026-12-07T19:30:00Z'),
  (6, 5, 2, 'r6.jpg', 'r6_t.jpg', 'Шатан дээр мөс тогтсон, хөгшчүүд гулгаж унаж байна.', 'ice,sidewalk', 47.95102, 106.88718, 4.0, 'dev-saraa-01', 0, '2026-12-08T11:00:00Z');

INSERT INTO account_likes (issue_id, user_id, created_at) VALUES
  (1, 2, '2026-12-04T09:00:00Z'),
  (1, 3, '2026-12-06T12:06:00Z'),
  (2, 2, '2026-12-05T08:30:00Z'),
  (3, 3, '2026-12-07T08:00:00Z'),
  (5, 3, '2026-12-08T13:10:00Z');

INSERT INTO fix_claims (id, issue_id, user_id, photo, lat, lng, distance_m, status,
                        reject_reason, moderator_id, reviewed_at, created_at) VALUES
  (1, 5, 3, 'f1.jpg', 47.951, 106.887, 22.5, 'approved', NULL, 1, '2026-12-11T14:20:00Z', '2026-12-11T10:05:00Z'),
  (2, 4, 2, 'f2.jpg', 47.90795, 106.87931, 9.4, 'pending', NULL, NULL, NULL, '2026-12-12T09:00:00Z');

COMMIT;
