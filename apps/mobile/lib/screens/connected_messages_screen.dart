import 'dart:async';
import 'package:flutter/material.dart';
import '../backend/api.dart';
import '../backend/chat_connection.dart';
import '../backend/chat_socket.dart';
import '../backend/connected_session.dart';
import '../core/theme.dart';

/// Messagerie instantanée (U21) : historique Chat, livraison en direct et reprise après coupure.
class ConnectedMessagesScreen extends StatefulWidget {
  const ConnectedMessagesScreen({
    required this.session,
    this.active = true,
    this.initialRecipient,
    this.connector,
    super.key,
  });
  final ConnectedSession session;

  /// La connexion s'ouvre au premier affichage de l'onglet, puis reste ouverte.
  final bool active;
  final String? initialRecipient;

  /// Remplace la connexion WebSocket réelle dans les tests.
  final ChatConnector? connector;
  @override
  State<ConnectedMessagesScreen> createState() =>
      _ConnectedMessagesScreenState();
}

/// Remplace le texte d'un message dont l'expéditeur a fermé son compte (U22).
const deletedText = 'Message supprimé (compte fermé)';

/// Message tapé par l'appelant, pas encore accusé par Chat ; le même identifiant sert au renvoi.
class _Outgoing {
  _Outgoing(this.clientMessageId, this.body);
  final String clientMessageId, body;
  String? failure;
}

class _ConnectedMessagesScreenState extends State<ConnectedMessagesScreen>
    with WidgetsBindingObserver {
  final recipient = TextEditingController();
  final message = TextEditingController();
  late final ChatConnection chat;
  final subscriptions = <StreamSubscription<Object?>>[];
  List<DirectMessage> messages = [];
  final outgoing = <_Outgoing>[];
  List<Map<String, dynamic>> conversations = [];
  int peerDeliveredSeq = 0, peerReadSeq = 0;
  bool foreground = true;
  bool loading = false, started = false;
  String? activeRecipient;

  String? get me => widget.session.profile?.subject;
  bool get hasOlder => messages.isNotEmpty && messages.first.seq > 1;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    final state = WidgetsBinding.instance.lifecycleState;
    foreground = state == null || state == AppLifecycleState.resumed;
    chat = ChatConnection(
      socketUri: widget.session.chatSocketUri,
      token: widget.session.chatToken,
      restSend: widget.session.chatSend,
      connector: widget.connector,
    )..addListener(_changed);
    subscriptions
      ..add(chat.messages.listen(_received))
      ..add(chat.delivered.listen(_peerReceived))
      ..add(chat.read.listen(_peerRead))
      ..add(chat.reconnected.listen((_) => _catchUp()));
    final value = widget.initialRecipient;
    if (value != null) recipient.text = value;
    _startWhenVisible();
  }

  @override
  void didUpdateWidget(ConnectedMessagesScreen oldWidget) {
    super.didUpdateWidget(oldWidget);
    _startWhenVisible();
    if (widget.active && !oldWidget.active) _acknowledge();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    final resumed = state == AppLifecycleState.resumed;
    if (resumed && !foreground) {
      foreground = true;
      _acknowledge();
    }
    foreground = resumed;
  }

  void _startWhenVisible() {
    if (!widget.active || started) return;
    started = true;
    chat.start();
    final value = widget.initialRecipient;
    WidgetsBinding.instance.addPostFrameCallback(
      (_) => value != null ? load() : _loadConversations(),
    );
  }

  void _changed() {
    if (!mounted) return;
    setState(() {});
    // Un accusé tenté hors connexion est perdu : il est renvoyé dès que la liaison est active.
    if (chat.link == ChatLink.live) _acknowledge();
  }

  void _notice(String text) {
    if (mounted) {
      ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(text)));
    }
  }

  Future<void> _loadConversations() async {
    try {
      final list = await widget.session.chatConversations();
      if (mounted) setState(() => conversations = list);
    } catch (_) {
      // La liste est un raccourci : l'identifiant reste saisissable à la main.
    }
  }

  Future<void> load([String? peer]) async {
    final target = (peer ?? recipient.text).trim();
    if (target.isEmpty) return;
    recipient.text = target;
    setState(() {
      loading = true;
      activeRecipient = target;
      messages = [];
      outgoing.clear();
      peerDeliveredSeq = peerReadSeq = 0;
    });
    try {
      final page = await widget.session.chatHistory(target);
      if (!mounted || activeRecipient != target) return;
      _merge(page);
    } catch (_) {
      _notice('Conversation indisponible. Vérifie l’identifiant du joueur.');
    } finally {
      if (mounted) setState(() => loading = false);
    }
  }

  Future<void> loadOlder() async {
    final target = activeRecipient;
    if (target == null || !hasOlder) return;
    try {
      final page = await widget.session.chatHistory(
        target,
        beforeSeq: messages.first.seq,
      );
      if (mounted && activeRecipient == target) _merge(page);
    } catch (_) {
      _notice('Historique indisponible.');
    }
  }

  /// Après une coupure, relit uniquement ce qui suit la dernière séquence connue.
  Future<void> _catchUp() async {
    final target = activeRecipient;
    if (target == null) return _loadConversations();
    try {
      final page = await widget.session.chatHistory(
        target,
        afterSeq: messages.isEmpty ? 0 : messages.last.seq,
      );
      if (mounted && activeRecipient == target) _merge(page);
    } catch (_) {
      // La prochaine reprise ou un rechargement relira l'historique.
    }
  }

  void _merge(Map<String, dynamic> page) {
    final list = (page['messages'] as List)
        .map((item) => DirectMessage.fromJson(item as Map<String, dynamic>))
        .toList();
    setState(() {
      _add(list);
      final delivered = (page['peerDeliveredSeq'] as num?)?.toInt() ?? 0;
      if (delivered > peerDeliveredSeq) peerDeliveredSeq = delivered;
      final read = (page['peerReadSeq'] as num?)?.toInt() ?? 0;
      if (read > peerReadSeq) peerReadSeq = read;
    });
    _acknowledge();
  }

  /// Fusionne par identifiant et trie par séquence : un message reçu deux fois n'apparaît qu'une fois.
  void _add(Iterable<DirectMessage> list) {
    final byId = {for (final m in messages) m.id: m};
    for (final m in list) {
      byId[m.id] = m;
      outgoing.removeWhere((o) => o.clientMessageId == m.clientMessageId);
    }
    messages = byId.values.toList()..sort((a, b) => a.seq.compareTo(b.seq));
  }

  void _acknowledge() {
    final target = activeRecipient;
    if (target == null || messages.isEmpty) return;
    if (messages.any((m) => m.senderSubject == target)) {
      // Lu seulement si la conversation est réellement à l'écran ; sinon, seulement reçu.
      widget.active && foreground
          ? chat.markRead(target, messages.last.seq)
          : chat.markDelivered(target, messages.last.seq);
    }
  }

  void _received(DirectMessage m) {
    final target = activeRecipient;
    if (!mounted) return;
    if (m.senderSubject != me && m.senderSubject != target) {
      chat.markDelivered(m.senderSubject, m.seq);
    }
    if (target == null) {
      _loadConversations();
      return;
    }
    if (m.senderSubject != target && m.recipientSubject != target) return;
    setState(() => _add([m]));
    _acknowledge();
  }

  void _peerReceived(({String peer, int seq}) event) {
    if (mounted &&
        event.peer == activeRecipient &&
        event.seq > peerDeliveredSeq) {
      setState(() => peerDeliveredSeq = event.seq);
    }
  }

  void _peerRead(({String peer, int seq}) event) {
    if (mounted && event.peer == activeRecipient && event.seq > peerReadSeq) {
      setState(() => peerReadSeq = event.seq);
    }
  }

  Future<void> send() async {
    final text = message.text.trim();
    if (activeRecipient == null || text.isEmpty) return;
    final entry = _Outgoing(ChatConnection.newClientMessageId(), text);
    setState(() {
      outgoing.add(entry);
      message.clear();
    });
    await _deliver(entry);
  }

  Future<void> _deliver(_Outgoing entry) async {
    final target = activeRecipient;
    if (target == null) return;
    if (entry.failure != null) setState(() => entry.failure = null);
    try {
      final sent = await chat.send(target, entry.body, entry.clientMessageId);
      if (mounted && activeRecipient == target) setState(() => _add([sent]));
    } on ApiFailure catch (failure) {
      if (mounted) {
        setState(
          () => entry.failure = switch (failure.status) {
            403 => 'Un blocage empêche cet échange.',
            404 => 'Ce joueur est introuvable.',
            400 => 'Le message doit contenir de 1 à 2000 caractères.',
            _ => 'Message non envoyé.',
          },
        );
      }
    } catch (_) {
      if (mounted) setState(() => entry.failure = 'Message non envoyé.');
    }
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    for (final subscription in subscriptions) {
      subscription.cancel();
    }
    chat
      ..removeListener(_changed)
      ..dispose();
    recipient.dispose();
    message.dispose();
    super.dispose();
  }

  bool _unread(Map<String, dynamic> c) =>
      (c['lastMessage'] as Map)['senderSubject'] == c['peerSubject'] &&
      ((c['lastSeq'] as num?) ?? 0) > ((c['myReadSeq'] as num?) ?? 0);

  Widget _bubble({
    required bool mine,
    required String body,
    String? status,
    bool failed = false,
    VoidCallback? onRetry,
  }) {
    final p = context.scout;
    return Align(
      alignment: mine ? Alignment.centerRight : Alignment.centerLeft,
      child: Container(
        constraints: const BoxConstraints(maxWidth: 320),
        margin: const EdgeInsets.only(bottom: 10),
        padding: const EdgeInsets.fromLTRB(14, 10, 14, 10),
        decoration: BoxDecoration(
          color: mine ? p.pelouse : p.surface,
          border: mine ? null : Border.all(color: p.ligne, width: 1.5),
          borderRadius: BorderRadius.only(
            topLeft: const Radius.circular(16),
            topRight: const Radius.circular(16),
            bottomLeft: Radius.circular(mine ? 16 : 4),
            bottomRight: Radius.circular(mine ? 4 : 16),
          ),
        ),
        child: Column(
          crossAxisAlignment: mine
              ? CrossAxisAlignment.end
              : CrossAxisAlignment.start,
          mainAxisSize: MainAxisSize.min,
          children: [
            Text(body, style: TextStyle(color: mine ? p.surPelouse : p.encre)),
            if (status != null)
              Text(
                status,
                style: TextStyle(
                  fontSize: 12,
                  color: mine
                      ? p.surPelouse.withValues(alpha: failed ? 1 : 0.8)
                      : (failed ? p.alerte : p.gradin),
                  fontWeight: failed ? FontWeight.w600 : FontWeight.w400,
                ),
              ),
            if (onRetry != null)
              TextButton(
                style: TextButton.styleFrom(foregroundColor: p.surPelouse),
                onPressed: onRetry,
                child: const Text('Réessayer'),
              ),
          ],
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final p = context.scout;
    return Padding(
      padding: const EdgeInsets.fromLTRB(20, 8, 20, 16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text('Messages', style: Theme.of(context).textTheme.headlineMedium),
          const SizedBox(height: 6),
          Row(
            children: [
              Container(
                width: 8,
                height: 8,
                margin: const EdgeInsets.only(right: 8),
                decoration: BoxDecoration(
                  shape: BoxShape.circle,
                  color: switch (chat.link) {
                    ChatLink.live => p.valide,
                    ChatLink.connecting => p.gradin,
                    ChatLink.offline => p.alerte,
                  },
                ),
              ),
              Expanded(
                child: Text(
                  switch (chat.link) {
                    ChatLink.live =>
                      'En direct · messages enregistrés sur YouScout',
                    ChatLink.connecting => 'Connexion à la messagerie…',
                    ChatLink.offline =>
                      'Hors ligne · reprise automatique, les envois passent par le serveur',
                  },
                  key: const Key('chat-link'),
                  style: TextStyle(color: p.gradin, fontSize: 13),
                ),
              ),
            ],
          ),
          const SizedBox(height: 14),
          Row(
            children: [
              Expanded(
                child: TextField(
                  controller: recipient,
                  decoration: const InputDecoration(
                    labelText: 'Identifiant public du joueur',
                  ),
                  onSubmitted: (_) => load(),
                ),
              ),
              const SizedBox(width: 8),
              IconButton.filled(
                tooltip: 'Ouvrir la conversation',
                onPressed: load,
                icon: const Icon(Icons.arrow_forward),
              ),
            ],
          ),
          if (loading) const LinearProgressIndicator(),
          const SizedBox(height: 8),
          Expanded(
            child: activeRecipient == null
                ? (conversations.isEmpty
                      ? Center(
                          child: Text(
                            'Ouvre une conversation avec l’identifiant du joueur.',
                            textAlign: TextAlign.center,
                            style: TextStyle(color: p.gradin),
                          ),
                        )
                      : ListView(
                          children: [
                            for (final c in conversations)
                              ListTile(
                                title: Text(
                                  c['peerSubject'] as String,
                                  style: _unread(c)
                                      ? const TextStyle(
                                          fontWeight: FontWeight.w700,
                                        )
                                      : null,
                                ),
                                trailing: _unread(c)
                                    ? Icon(
                                        Icons.circle,
                                        size: 12,
                                        color: p.pelouse,
                                        semanticLabel: 'Non lu',
                                      )
                                    : null,
                                subtitle: Text(
                                  (c['lastMessage'] as Map)['redacted'] == true
                                      ? deletedText
                                      : (c['lastMessage'] as Map)['body']
                                            as String,
                                  maxLines: 1,
                                  overflow: TextOverflow.ellipsis,
                                ),
                                onTap: () => load(c['peerSubject'] as String),
                              ),
                          ],
                        ))
                : messages.isEmpty && outgoing.isEmpty
                ? Center(
                    child: Text(
                      'Aucun message pour l’instant.',
                      style: TextStyle(color: p.gradin),
                    ),
                  )
                : ListView(
                    children: [
                      if (hasOlder)
                        Center(
                          child: TextButton(
                            onPressed: loadOlder,
                            child: const Text('Messages plus anciens'),
                          ),
                        ),
                      for (final m in messages)
                        _bubble(
                          mine: m.senderSubject == me,
                          body: m.redacted ? deletedText : m.body,
                          status: m.senderSubject != me
                              ? null
                              : m.seq <= peerReadSeq
                              ? 'Lu'
                              : m.seq <= peerDeliveredSeq
                              ? 'Reçu'
                              : 'Envoyé',
                        ),
                      for (final o in outgoing)
                        _bubble(
                          mine: true,
                          body: o.body,
                          status: o.failure ?? 'Envoi…',
                          failed: o.failure != null,
                          onRetry: o.failure == null ? null : () => _deliver(o),
                        ),
                    ],
                  ),
          ),
          if (activeRecipient != null)
            Row(
              children: [
                Expanded(
                  child: TextField(
                    controller: message,
                    maxLength: 2000,
                    decoration: const InputDecoration(
                      hintText: 'Écrire un message',
                      counterText: '',
                    ),
                    onSubmitted: (_) => send(),
                  ),
                ),
                const SizedBox(width: 8),
                IconButton.filled(
                  tooltip: 'Envoyer le message',
                  onPressed: send,
                  icon: const Icon(Icons.send),
                ),
              ],
            ),
        ],
      ),
    );
  }
}
