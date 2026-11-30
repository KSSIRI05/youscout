import 'dart:async';
import 'package:flutter/foundation.dart';
import 'api.dart';
import 'auth.dart';
import 'chat_connection.dart';

/// État du compte réel, indépendant du store de démonstration.
class ConnectedSession extends ChangeNotifier {
  ConnectedSession({required this.auth, required this.api});
  final AuthDriver auth;
  final BackendApi api;
  SessionTokens? _tokens;
  Future<SessionTokens>? _refreshing;
  int _generation = 0;
  bool _disposed = false;
  bool busy = false;
  bool get signedIn => _tokens != null;
  String? error;
  // Information affichée sur l'accueil après une action réussie qui ferme la session.
  String? notice;
  AccountProfile? profile;
  List<CatalogueItem> skills = [], hashtags = [];
  final Set<String> following = {};
  String skillQuery = '', hashtagQuery = '';
  bool moreSkills = false, moreHashtags = false;
  static const pageSize = 20;

  void _notify() {
    if (!_disposed) notifyListeners();
  }

  String _message(Object e) => switch (e) {
    ApiFailure() => e.message,
    AuthFailure() => e.message,
    _ => 'Connexion impossible. Vérifie le réseau et réessaie.',
  };

  Future<void> _run(Future<void> Function() action) async {
    if (busy || _disposed) return;
    busy = true;
    error = null;
    _notify();
    try {
      await action();
    } catch (e) {
      if (!_disposed) error = _message(e);
    } finally {
      busy = false;
      _notify();
    }
  }

  Future<void> initialize() => _run(() async {
    api.config.validate();
    final tokens = await auth.resume();
    if (tokens != null) {
      _tokens = tokens;
      await _load();
    }
  });

  Future<void> login({bool register = false}) => _run(() async {
    notice = null;
    final tokens = await auth.login(register: register);
    if (tokens != null) {
      _tokens = tokens;
      await _load();
    }
  });

  /// Connexion récente exigée par User pour fermer le compte. Sur le web, la page part vers Keycloak
  /// et l'application redémarre au retour ; ailleurs, la nouvelle session remplace l'ancienne.
  Future<void> reauthenticate() => _run(() async {
    final before = profile?.subject;
    final tokens = await auth.login(reauthenticate: true);
    if (tokens == null) return;
    _clear();
    _tokens = tokens;
    await _load();
    closureNeedsLogin = false;
    notice = profile?.subject == before
        ? 'Identité confirmée. Tu as 5 minutes pour fermer ton compte.'
        : 'Tu es connecté avec un autre compte.';
  });

  Future<SessionTokens> _refresh() async {
    final current = _tokens;
    if (current == null) {
      throw const AuthFailure('Reconnecte-toi pour continuer.', expired: true);
    }
    final generation = _generation;
    // Un seul renouvellement évite de réutiliser simultanément un refresh token à usage unique.
    final pending = _refreshing ??= auth.refresh(current);
    try {
      final renewed = await pending;
      if (generation != _generation || _disposed) {
        throw const AuthFailure('Session fermée.', expired: true);
      }
      _tokens = renewed;
      return renewed;
    } on AuthFailure catch (e) {
      if (e.expired && generation == _generation) _clear();
      rethrow;
    } finally {
      if (identical(_refreshing, pending)) _refreshing = null;
    }
  }

  Future<Object?> _request(
    String method,
    String path, {
    Map<String, Object>? body,
    Map<String, String>? query,
    Map<String, String>? headers,
  }) async {
    var tokens = _tokens;
    if (tokens == null) {
      throw const AuthFailure('Reconnecte-toi pour continuer.', expired: true);
    }
    final generation = _generation;
    if (!tokens.expiresAt.isAfter(
      DateTime.now().add(const Duration(seconds: 30)),
    )) {
      tokens = await _refresh();
    }
    Object? result;
    try {
      result = await api.send(
        method,
        path,
        tokens.access,
        body: body,
        query: query,
        headers: headers,
      );
    } on ApiFailure catch (e) {
      if (e.status != 401) rethrow;
      tokens = await _refresh();
      try {
        result = await api.send(
          method,
          path,
          tokens.access,
          body: body,
          query: query,
          headers: headers,
        );
      } on ApiFailure catch (retryError) {
        if (retryError.status == 401 && generation == _generation) _clear();
        rethrow;
      }
    }
    // Une réponse de l'ancien compte ne peut pas réapparaître après sa déconnexion.
    if (_disposed || generation != _generation) {
      throw const AuthFailure('Session fermée.');
    }
    return result;
  }

  Future<Map<String, dynamic>> _object(
    String method,
    String path, {
    Map<String, Object>? body,
    Map<String, String>? query,
  }) async =>
      await _request(method, path, body: body, query: query)
          as Map<String, dynamic>;

  /// Réutilise le renouvellement Keycloak, y compris pour les appels idempotents.
  Future<Map<String, dynamic>> videoGet(
    String path, {
    Map<String, String>? query,
  }) => _object('GET', path, query: query);

  Future<Map<String, dynamic>> feedGet({
    int offset = 0,
    bool followingOnly = false,
  }) => _object(
    'GET',
    '/v1/feed',
    query: {'offset': '$offset', 'following': '$followingOnly'},
  );

  Future<Map<String, dynamic>> publicProfile(String subject) =>
      _object('GET', '/v1/users/${Uri.encodeComponent(subject)}');

  Future<Map<String, dynamic>> followUser(
    String subject, {
    required bool follow,
  }) => _object(
    follow ? 'PUT' : 'DELETE',
    '/v1/users/${Uri.encodeComponent(subject)}/follow',
  );

  Future<Map<String, dynamic>> socialGet(
    String path, {
    Map<String, String>? query,
  }) => _object('GET', '/v1/social/$path', query: query);

  Future<Map<String, dynamic>> socialPost(
    String path,
    Map<String, Object> body,
  ) => _object('POST', '/v1/social/$path', body: body);

  Future<Map<String, dynamic>> socialPut(String path) =>
      _object('PUT', '/v1/social/$path');

  Future<void> socialDelete(String path) async =>
      _request('DELETE', '/v1/social/$path');

  Future<List<Map<String, dynamic>>> socialList(
    String path, {
    Map<String, String>? query,
  }) async => (await _request('GET', '/v1/social/$path', query: query) as List)
      .cast<Map<String, dynamic>>();

  /// Jeton valable au moins une minute : la connexion Chat le renvoie avant son expiration.
  Future<ChatToken> chatToken() async {
    var tokens = _tokens;
    if (tokens == null) {
      throw const AuthFailure('Reconnecte-toi pour continuer.', expired: true);
    }
    if (!tokens.expiresAt.isAfter(
      DateTime.now().add(const Duration(seconds: 60)),
    )) {
      tokens = await _refresh();
    }
    return (access: tokens.access, expiresAt: tokens.expiresAt);
  }

  /// Même hôte que l'API ; `wss` dès que l'API est servie en HTTPS.
  Uri get chatSocketUri {
    final uri = Uri.parse('${api.config.api}/v1/chat/ws');
    return uri.replace(scheme: uri.scheme == 'https' ? 'wss' : 'ws');
  }

  /// Notifications de l'appelant, plus récentes d'abord ; `before` reprend après la dernière reçue.
  Future<List<Map<String, dynamic>>> notifications({String? before}) async =>
      (await _request(
                'GET',
                '/v1/notifications',
                query: {'limit': '20', 'before': ?before},
              )
              as List)
          .cast<Map<String, dynamic>>();

  Future<int> unreadNotifications() async =>
      ((await _object('GET', '/v1/notifications/unread-count'))['count'] as num)
          .toInt();

  Future<void> markNotificationRead(String id) async =>
      _request('POST', '/v1/notifications/${Uri.encodeComponent(id)}/read');

  Future<void> markAllNotificationsRead() async =>
      _request('POST', '/v1/notifications/read-all');

  /// U21 : conversations récentes de l'appelant.
  Future<List<Map<String, dynamic>>> chatConversations() async =>
      (await _request('GET', '/v1/conversations') as List)
          .cast<Map<String, dynamic>>();

  /// Page de la conversation ; `afterSeq` reprend après une reconnexion, `beforeSeq` remonte.
  Future<Map<String, dynamic>> chatHistory(
    String peer, {
    int? afterSeq,
    int? beforeSeq,
  }) => _object(
    'GET',
    '/v1/conversations/${Uri.encodeComponent(peer)}/messages',
    query: {
      'afterSeq': ?afterSeq?.toString(),
      'beforeSeq': ?beforeSeq?.toString(),
    },
  );

  /// Envoi REST de secours ; idempotent pour un même `clientMessageId`.
  Future<Map<String, dynamic>> chatSend(
    String peer,
    String clientMessageId,
    String body,
  ) => _object(
    'POST',
    '/v1/conversations/${Uri.encodeComponent(peer)}/messages',
    body: {'clientMessageId': clientMessageId, 'body': body},
  );

  /// U15 : moyennes par compétence et note de l'appelant pour une vidéo.
  Future<Map<String, dynamic>> videoRatings(String videoId) =>
      _object('GET', '/v1/ratings/videos/${Uri.encodeComponent(videoId)}');

  /// Note une compétence de 1 à 5 ; `score` null retire la note.
  Future<Map<String, dynamic>> rateSkill(
    String videoId,
    String skillId,
    int? score,
  ) => _object(
    score == null ? 'DELETE' : 'PUT',
    '/v1/ratings/videos/${Uri.encodeComponent(videoId)}/skills/${Uri.encodeComponent(skillId)}',
    body: score == null ? null : {'score': score},
  );

  Future<Map<String, dynamic>> publishVideo(String id) =>
      videoRequest('/v1/videos/$id/publish');

  /// Le serveur renvoie 204, y compris si la vidéo était déjà supprimée.
  Future<void> deleteVideo(String id) async =>
      _request('DELETE', '/v1/videos/${Uri.encodeComponent(id)}');

  Future<Map<String, dynamic>> videoRequest(
    String path, {
    Map<String, Object>? body,
    String? idempotencyKey,
  }) async =>
      await _request(
            'POST',
            path,
            body: body,
            headers: idempotencyKey == null
                ? null
                : {'Idempotency-Key': idempotencyKey},
          )
          as Map<String, dynamic>;

  Future<List<CatalogueItem>> _page(
    String path, {
    String? q,
    int offset = 0,
  }) async {
    final data = await _object(
      'GET',
      path,
      query: {'limit': '$pageSize', 'offset': '$offset', 'q': ?q},
    );
    return (data['items'] as List)
        .map((item) => CatalogueItem.fromJson(item as Map<String, dynamic>))
        .toList();
  }

  Future<void> _load() async {
    profile = AccountProfile.fromJson(await _object('GET', '/v1/users/me'));
    // Recharge les abonnements par pages, au lieu de supposer qu'une page contient tout.
    final ids = <String>{};
    for (var offset = 0; ; offset += pageSize) {
      if (offset > 10000) {
        throw const ApiFailure(
          400,
          'La liste des abonnements dépasse la limite de consultation.',
        );
      }
      final page = await _page('/v1/hashtags/following', offset: offset);
      ids.addAll(page.map((item) => item.id));
      if (page.length < pageSize) break;
    }
    following
      ..clear()
      ..addAll(ids);
    skills = await _page('/v1/skills', q: skillQuery);
    moreSkills = skills.length == pageSize;
    hashtags = await _page('/v1/hashtags', q: hashtagQuery);
    moreHashtags = hashtags.length == pageSize;
  }

  Future<void> reload() => _run(_load);

  Future<void> saveProfile(String name, String biography) => _run(() async {
    if (name.trim().isEmpty ||
        name.trim().runes.length > 80 ||
        biography.runes.length > 500) {
      throw const ApiFailure(
        400,
        'Nom : 1 à 80 caractères ; biographie : 500 maximum.',
      );
    }
    profile = AccountProfile.fromJson(
      await _object(
        'PATCH',
        '/v1/users/me',
        body: {'displayName': name.trim(), 'biography': biography},
      ),
    );
  });

  Future<void> search({
    required bool tags,
    required String query,
    bool next = false,
  }) => _run(() async {
    final q = next ? (tags ? hashtagQuery : skillQuery) : query;
    if (q.runes.length > 80) {
      throw const ApiFailure(400, 'Recherche : 80 caractères maximum.');
    }
    final current = tags ? hashtags : skills;
    final offset = next ? current.length : 0;
    final page = await _page(
      tags ? '/v1/hashtags' : '/v1/skills',
      q: q,
      offset: offset,
    );
    if (tags) {
      hashtagQuery = q;
      hashtags = next ? [...current, ...page] : page;
      moreHashtags = page.length == pageSize && offset + pageSize <= 10000;
    } else {
      skillQuery = q;
      skills = next ? [...current, ...page] : page;
      moreSkills = page.length == pageSize && offset + pageSize <= 10000;
    }
  });

  Future<void> toggleHashtag(CatalogueItem tag) => _run(() async {
    final remove = following.contains(tag.id);
    await _request(
      remove ? 'DELETE' : 'PUT',
      '/v1/hashtags/${Uri.encodeComponent(tag.id)}/follow',
    );
    remove ? following.remove(tag.id) : following.add(tag.id);
  });

  Future<void> createAndFollow(String name) => _run(() async {
    if (name.trim().isEmpty) throw const ApiFailure(400, 'Indique un hashtag.');
    final tag = CatalogueItem.fromJson(
      await _object('POST', '/v1/hashtags', body: {'name': name.trim()}),
    );
    await _request('PUT', '/v1/hashtags/${Uri.encodeComponent(tag.id)}/follow');
    following.add(tag.id);
    hashtagQuery = '';
    hashtags = await _page('/v1/hashtags', q: '');
    moreHashtags = hashtags.length == pageSize;
  });

  void _clear() {
    _generation++;
    _tokens = null;
    profile = null;
    following.clear();
    skills = [];
    hashtags = [];
    skillQuery = '';
    hashtagQuery = '';
    moreSkills = false;
    moreHashtags = false;
    closureNeedsLogin = false;
    _notify();
  }

  /// La dernière demande de fermeture a été refusée faute de connexion récente.
  bool closureNeedsLogin = false;

  /// U22 : User vérifie la saisie FERMER et révoque aussitôt les sessions Keycloak ;
  /// les jetons locaux sont oubliés sans appel de déconnexion, devenu inutile.
  Future<void> closeAccount(String confirmation) => _run(() async {
    closureNeedsLogin = false;
    try {
      await _request(
        'POST',
        '/v1/users/me/closure',
        body: {'confirmation': confirmation},
      );
    } on ApiFailure catch (failure) {
      if (failure.status != 428) rethrow;
      // Connexion trop ancienne : rien n'a été fermé.
      closureNeedsLogin = true;
      return;
    }
    _clear();
    notice =
        'Ton compte est en cours de fermeture. Tes vidéos, likes, commentaires, '
        'notes, abonnements et le texte de tes messages seront effacés dans les '
        'prochaines minutes.';
  });

  Future<void> logout() => _run(() async {
    final tokens = _tokens;
    _clear();
    if (tokens != null) {
      try {
        await auth.logout(tokens);
      } catch (_) {
        throw const AuthFailure(
          'Session locale fermée. La déconnexion du serveur n’a pas pu être confirmée.',
        );
      }
    }
  });

  @override
  void dispose() {
    _disposed = true;
    _generation++;
    _tokens = null;
    auth.dispose();
    api.dispose();
    super.dispose();
  }
}
