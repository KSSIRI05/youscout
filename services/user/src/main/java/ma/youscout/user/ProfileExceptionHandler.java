package ma.youscout.user;

import org.springframework.dao.DataAccessException;
import org.springframework.http.CacheControl;
import org.springframework.http.HttpStatus;
import org.springframework.http.ProblemDetail;
import org.springframework.http.converter.HttpMessageNotReadableException;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;
import org.springframework.web.servlet.mvc.method.annotation.ResponseEntityExceptionHandler;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatusCode;
import org.springframework.http.ResponseEntity;
import org.springframework.transaction.TransactionException;
import org.springframework.web.context.request.WebRequest;

/** Traduit les erreurs de profil et de lecture JSON en réponses application/problem+json. */
@RestControllerAdvice(assignableTypes = {ProfileController.class, AccountAdminController.class, AccountClosureController.class, RelationSnapshotController.class})
class ProfileExceptionHandler extends ResponseEntityExceptionHandler {
    @ExceptionHandler(InvalidProfileException.class)
    ProblemDetail invalidProfile(InvalidProfileException error) {
        var problem = ProblemDetail.forStatusAndDetail(HttpStatus.BAD_REQUEST, error.getMessage());
        problem.setTitle("Profil invalide");
        return problem;
    }

    /** 428 distingue « reconnecte-toi » d'un refus définitif (403) ou d'un jeton invalide (401, qui déclenche un renouvellement). */
    @ExceptionHandler(ReauthenticationRequiredException.class)
    ResponseEntity<ProblemDetail> reauthentication(ReauthenticationRequiredException error) {
        var problem = ProblemDetail.forStatusAndDetail(HttpStatus.PRECONDITION_REQUIRED, "Reconnecte-toi pour confirmer cette action.");
        problem.setTitle("Connexion récente requise");
        return ResponseEntity.status(HttpStatus.PRECONDITION_REQUIRED).cacheControl(CacheControl.noStore()).body(problem);
    }

    // Sans ce gestionnaire, l'erreur passe par /error, refusé par la sécurité : une panne de base deviendrait un 403.
    @ExceptionHandler({DataAccessException.class, TransactionException.class})
    ResponseEntity<ProblemDetail> databaseUnavailable(RuntimeException error) {
        return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE).cacheControl(CacheControl.noStore())
                .body(ProblemDetail.forStatusAndDetail(HttpStatus.SERVICE_UNAVAILABLE, "Profils temporairement indisponibles."));
    }

    @Override
    protected ResponseEntity<Object> handleHttpMessageNotReadable(HttpMessageNotReadableException exception,
            HttpHeaders headers, HttpStatusCode status, WebRequest request) {
        var problem = ProblemDetail.forStatusAndDetail(HttpStatus.BAD_REQUEST, "Le corps doit être un objet JSON valide.");
        problem.setTitle("Requête invalide");
        return handleExceptionInternal(exception, problem, headers, status, request);
    }
}
