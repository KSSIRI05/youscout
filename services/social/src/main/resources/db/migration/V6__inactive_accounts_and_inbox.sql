-- A04 : comptes inactifs d'après User (UserAccountChanged) ; leurs commentaires sont conservés mais masqués.
CREATE TABLE inactive_accounts (subject VARCHAR(255) PRIMARY KEY);

-- Déduplication des événements consommés et quarantaine des messages illisibles.
CREATE TABLE social_event_inbox (
    event_id UUID PRIMARY KEY,
    topic VARCHAR(249) NOT NULL,
    received_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE social_rejected_messages (
    topic VARCHAR(249) NOT NULL,
    partition_id INTEGER NOT NULL,
    record_offset BIGINT NOT NULL,
    reason VARCHAR(40) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (topic, partition_id, record_offset)
);
