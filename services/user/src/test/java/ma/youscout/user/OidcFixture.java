package ma.youscout.user;
import com.nimbusds.jose.*;
import com.nimbusds.jose.crypto.RSASSASigner;
import com.nimbusds.jose.jwk.*;
import com.nimbusds.jose.jwk.gen.RSAKeyGenerator;
import com.nimbusds.jwt.*;
import com.sun.net.httpserver.HttpServer;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.Date;
import java.util.concurrent.atomic.AtomicReference;
/** Fournit une clé RSA et un serveur JWKS locaux pour tester des JWT sans dépendre de Keycloak. */
final class OidcFixture {
    final RSAKey key;
    final HttpServer server;
    final AtomicReference<String> requestId = new AtomicReference<>();
    final AtomicReference<String> authorization = new AtomicReference<>();
    // Doublure de l'API d'administration Keycloak : jeton client_credentials puis appels enregistrés.
    final java.util.List<String> keycloakCalls = new java.util.concurrent.CopyOnWriteArrayList<>();
    final java.util.Set<String> keycloakMissing = java.util.concurrent.ConcurrentHashMap.newKeySet();
    volatile boolean keycloakDown;
    // Nombre d'appels d'administration à refuser en 401 (jeton mis en cache révoqué) et de jetons délivrés.
    final java.util.concurrent.atomic.AtomicInteger rejectNextAdminCalls = new java.util.concurrent.atomic.AtomicInteger();
    final java.util.concurrent.atomic.AtomicInteger tokensIssued = new java.util.concurrent.atomic.AtomicInteger();
    // Doublures des routes internes d'effacement (U22), une par service : "VIDEO alice Bearer kc-admin-token".
    final java.util.List<String> purgeCalls = new java.util.concurrent.CopyOnWriteArrayList<>();
    final java.util.Set<String> purgeFailing = java.util.concurrent.ConcurrentHashMap.newKeySet();
    // La clé privée reste dans le test ; le serveur ne publie que sa partie publique.
    OidcFixture() {
        try {
            key = new RSAKeyGenerator(2048).keyID("test-key").generate();
            server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
            server.createContext("/jwks", e -> {
                byte[] body = new JWKSet(key.toPublicJWK()).toString().getBytes(StandardCharsets.UTF_8);
                e.getResponseHeaders().set("Content-Type", "application/json");
                e.sendResponseHeaders(200, body.length); e.getResponseBody().write(body); e.close();
            });
            server.createContext("/v1/users/session", e -> {
                requestId.set(e.getRequestHeaders().getFirst("X-Request-Id"));
                authorization.set(e.getRequestHeaders().getFirst("Authorization"));
                byte[] body = "{\"service\":\"stub-user\"}".getBytes(StandardCharsets.UTF_8);
                e.getResponseHeaders().set("Content-Type", "application/json");
                e.sendResponseHeaders(200, body.length); e.getResponseBody().write(body); e.close();
            });
            server.createContext("/realms/youscout/protocol/openid-connect/token", e -> {
                String form = new String(e.getRequestBody().readAllBytes(), StandardCharsets.UTF_8);
                boolean valid = form.contains("grant_type=client_credentials") && form.contains("client_id=youscout-user-admin")
                    && form.contains("client_secret=test-admin-secret");
                if (valid && !keycloakDown) tokensIssued.incrementAndGet();
                byte[] body = (valid ? "{\"access_token\":\"kc-admin-token\",\"expires_in\":300}" : "{}").getBytes(StandardCharsets.UTF_8);
                e.getResponseHeaders().set("Content-Type", "application/json");
                e.sendResponseHeaders(valid && !keycloakDown ? 200 : 401, body.length); e.getResponseBody().write(body); e.close();
            });
            server.createContext("/admin/realms/youscout/users/", e -> {
                String id = e.getRequestURI().getPath().split("/")[5];
                String body = new String(e.getRequestBody().readAllBytes(), StandardCharsets.UTF_8);
                boolean revoked = rejectNextAdminCalls.getAndUpdate(n -> Math.max(0, n - 1)) > 0;
                int status = keycloakDown ? 500 : revoked || !"Bearer kc-admin-token".equals(e.getRequestHeaders().getFirst("Authorization")) ? 401
                    : keycloakMissing.contains(id) ? 404 : 204;
                if (status == 204) keycloakCalls.add(e.getRequestMethod() + " " + e.getRequestURI().getPath().substring("/admin/realms/youscout".length()) + " " + body);
                e.sendResponseHeaders(status, -1); e.close();
            });
            for (String service : java.util.List.of("video", "social", "rating", "chat", "skill", "notification")) {
                server.createContext("/" + service + "/internal/accounts/", e -> {
                    String name = service.toUpperCase(java.util.Locale.ROOT);
                    String subject = e.getRequestURI().getPath().substring(("/" + service + "/internal/accounts/").length());
                    boolean ok = e.getRequestMethod().equals("DELETE") && !purgeFailing.contains(name);
                    if (ok) purgeCalls.add(name + " " + subject + " " + e.getRequestHeaders().getFirst("Authorization"));
                    e.sendResponseHeaders(ok ? 204 : 503, -1); e.close();
                });
            }
            server.start();
        } catch (Exception e) { throw new IllegalStateException(e); }
    }
    String base() { return "http://127.0.0.1:" + server.getAddress().getPort(); }
    String token(String issuer, String audience, Instant expiry, boolean wrongKey) {
        return token(issuer, audience, expiry, wrongKey, "player-123", null, "test-player");
    }
    String profileToken(String subject, String name, String username) {
        return token(base(), "youscout-api", Instant.now().plusSeconds(300), false, subject, name, username);
    }
    /** Jeton d'une session dont la saisie des identifiants date de {@code authTime} (null : claim absent). */
    String sessionToken(String subject, Object authTime) {
        try {
            var claims = new JWTClaimsSet.Builder().issuer(base()).audience("youscout-api").subject(subject)
                .issueTime(Date.from(Instant.now())).expirationTime(Date.from(Instant.now().plusSeconds(300)))
                .claim("auth_time", authTime).claim("realm_access", java.util.Map.of("roles", java.util.List.of("user"))).build();
            var jwt = new SignedJWT(new JWSHeader.Builder(JWSAlgorithm.RS256).keyID("test-key").build(), claims);
            jwt.sign(new RSASSASigner(key));
            return jwt.serialize();
        } catch (Exception e) { throw new IllegalStateException(e); }
    }
    private String token(String issuer, String audience, Instant expiry, boolean wrongKey,
                         String subject, String name, String username) {
        try {
            var claims = new JWTClaimsSet.Builder().issuer(issuer).audience(audience).subject(subject)
                .claim("auth_time", Instant.now().getEpochSecond()).claim("name", name).claim("preferred_username", username).issueTime(Date.from(Instant.now().minusSeconds(600)))
                .claim("realm_access", java.util.Map.of("roles", java.util.List.of("user")))
                .expirationTime(Date.from(expiry)).build();
            var jwt = new SignedJWT(new JWSHeader.Builder(JWSAlgorithm.RS256).keyID("test-key").build(), claims);
            jwt.sign(new RSASSASigner(wrongKey ? new RSAKeyGenerator(2048).generate() : key));
            return jwt.serialize();
        } catch (Exception e) { throw new IllegalStateException(e); }
    }
    // Permet de fabriquer des claims de rôles valides ou malformés pour tester les refus.
    String rolesToken(Object realm, Object clientRoles, String scope, Instant expires) {
        try {
            var claims = new JWTClaimsSet.Builder().issuer(base()).audience("youscout-api").subject("role-test")
                .claim("realm_access", realm).claim("resource_access", clientRoles).claim("scope", scope)
                .issueTime(Date.from(Instant.now().minusSeconds(600))).expirationTime(Date.from(expires)).build();
            var jwt = new SignedJWT(new JWSHeader.Builder(JWSAlgorithm.RS256).keyID("test-key").build(), claims);
            jwt.sign(new RSASSASigner(key));
            return jwt.serialize();
        } catch (Exception e) { throw new IllegalStateException(e); }
    }
    String roleToken(String... roles) {
        return rolesToken(java.util.Map.of("roles", java.util.List.of(roles)), null, null, Instant.now().plusSeconds(300));
    }
    String validToken() { return token(base(), "youscout-api", Instant.now().plusSeconds(300), false); }
}
