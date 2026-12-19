CREATE TABLE IF NOT EXISTS users (
 id serial PRIMARY KEY, name text NOT NULL, email text UNIQUE NOT NULL, password text NOT NULL,
 role text NOT NULL CHECK(role IN ('teacher','student')), consent_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS sessions (
 token text PRIMARY KEY, uid int NOT NULL REFERENCES users, expires timestamptz NOT NULL DEFAULT now()+ interval '7 days'
);
CREATE TABLE IF NOT EXISTS courses (
 id serial PRIMARY KEY, owner int NOT NULL REFERENCES users, title text NOT NULL, description text NOT NULL
);
CREATE TABLE IF NOT EXISTS members (
 course int REFERENCES courses, student int REFERENCES users, PRIMARY KEY(course,student)
);
CREATE TABLE IF NOT EXISTS units (
 id serial PRIMARY KEY, course int NOT NULL REFERENCES courses, topic text NOT NULL, title text NOT NULL,
 body text NOT NULL, kind text NOT NULL CHECK(kind IN ('material','task')), due date, object_key text, filename text
);
CREATE TABLE IF NOT EXISTS submissions (
 id serial PRIMARY KEY, unit int NOT NULL REFERENCES units, student int NOT NULL REFERENCES users,
 body text NOT NULL, object_key text, filename text, sent timestamptz NOT NULL DEFAULT now(), score int CHECK(score BETWEEN 0 AND 100),
 feedback text NOT NULL DEFAULT '', UNIQUE(unit,student)
);
CREATE TABLE IF NOT EXISTS mail_queue (
 id bigserial PRIMARY KEY, recipient text NOT NULL, subject text NOT NULL, body text NOT NULL, event text UNIQUE, delivered timestamptz
);
