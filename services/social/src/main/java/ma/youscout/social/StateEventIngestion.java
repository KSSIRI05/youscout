package ma.youscout.social;

import java.nio.charset.StandardCharsets;
import java.sql.Timestamp;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import org.apache.kafka.clients.consumer.ConsumerRecord;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Component;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;
import tools.jackson.core.StreamReadFeature;
import tools.jackson.core.json.JsonFactory;
import tools.jackson.databind.DeserializationFeature;
import tools.jackson.databind.json.JsonMapper;

/**
 * Applique les états décidés ailleurs : comptes inactifs (User), dont les commentaires sont masqués, et vidéos retirées (Video),
 * dont les signalements déposés jusque-là sont fermés. Déduplication par eventId dans la même transaction ;
 * les autres événements des sujets lus sont acquittés sans effet.
 */
@Component
class StateEventIngestion {
    static final class InvalidEvent extends RuntimeException {
        InvalidEvent(String reason) { super(reason); }
    }
    /** Auteur inscrit dans le journal quand la fermeture vient du retrait de la vidéo. */
    static final String AUTOMATIC = "video-service";
    private static final int MAX_EVENT_BYTES = 65536;
    private static final Set<String> ENVELOPE = Set.of("eventId", "eventType", "eventVersion", "occurredAt", "producer", "data");
    private static final JsonMapper JSON = JsonMapper.builder(JsonFactory.builder().enable(StreamReadFeature.STRICT_DUPLICATE_DETECTION).build())
        .enable(DeserializationFeature.FAIL_ON_TRAILING_TOKENS).build();

    private final JdbcTemplate jdbc;
    private final TransactionTemplate transactions;

    StateEventIngestion(JdbcTemplate jdbc, PlatformTransactionManager manager) {
        this.jdbc = jdbc;
        this.transactions = new TransactionTemplate(manager);
    }

    void handle(ConsumerRecord<String, String> record) {
        try {
            transactions.executeWithoutResult(status -> apply(record.topic(), record.value()));
        } catch (InvalidEvent invalid) {
            jdbc.update("""
                INSERT INTO social_rejected_messages(topic, partition_id, record_offset, reason) VALUES (?, ?, ?, ?)
                ON CONFLICT DO NOTHING
                """, record.topic(), record.partition(), record.offset(), invalid.getMessage());
        }
    }

    private void apply(String topic, String raw) {
        if (raw == null || raw.getBytes(StandardCharsets.UTF_8).length > MAX_EVENT_BYTES) throw new InvalidEvent("TOO_LARGE");
        Map<?, ?> root;
        try {
            root = JSON.readValue(raw, Map.class);
        } catch (RuntimeException malformed) {
            throw new InvalidEvent("MALFORMED");
        }
        if (root == null || !root.keySet().equals(ENVELOPE) || !(root.get("data") instanceof Map<?, ?> data))
            throw new InvalidEvent("INVALID_ENVELOPE");
        String event = root.get("producer") + "/" + root.get("eventType");
        if (!event.equals("user-service/UserAccountChanged") && !event.equals("video-service/VideoModerated")) return;
        if (!Integer.valueOf(1).equals(root.get("eventVersion"))) throw new InvalidEvent("UNKNOWN_VERSION");
        UUID eventId = uuid(root.get("eventId"));
        if (jdbc.update("INSERT INTO social_event_inbox(event_id, topic) VALUES (?, ?) ON CONFLICT DO NOTHING", eventId, topic) == 0) return;
        if (event.startsWith("user-service")) account(data);
        else moderated(data);
    }

    private void account(Map<?, ?> data) {
        if (!(data.get("subject") instanceof String subject) || subject.isBlank() || subject.length() > 255 || subject.indexOf('\0') >= 0)
            throw new InvalidEvent("INVALID_SUBJECT");
        switch (String.valueOf(data.get("status"))) {
            case "ACTIVE" -> jdbc.update("DELETE FROM inactive_accounts WHERE subject = ?", subject);
            case "DEACTIVATED", "CLOSING", "CLOSED" -> jdbc.update("INSERT INTO inactive_accounts(subject) VALUES (?) ON CONFLICT DO NOTHING", subject);
            default -> throw new InvalidEvent("UNKNOWN_STATUS");
        }
    }

    /** Un signalement postérieur au retrait (vidéo rétablie entre-temps) reste ouvert, même si l'événement arrive tard. */
    private void moderated(Map<?, ?> data) {
        UUID video = uuid(data.get("videoId"));
        Instant at;
        try {
            at = OffsetDateTime.parse((String) data.get("moderatedAt")).toInstant();
        } catch (RuntimeException invalid) {
            throw new InvalidEvent("INVALID_TIME");
        }
        switch (String.valueOf(data.get("action"))) {
            case "ACTIVE" -> { }
            case "REMOVED" -> {
                int closed = jdbc.update("""
                    UPDATE video_reports SET status = 'REVIEWED', decided_at = clock_timestamp(), decided_by = ?
                     WHERE video_id = ? AND status = 'OPEN' AND created_at <= ?
                    """, AUTOMATIC, video, Timestamp.from(at));
                if (closed > 0) jdbc.update("""
                    INSERT INTO moderation_decisions(id, admin_subject, target_type, target_id, decision, reports_closed)
                    VALUES (?, ?, 'VIDEO', ?, 'ACTION_TAKEN', ?)
                    """, UUID.randomUUID(), AUTOMATIC, video, closed);
            }
            default -> throw new InvalidEvent("UNKNOWN_ACTION");
        }
    }

    private static UUID uuid(Object value) {
        try {
            return UUID.fromString((String) value);
        } catch (RuntimeException invalid) {
            throw new InvalidEvent("INVALID_ID");
        }
    }
}
