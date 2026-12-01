-- +goose Up
INSERT INTO tag (slug, label, kind) VALUES ('volunteering', 'Volunteering', 'category');

-- +goose Down
DELETE FROM event_tag WHERE tag_id = (SELECT id FROM tag WHERE slug = 'volunteering');
DELETE FROM tag WHERE slug = 'volunteering';
