package ma.youscout.video;

import java.time.Instant;
import java.util.Map;
import java.util.UUID;
import org.bson.Document;
import org.springframework.data.mongodb.core.MongoTemplate;
import org.springframework.data.mongodb.core.query.Criteria;
import org.springframework.data.mongodb.core.query.Query;
import org.springframework.http.CacheControl;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.annotation.AuthenticationPrincipal;
import org.springframework.security.oauth2.jwt.Jwt;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;

/** Vue et actions de modération réservées au rôle admin (Gateway et SecurityConfig). */
@RestController
@RequestMapping("/v1/videos/admin")
class AdminVideoController {
    record AdminVideo(UUID id, String title, String description, String ownerSubject, String uploadStatus, String processingStatus,
                      String publicationStatus, Instant publishedAt, String moderationStatus, Instant moderatedAt,
                      String moderatedBy, String moderationNote) {}
    record AdminVideoRow(UUID id, String title, String ownerSubject, String processingStatus, String publicationStatus,
                         String moderationStatus, Instant createdAt, Instant publishedAt) {}
    record VideoTotals(long videos, long published, long removed) {}
    private static final java.util.Set<String> PUBLICATION = java.util.Set.of("PUBLISHED", "UNPUBLISHED");

    private final MongoTemplate mongo;
    private final ModerationService moderation;
    private final VideoDetailsController details;

    AdminVideoController(MongoTemplate mongo, ModerationService moderation, VideoDetailsController details) {
        this.mongo = mongo;
        this.moderation = moderation;
        this.details = details;
    }

    /**
     * A02 : toutes les vidéos non supprimées, plus récentes d'abord, avec leur auteur. Filtres facultatifs :
     * propriétaire, état de publication, vidéos retirées ; {@code before} reprend après la dernière vidéo reçue.
     */
    @GetMapping
    ResponseEntity<java.util.List<AdminVideoRow>> list(@RequestParam(required = false) String owner,
                                                       @RequestParam(required = false) String publication,
                                                       @RequestParam(defaultValue = "false") boolean removed,
                                                       @RequestParam(required = false) UUID before,
                                                       @RequestParam(defaultValue = "50") int limit) {
        if (limit < 1 || limit > 100) throw UploadInput.invalid("La taille de page doit être comprise entre 1 et 100.");
        if (publication != null && !PUBLICATION.contains(publication)) throw UploadInput.invalid("État de publication inconnu.");
        if (owner != null && (owner.isBlank() || owner.length() > 255 || owner.indexOf('\0') >= 0)) throw UploadInput.invalid("Propriétaire invalide.");
        var filters = new java.util.ArrayList<Criteria>(java.util.List.of(Criteria.where("deletedAt").is(null)));
        if (owner != null) filters.add(Criteria.where("ownerSubject").is(owner));
        if (publication != null) filters.add(Criteria.where("publicationStatus").is(publication));
        if (removed) filters.add(Criteria.where("moderationStatus").is(ModerationService.REMOVED));
        if (before != null) {
            Document cursor = find(before);
            Object createdAt = cursor.get("createdAt");
            filters.add(new Criteria().orOperator(Criteria.where("createdAt").lt(createdAt),
                new Criteria().andOperator(Criteria.where("createdAt").is(createdAt), Criteria.where("_id").lt(before.toString()))));
        }
        var query = new Query(new Criteria().andOperator(filters.toArray(Criteria[]::new)))
            .with(org.springframework.data.domain.Sort.by(org.springframework.data.domain.Sort.Order.desc("createdAt"),
                org.springframework.data.domain.Sort.Order.desc("_id"))).limit(limit);
        return noStore(mongo.find(query, Document.class, "videos").stream().map(video -> new AdminVideoRow(UUID.fromString(video.getString("id")),
            video.getString("title"), video.getString("ownerSubject"), video.getString("processingStatus"), video.getString("publicationStatus"),
            ModerationService.status(video), VideoRepository.instant(video.get("createdAt")), VideoRepository.instant(video.get("publishedAt")))).toList());
    }

    /** A06 : vidéos non supprimées, publiées et retirées par la modération. */
    @GetMapping("/stats")
    ResponseEntity<VideoTotals> stats() {
        Criteria kept = Criteria.where("deletedAt").is(null);
        return noStore(new VideoTotals(mongo.count(new Query(kept), "videos"),
            mongo.count(new Query(Criteria.where("deletedAt").is(null).and("publicationStatus").is("PUBLISHED")), "videos"),
            mongo.count(new Query(Criteria.where("deletedAt").is(null).and("moderationStatus").is(ModerationService.REMOVED)), "videos")));
    }

    @GetMapping("/{id}")
    ResponseEntity<AdminVideo> get(@PathVariable UUID id) {
        return noStore(view(find(id)));
    }

    /** Lecture temporaire pour examiner un signalement, y compris une vidéo retirée. */
    @GetMapping("/{id}/playback")
    ResponseEntity<VideoDetailsController.Playback> playback(@PathVariable UUID id) {
        return details.signedPlayback(id, find(id));
    }

    @PostMapping("/{id}/takedown")
    ResponseEntity<AdminVideo> takeDown(@PathVariable UUID id, @AuthenticationPrincipal Jwt jwt,
                                        @RequestBody(required = false) Map<String, Object> body) {
        return noStore(view(moderation.takeDown(id, jwt.getSubject(), note(body))));
    }

    @PostMapping("/{id}/restore")
    ResponseEntity<AdminVideo> restore(@PathVariable UUID id, @AuthenticationPrincipal Jwt jwt,
                                       @RequestBody(required = false) Map<String, Object> body) {
        return noStore(view(moderation.restore(id, jwt.getSubject(), note(body))));
    }

    private Document find(UUID id) {
        Document video = mongo.findOne(Query.query(Criteria.where("_id").is(id.toString()).and("deletedAt").is(null)), Document.class, "videos");
        if (video == null) throw new ResponseStatusException(HttpStatus.NOT_FOUND, "Vidéo introuvable.");
        return video;
    }

    private static String note(Map<String, Object> body) {
        Object value = body == null ? null : body.get("note");
        if (body != null && !body.keySet().stream().allMatch("note"::equals)) throw UploadInput.invalid("Seul le champ note est accepté.");
        if (value == null) return null;
        if (!(value instanceof String text) || text.strip().length() > 500 || text.indexOf('\0') >= 0)
            throw UploadInput.invalid("La note doit contenir au plus 500 caractères.");
        return text.strip().isEmpty() ? null : text.strip();
    }

    private static AdminVideo view(Document video) {
        return new AdminVideo(UUID.fromString(video.getString("id")), video.getString("title"), video.getString("description"), video.getString("ownerSubject"),
                video.getString("status"), video.getString("processingStatus"), video.getString("publicationStatus"),
                VideoRepository.instant(video.get("publishedAt")), ModerationService.status(video),
                VideoRepository.instant(video.get("moderatedAt")), video.getString("moderatedBy"), video.getString("moderationNote"));
    }

    private static <T> ResponseEntity<T> noStore(T body) { return ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(body); }
}
