# Twin Image Drift — t_1c02e249

- Date: 2026-11-29
- Image SHA before: 97f7e4b66147cff9143925ac1d2717f7e1bbb2469b2811257892e31548106e8b (hermes-estate-twin:latest)
- Interim install: anthropic==0.125.0 + docstring-parser==0.18.0 via host wheels + docker cp + pip install --no-index --find-links (offline)
- Durable fix: commit dd8f79714a on branch tmp-landing adds anthropic==0.125.0 + docstring-parser==0.18.0 to sync/requirements-twin-runtime.txt
- Drift until next sanctioned image rebuild (Dockerfile bakes requirements-twin-runtime.txt at build time)
- Container not recreated; image unchanged.
