CREATE TABLE trigger_state (
  singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
  generation INTEGER NOT NULL CHECK (generation BETWEEN 0 AND 9007199254740991),
  acknowledged INTEGER NOT NULL CHECK (acknowledged BETWEEN 0 AND generation)
);
INSERT INTO trigger_state VALUES (1, 0, 0);

CREATE TABLE received_notifications (
  fingerprint TEXT PRIMARY KEY,
  received_at INTEGER NOT NULL
);
CREATE INDEX received_notifications_by_age ON received_notifications (received_at, fingerprint);

CREATE TRIGGER mark_notification_received
AFTER INSERT ON received_notifications
BEGIN
  UPDATE trigger_state SET generation = generation + 1 WHERE singleton = 1;
END;
