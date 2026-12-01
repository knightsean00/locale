# Run from apps/api. Needs Go 1.22+ and the local Postgres (`make db-up` at the repo root).
DATABASE_URL ?= postgres://locale:locale@localhost:5432/locale?sslmode=disable
export DATABASE_URL

.PHONY: run build test vet refresh

run:
	go run ./cmd/api

build:
	go build -o bin/locale-api ./cmd/api

test:
	go test ./...

vet:
	go vet ./...

# Rebuild the link-back summary and duplicate clusters now instead of waiting
# for the API's timer. Honours LOCALE_DEDUP_COLLAPSE_THRESHOLD.
refresh:
	go run ./cmd/api -refresh
