// Command api serves the Locale read API.
package main

import (
	"context"
	"errors"
	"flag"
	"log"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"

	"locale/api/internal/api"
)

const defaultDatabaseURL = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"

func env(key, def string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return def
}

func main() {
	refreshOnce := flag.Bool("refresh", false, "refresh the read model once and exit")
	flag.Parse()
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	cfg, err := pgxpool.ParseConfig(env("DATABASE_URL", defaultDatabaseURL))
	if err != nil {
		log.Fatal("invalid DATABASE_URL")
	}
	// The planner's JIT costs more than these queries take to run.
	cfg.ConnConfig.RuntimeParams["jit"] = "off"
	cfg.ConnConfig.RuntimeParams["statement_timeout"] = "10000"
	pool, err := pgxpool.NewWithConfig(ctx, cfg)
	if err != nil {
		log.Fatalf("database: %v", err)
	}
	defer pool.Close()

	threshold, err := api.ParseCollapseThreshold(os.Getenv("LOCALE_DEDUP_COLLAPSE_THRESHOLD"))
	if err != nil {
		log.Fatal(err)
	}
	grace, err := api.ParseStartedGrace(os.Getenv("LOCALE_STARTED_GRACE"))
	if err != nil {
		log.Fatal(err)
	}
	store := api.NewStore(pool, pool.Ping)
	store.SetStartedGrace(grace)
	store.SetCollapseThreshold(threshold)
	if *refreshOnce {
		if err := store.RefreshReadModel(ctx); err != nil {
			log.Fatalf("read model refresh failed: %v", err)
		}
		return
	}
	if every, err := time.ParseDuration(env("LOCALE_REFRESH_INTERVAL", "5m")); err == nil && every > 0 {
		go refreshLoop(ctx, store, every)
	}
	maxBBox, err := api.ParseMaxBBoxDeg2(os.Getenv("LOCALE_MAX_BBOX_DEG2"))
	if err != nil {
		log.Fatal(err)
	}
	srv := api.NewServer(store, api.NewGeocoder(""), env("LOCALE_DEFAULT_CITY", "london"))
	srv.SetMaxBBoxDeg2(maxBBox)
	srv.SetStartedGrace(grace)
	httpSrv := &http.Server{
		Addr:              env("LOCALE_API_ADDR", ":8787"),
		Handler:           srv.Handler(),
		ReadHeaderTimeout: 5 * time.Second,
		WriteTimeout:      30 * time.Second,
	}
	go func() {
		<-ctx.Done()
		shutdown, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		_ = httpSrv.Shutdown(shutdown)
	}()
	log.Printf("locale api listening on %s", httpSrv.Addr)
	if err := httpSrv.ListenAndServe(); !errors.Is(err, http.ErrServerClosed) {
		log.Fatal(err)
	}
}

// refreshLoop keeps the link-back summary and duplicate clusters close to what the pipeline wrote.
func refreshLoop(ctx context.Context, store *api.PgStore, every time.Duration) {
	t := time.NewTicker(every)
	defer t.Stop()
	for {
		if err := store.RefreshReadModel(ctx); err != nil && ctx.Err() == nil {
			log.Printf("read model refresh failed: %v", err)
		}
		select {
		case <-ctx.Done():
			return
		case <-t.C:
		}
	}
}
