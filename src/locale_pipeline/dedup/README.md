# dedup

Stage 2, in shadow mode: finds duplicate candidates across sources and writes `merge_candidate` rows for human review. It merges nothing; `merge.py` is implemented but off. Prefers false splits over false merges. Reads `event` rows produced by `project/`; the read API and review use the candidates. Tunables are in `packages/dedup.yaml`.

- `run.py`: CLI (sweep, `--dry-run`, `--report`, `--explain`, `--measure-blocking`).
- `blocking.py`: candidate-pair retrieval; `blockers.py`: hard vetoes.
- `score.py`, `similarity.py`: abstain-aware scoring over pure similarity functions.
- `candidates.py`, `cluster.py`: per-pair verdicts and clustering into groups.
- `store.py`: reads and writes `merge_candidate`; `views.py`, `policy.py`: input shapes and tunables.

Run with `make dedup` (after `make project`).
