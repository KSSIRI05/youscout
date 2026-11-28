-- U07 : description facultative portée par VideoPublished v2 ; NULL pour les événements antérieurs.
ALTER TABLE feed_entries ADD COLUMN description VARCHAR(500);
