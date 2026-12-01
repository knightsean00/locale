-- +goose Up
CREATE TYPE tag_kind   AS ENUM ('category','genre','format','audience','accessibility');
CREATE TYPE tag_source AS ENUM ('llm','rule','manual','feed');

-- CLOSED vocabulary. The LLM picks from this; invented tags go to
-- suggested_tags and never reach the UI until a human promotes them.
CREATE TABLE tag (
  id        bigserial PRIMARY KEY,
  slug      text NOT NULL UNIQUE,
  label     text NOT NULL,
  parent_id bigint REFERENCES tag(id) ON DELETE SET NULL,
  kind      tag_kind NOT NULL
);

CREATE TABLE event_tag (
  event_id bigint NOT NULL REFERENCES event(id) ON DELETE CASCADE,
  tag_id   bigint NOT NULL REFERENCES tag(id)   ON DELETE CASCADE,
  source   tag_source NOT NULL,
  score    numeric CHECK (score BETWEEN 0 AND 1),
  PRIMARY KEY (event_id, tag_id)
);
CREATE INDEX event_tag_tag_ix ON event_tag (tag_id);

CREATE TABLE suggested_tag (
  id         bigserial PRIMARY KEY,
  label      text NOT NULL,
  seen_count int NOT NULL DEFAULT 1,
  promoted   boolean NOT NULL DEFAULT false,
  UNIQUE (label)
);

INSERT INTO tag (slug, label, kind) VALUES
  ('music','Music','category'), ('sport','Sport & Activity','category'),
  ('theatre','Theatre','category'), ('comedy','Comedy','category'),
  ('exhibition','Exhibition','category'), ('film','Film','category'),
  ('talk','Talk & Lecture','category'), ('community','Community','category'),
  ('food-drink','Food & Drink','category'), ('market','Market','category'),
  ('workshop','Workshop','category'), ('family','Family','category'),
  ('nightlife','Nightlife','category'), ('literature','Literature','category'),
  ('free','Free','format'), ('outdoor','Outdoor','format'),
  ('drop-in','Drop-in','format'), ('ticketed','Ticketed','format'),
  ('wheelchair-accessible','Wheelchair accessible','accessibility'),
  ('over-18','18+','audience'), ('all-ages','All ages','audience');

-- +goose Down
DROP TABLE suggested_tag;
DROP TABLE event_tag;
DROP TABLE tag;
DROP TYPE tag_source;
DROP TYPE tag_kind;
