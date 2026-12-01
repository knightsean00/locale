-- +goose Up
-- Duplicate clusters for the read API. The API collapses each cluster to one
-- item at read time; nothing in event or merge_candidate is changed, so
-- emptying this table undoes every collapse.
--
-- One row per member event, representative included. The API fills it (see
-- RefreshDuplicateClusters) from merge_candidate with its own, configurable
-- score threshold; it is a read model, not a source of truth.
CREATE TABLE read_duplicate_cluster (
  event_id          bigint PRIMARY KEY REFERENCES event(id) ON DELETE CASCADE,
  representative_id bigint NOT NULL REFERENCES event(id) ON DELETE CASCADE,
  -- member whose price the cluster shows: the representative's when known
  price_event_id    bigint NOT NULL REFERENCES event(id) ON DELETE CASCADE
);

CREATE INDEX read_duplicate_cluster_rep_ix ON read_duplicate_cluster (representative_id);

-- +goose Down
DROP TABLE read_duplicate_cluster;
