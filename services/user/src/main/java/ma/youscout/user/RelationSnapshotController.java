package ma.youscout.user;

import org.springframework.http.CacheControl;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RestController;

/** Reprise après perte d'une projection (Redis de Feed) : republie l'état complet ; route réservée au rôle admin. */
@RestController
class RelationSnapshotController {
    record Snapshot(int events) {}
    private final RelationSnapshot snapshot;

    RelationSnapshotController(RelationSnapshot snapshot) { this.snapshot = snapshot; }

    @PostMapping("/v1/users/admin/relationship-snapshot")
    ResponseEntity<Snapshot> publish() {
        return ResponseEntity.status(HttpStatus.ACCEPTED).cacheControl(CacheControl.noStore()).body(new Snapshot(snapshot.publish()));
    }
}

/**
 * Kafka ne garde que 7 jours : une projection vide ne peut pas être reconstruite par simple relecture.
 * Suivis, blocages et comptes inactifs sont réécrits dans l'outbox, puis le marqueur de fin, sous le verrou de séquence
 * qui les ordonne avec les changements concurrents. Un suivi garde sa date d'origine : Notification ne l'annonce pas de nouveau.
 */
@Service
class RelationSnapshot {
    private final JdbcTemplate jdbc;

    RelationSnapshot(JdbcTemplate jdbc) { this.jdbc = jdbc; }

    @Transactional
    public int publish() {
        Long first = jdbc.queryForObject("SELECT next_value FROM user_event_sequence WHERE singleton = TRUE FOR UPDATE", Long.class);
        int events = jdbc.update("""
            WITH state AS (
                SELECT 1 AS priority, follower_subject AS actor, followed_subject AS target, 'UserRelationChanged' AS type, created_at AS at,
                       jsonb_build_object('action', 'FOLLOW', 'actorSubject', follower_subject, 'targetSubject', followed_subject) AS data
                  FROM user_follows
                UNION ALL
                SELECT 2, blocker_subject, blocked_subject, 'UserRelationChanged', created_at,
                       jsonb_build_object('action', 'BLOCK', 'actorSubject', blocker_subject, 'targetSubject', blocked_subject)
                  FROM user_blocks
                UNION ALL
                SELECT 3, subject, '', 'UserAccountChanged', COALESCE(status_changed_at, created_at),
                       jsonb_build_object('subject', subject, 'status', account_status)
                  FROM user_profiles WHERE account_status <> 'ACTIVE'
                UNION ALL
                SELECT 4, '', '', 'UserRelationshipsSnapshotComplete', clock_timestamp(), '{}'::jsonb
            ), ordered AS (
                SELECT gen_random_uuid() AS id, row_number() OVER (ORDER BY priority, actor, target) AS position, type, at, data FROM state
            )
            INSERT INTO user_event_outbox(event_id, event_sequence, message_key, event_type, payload)
            SELECT id, ? + position - 1, 'youscout-user-relationships-v1', type, jsonb_build_object(
                       'eventId', id, 'eventType', type, 'eventVersion', 1,
                       'occurredAt', to_char(at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
                       'producer', 'user-service', 'data', data)
              FROM ordered
            """, first);
        jdbc.update("UPDATE user_event_sequence SET next_value = ? WHERE singleton = TRUE", first + events);
        return events;
    }
}
