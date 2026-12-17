CREATE TABLE users (
    id uuid PRIMARY KEY,
    email text NOT NULL,
    password_hash text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT users_email_unique UNIQUE (email),
    CONSTRAINT users_email_lowercase CHECK (email = lower(email)),
    CONSTRAINT users_email_length CHECK (char_length(email) BETWEEN 3 AND 254)
);

CREATE TABLE api_tokens (
    id uuid PRIMARY KEY,
    user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    token_hash text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    CONSTRAINT api_tokens_hash_unique UNIQUE (token_hash),
    CONSTRAINT api_tokens_hash_length CHECK (char_length(token_hash) = 64),
    CONSTRAINT api_tokens_expiry_after_creation CHECK (expires_at > created_at)
);

CREATE INDEX api_tokens_user_idx ON api_tokens (user_id);

CREATE TABLE links (
    id uuid PRIMARY KEY,
    user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    slug text NOT NULL,
    long_url text NOT NULL,
    is_active boolean NOT NULL DEFAULT true,
    expires_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT links_slug_unique UNIQUE (slug),
    CONSTRAINT links_slug_format CHECK (slug ~ '^[a-z0-9][a-z0-9-]{0,30}[a-z0-9]$'),
    CONSTRAINT links_long_url_length CHECK (char_length(long_url) <= 2048)
);

CREATE INDEX links_user_created_idx ON links (user_id, created_at DESC, id DESC);

CREATE TABLE link_clicks (
    id bigserial PRIMARY KEY,
    link_id uuid NOT NULL REFERENCES links (id) ON DELETE CASCADE,
    clicked_at timestamptz NOT NULL DEFAULT now(),
    referrer text,
    user_agent text
);

CREATE INDEX link_clicks_link_clicked_idx ON link_clicks (link_id, clicked_at DESC, id DESC);
