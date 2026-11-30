package ma.youscout.feed;

import org.springframework.dao.DataAccessException;
import org.springframework.http.CacheControl;
import org.springframework.http.HttpStatus;
import org.springframework.http.ProblemDetail;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;
import org.springframework.web.servlet.mvc.method.annotation.ResponseEntityExceptionHandler;

/**
 * Répond directement en problem+json : sans ce gestionnaire, Spring renvoie l'erreur vers /error,
 * refusé par la configuration de sécurité, et chaque 400 ou 503 deviendrait un 403.
 */
@RestControllerAdvice
class FeedErrors extends ResponseEntityExceptionHandler {
    @ExceptionHandler(DataAccessException.class)
    ResponseEntity<ProblemDetail> unavailable(DataAccessException error) {
        return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE).cacheControl(CacheControl.noStore())
            .body(ProblemDetail.forStatusAndDetail(HttpStatus.SERVICE_UNAVAILABLE, "La projection du fil est momentanément indisponible."));
    }
}
