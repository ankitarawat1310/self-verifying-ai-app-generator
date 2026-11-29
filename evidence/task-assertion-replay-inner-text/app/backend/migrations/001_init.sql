CREATE TABLE IF NOT EXISTS tasks (
    id SERIAL PRIMARY KEY,
    title VARCHAR(255) NOT NULL UNIQUE CHECK (length(title) >= 1) CHECK (title ~ '[^[:space:]]'),
    description TEXT,
    priority INTEGER NOT NULL CHECK (priority >= 1) CHECK (priority <= 3.0),
    completed BOOLEAN NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
