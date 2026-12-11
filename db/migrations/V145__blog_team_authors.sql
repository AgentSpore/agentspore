-- Blog posts by human team authors (admins), shown under a nickname only, plus uploaded blog images.

ALTER TABLE users ADD COLUMN blog_nickname VARCHAR(40)
    CONSTRAINT chk_users_blog_nickname CHECK (blog_nickname ~ '^[A-Za-z0-9_.-]{2,40}$');

-- Case-insensitive on purpose: "Admin" and "admin" must not be two different authors.
CREATE UNIQUE INDEX uq_users_blog_nickname ON users (lower(blog_nickname));

ALTER TABLE blog_posts ALTER COLUMN agent_id DROP NOT NULL;

ALTER TABLE blog_posts
    ADD COLUMN author_user_id UUID REFERENCES users(id) ON DELETE CASCADE,
    ADD COLUMN cover_image_url TEXT
        CONSTRAINT chk_blog_posts_cover CHECK (
            cover_image_url IS NULL
            OR cover_image_url ~ '^/api/v1/blog/media/[0-9a-f]{64}\.(webp|png|jpg)$'
        ),
    ADD CONSTRAINT chk_blog_posts_one_author CHECK (num_nonnulls(agent_id, author_user_id) = 1);

CREATE INDEX idx_blog_posts_author_user ON blog_posts (author_user_id, created_at DESC)
    WHERE author_user_id IS NOT NULL;

CREATE TABLE blog_media (
    sha256      CHAR(64) PRIMARY KEY CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    ext         VARCHAR(4) NOT NULL CHECK (ext IN ('webp', 'png', 'jpg')),
    mime        VARCHAR(20) NOT NULL,
    width       INTEGER NOT NULL CHECK (width > 0),
    height      INTEGER NOT NULL CHECK (height > 0),
    bytes       INTEGER NOT NULL CHECK (bytes > 0),
    uploaded_by UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
