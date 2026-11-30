package ma.youscout.user;

/** Action sensible demandée avec une connexion trop ancienne : le client renvoie le joueur vers Keycloak. */
class ReauthenticationRequiredException extends RuntimeException {}
