package ma.youscout.video;

import jakarta.validation.constraints.Max;
import jakarta.validation.constraints.Min;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.validation.annotation.Validated;

/**
 * Limites de l'upload PUT et durée des liens de lecture. Un lien déjà signé ne peut pas être révoqué :
 * playbackUrlSeconds borne la durée pendant laquelle une vidéo retirée reste lisible par qui l'avait ouverte.
 */
@Validated
@ConfigurationProperties("youscout.uploads")
public record UploadProperties(@Min(1) @Max(5368709120L) long maxSizeBytes,
                               @Min(30) @Max(900) int urlLifetimeSeconds,
                               @Min(30) @Max(300) int playbackUrlSeconds) {}
