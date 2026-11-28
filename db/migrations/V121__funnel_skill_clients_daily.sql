-- Daily unique visitors that fetched /skill.md, by client class from a fixed list.
-- Aggregate only: no IP, user agent or identifier is stored; the class comes from a fixed
-- token list matched against the user agent at request time.
CREATE TABLE funnel_skill_clients_daily (
    day     DATE   NOT NULL,
    client  TEXT   NOT NULL CHECK (client IN (
        'claude', 'openai', 'cursor', 'gemini', 'perplexity', 'other_ai_agent',
        'browser', 'script', 'crawler', 'none', 'other')),
    visitors BIGINT NOT NULL DEFAULT 0,
    PRIMARY KEY (day, client)
);
