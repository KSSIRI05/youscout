package ma.youscout.social;

import static org.assertj.core.api.Assertions.assertThat;
import static org.awaitility.Awaitility.await;

import com.jayway.jsonpath.JsonPath;
import java.net.URI;
import java.net.http.*;
import java.time.Duration;
import java.time.Instant;
import java.util.*;
import java.util.concurrent.TimeUnit;
import org.apache.kafka.clients.admin.Admin;
import org.apache.kafka.clients.admin.NewTopic;
import org.apache.kafka.clients.producer.KafkaProducer;
import org.apache.kafka.clients.producer.ProducerRecord;
import org.apache.kafka.common.serialization.StringSerializer;
import org.junit.jupiter.api.*;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.annotation.DirtiesContext;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.kafka.KafkaContainer;
import org.testcontainers.postgresql.PostgreSQLContainer;
import tools.jackson.databind.json.JsonMapper;

/** PostgreSQL et Kafka réels : comptes inactifs et vidéos retirées, décidés par User et Video. */
// Testcontainers est déclaré avant Spring : le consommateur s'arrête avant les conteneurs.
@Testcontainers
@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT)
@DirtiesContext
class StateEventIntegrationTest {
    @Container static final PostgreSQLContainer postgres = new PostgreSQLContainer("postgres:17.11-alpine");
    @Container static final KafkaContainer kafka = new KafkaContainer("apache/kafka:4.1.2");
    static final OidcFixture oidc = new OidcFixture();
    static final HttpClient client = HttpClient.newHttpClient();
    static final JsonMapper JSON = JsonMapper.builder().build();
    static final String USERS = "user.relationships.v1", MODERATION = "video.moderation.v1";
    static KafkaProducer<String, String> producer;
    @Autowired JdbcTemplate jdbc;
    @Value("${local.server.port}") int port;

    @DynamicPropertySource static void properties(DynamicPropertyRegistry r) throws Exception {
        try (var admin = Admin.create(Map.of("bootstrap.servers", kafka.getBootstrapServers()))) {
            admin.createTopics(List.of(new NewTopic(USERS, 1, (short) 1), new NewTopic(MODERATION, 1, (short) 1))).all().get(30, TimeUnit.SECONDS);
        }
        producer = new KafkaProducer<>(Map.of("bootstrap.servers", kafka.getBootstrapServers(),
            "key.serializer", StringSerializer.class, "value.serializer", StringSerializer.class));
        r.add("spring.security.oauth2.resourceserver.jwt.issuer-uri", oidc::base);
        r.add("spring.security.oauth2.resourceserver.jwt.jwk-set-uri", () -> oidc.base() + "/jwks");
        r.add("spring.datasource.url", postgres::getJdbcUrl);
        r.add("spring.datasource.username", postgres::getUsername);
        r.add("spring.datasource.password", postgres::getPassword);
        r.add("social.user-service-url", oidc::base);
        r.add("social.video-service-url", oidc::base);
        r.add("social.ingestion.enabled", () -> "true");
        r.add("social.ingestion.bootstrap-servers", kafka::getBootstrapServers);
    }
    @BeforeEach void clear() {
        oidc.reset();
        jdbc.update("TRUNCATE moderation_decisions, comment_reports, video_comments, video_reports, inactive_accounts, social_rejected_messages");
    }
    @AfterAll static void cleanup() {
        producer.close(Duration.ofSeconds(3));
        client.close();
        oidc.server.stop(0);
    }

    @Test void deactivatedAuthorsDisappearFromReadsRepliesAndReportsUntilReactivated() throws Exception {
        UUID video = UUID.randomUUID();
        oidc.publishedVideos.put(video.toString(), "bob");
        String carol = comment(video, "carol", "Superbe"), dave = comment(video, "dave", "Bravo"), alice = oidc.token("alice");

        for (String status : List.of("DEACTIVATED", "CLOSING")) {
            send(USERS, account("carol", status));
            await().atMost(Duration.ofSeconds(30)).until(() -> ids(video, alice).equals(List.of(dave)));
            assertThat(http("POST", "/v1/social/videos/" + video + "/comments", alice, "{\"body\":\"x\",\"parentId\":\"" + carol + "\"}").statusCode()).isEqualTo(404);
            assertThat(http("POST", "/v1/social/comments/" + carol + "/reports", alice, "{\"reason\":\"Spam\"}").statusCode()).isEqualTo(404);
            // Les administrateurs continuent de voir le commentaire.
            assertThat(http("GET", "/v1/social/admin/comments?videoId=" + video, oidc.token("moderator", "admin"), null).body()).contains(carol);

            send(USERS, account("carol", "ACTIVE"));
            await().atMost(Duration.ofSeconds(30)).until(() -> ids(video, alice).size() == 2);
        }
        // La pagination ignore aussi les auteurs masqués.
        send(USERS, account("carol", "DEACTIVATED"));
        await().atMost(Duration.ofSeconds(30)).until(() -> ids(video, alice).equals(List.of(dave)));
        assertThat(http("GET", "/v1/social/videos/" + video + "/comments?before=" + dave, alice, null).body()).isEqualTo("[]");
    }

    @Test void aReplayedEventDoesNotUndoANewerState() throws Exception {
        String deactivated = account("carol", "DEACTIVATED");
        send(USERS, deactivated);
        send(USERS, account("carol", "ACTIVE"));
        send(USERS, deactivated);
        send(USERS, account("erin", "DEACTIVATED"));
        await().atMost(Duration.ofSeconds(30)).until(() -> inactive().contains("erin"));
        assertThat(inactive()).containsExactly("erin");
    }

    @Test void aTakedownClosesEarlierReportsOnceAndKeepsTheAdminDecision() throws Exception {
        UUID video = UUID.randomUUID(), other = UUID.randomUUID();
        Instant removedAt = Instant.now();
        report(video, "alice", removedAt.minusSeconds(60));
        report(video, "carol", removedAt.minusSeconds(30));
        report(video, "dave", removedAt.plusSeconds(30));
        report(other, "alice", removedAt.minusSeconds(60));
        send(MODERATION, moderated(video, "REMOVED", removedAt));
        await().atMost(Duration.ofSeconds(30)).until(() -> count("moderation_decisions") == 1);

        assertThat(jdbc.queryForList("SELECT reporter_subject FROM video_reports WHERE status = 'OPEN' ORDER BY 1", String.class)).containsExactly("alice", "dave");
        assertThat(jdbc.queryForObject("SELECT status FROM video_reports WHERE video_id = ?", String.class, other)).isEqualTo("OPEN");
        assertThat(jdbc.queryForObject("SELECT admin_subject || ':' || decision || ':' || reports_closed FROM moderation_decisions", String.class))
            .isEqualTo("video-service:ACTION_TAKEN:2");

        jdbc.update("DELETE FROM video_reports WHERE reporter_subject = 'dave'");
        String path = "/v1/social/admin/reports/VIDEO/" + video + "/decision", admin = oidc.token("moderator", "admin");
        assertThat(http("POST", path, admin, "{\"decision\":\"DISMISSED\"}").statusCode()).isEqualTo(404);
        var decision = http("POST", path, admin, "{\"decision\":\"ACTION_TAKEN\",\"note\":\"Violence\"}");
        assertThat(decision.statusCode()).isEqualTo(200);
        assertThat(JsonPath.parse(decision.body()).read("$.reportsClosed", Integer.class)).isZero();
        assertThat(jdbc.queryForList("SELECT admin_subject || ':' || note FROM moderation_decisions WHERE note IS NOT NULL", String.class)).containsExactly("moderator:Violence");
        // Une seule décision complète la fermeture automatique.
        assertThat(http("POST", path, admin, "{\"decision\":\"ACTION_TAKEN\"}").statusCode()).isEqualTo(404);
    }

    @Test void restoringAVideoOrUnknownEventsChangeNothingAndBadMessagesAreQuarantined() throws Exception {
        UUID video = UUID.randomUUID();
        report(video, "alice", Instant.now().minusSeconds(60));
        send(MODERATION, moderated(video, "ACTIVE", Instant.now()));
        send(USERS, envelope("UserProfileCreated", "user-service", Map.of("subject", "carol")));
        send(USERS, "{not json");
        send(USERS, account("carol", "BANNED"));
        send(MODERATION, envelope("VideoModerated", "video-service", Map.of("videoId", "x", "action", "REMOVED", "moderatedAt", "never")));
        await().atMost(Duration.ofSeconds(30)).until(() -> count("social_rejected_messages") == 3);
        assertThat(jdbc.queryForObject("SELECT status FROM video_reports", String.class)).isEqualTo("OPEN");
        assertThat(inactive()).isEmpty();
    }

    private String comment(UUID video, String author, String body) {
        UUID id = UUID.randomUUID();
        jdbc.update("INSERT INTO video_comments(id, video_id, author_subject, body, video_owner_subject) VALUES (?, ?, ?, ?, 'bob')", id, video, author, body);
        return id.toString();
    }
    private void report(UUID video, String reporter, Instant at) {
        jdbc.update("INSERT INTO video_reports(id, video_id, reporter_subject, reason, created_at) VALUES (?, ?, ?, 'Faux', ?)",
            UUID.randomUUID(), video, reporter, java.sql.Timestamp.from(at));
    }
    private List<String> ids(UUID video, String token) throws Exception {
        return JsonPath.parse(http("GET", "/v1/social/videos/" + video + "/comments", token, null).body()).read("$[*].id");
    }
    private List<String> inactive() { return jdbc.queryForList("SELECT subject FROM inactive_accounts ORDER BY 1", String.class); }
    private long count(String table) { return jdbc.queryForObject("SELECT count(*) FROM " + table, Long.class); }
    private static String account(String subject, String status) {
        return envelope("UserAccountChanged", "user-service", Map.of("subject", subject, "status", status));
    }
    private static String moderated(UUID video, String action, Instant at) {
        return envelope("VideoModerated", "video-service", Map.of("videoId", video.toString(), "ownerSubject", "bob", "action", action,
            "version", 1, "moderatedAt", at.toString()));
    }
    private static String envelope(String type, String producer, Map<String, ?> data) {
        return JSON.writeValueAsString(Map.of("eventId", UUID.randomUUID().toString(), "eventType", type, "eventVersion", 1,
            "occurredAt", Instant.now().toString(), "producer", producer, "data", data));
    }
    private static void send(String topic, String value) throws Exception {
        producer.send(new ProducerRecord<>(topic, "key", value)).get(10, TimeUnit.SECONDS);
    }
    private HttpResponse<String> http(String method, String path, String token, String body) throws Exception {
        var request = HttpRequest.newBuilder(URI.create("http://localhost:" + port + path)).header("Authorization", "Bearer " + token)
            .method(method, body == null ? HttpRequest.BodyPublishers.noBody() : HttpRequest.BodyPublishers.ofString(body));
        if (body != null) request.header("Content-Type", "application/json");
        return client.send(request.build(), HttpResponse.BodyHandlers.ofString());
    }
}
