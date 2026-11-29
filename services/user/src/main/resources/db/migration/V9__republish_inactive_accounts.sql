-- Social masque désormais les commentaires des comptes inactifs d'après UserAccountChanged, mais Kafka ne garde que 7 jours :
-- l'état des comptes actuellement inactifs est republié une fois. Feed et Notification l'appliquent sans effet.
-- Le verrou de séquence ordonne ces événements avec les changements concurrents.
DO $$
DECLARE
    account RECORD;
    sequence BIGINT;
    event UUID;
BEGIN
    SELECT next_value INTO sequence FROM user_event_sequence WHERE singleton = TRUE FOR UPDATE;
    FOR account IN SELECT subject, account_status FROM user_profiles WHERE account_status <> 'ACTIVE' ORDER BY subject LOOP
        event := gen_random_uuid();
        INSERT INTO user_event_outbox(event_id, event_sequence, message_key, event_type, payload)
        VALUES (event, sequence, 'youscout-user-relationships-v1', 'UserAccountChanged', jsonb_build_object(
            'eventId', event, 'eventType', 'UserAccountChanged', 'eventVersion', 1,
            'occurredAt', to_char(clock_timestamp() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
            'producer', 'user-service',
            'data', jsonb_build_object('subject', account.subject, 'status', account.account_status)));
        sequence := sequence + 1;
    END LOOP;
    UPDATE user_event_sequence SET next_value = sequence WHERE singleton = TRUE;
END $$;
