# Kerf

GRBL laser engraving and cutting application (work in progress), tuned first for the ATOMSTACK A5 with the R3 rotary.

- Spec and plan: [`docs/specs/001-kerf-laser-app/`](docs/specs/001-kerf-laser-app/)
- Set up: `uv sync`
- Docs site: https://bsommers.github.io/kerf/ (build locally with `uv run --only-group docs zensical serve`)
- Verify: `scripts/verify.sh --quick` (lint, types, smoke and unit tests) or `scripts/verify.sh` (every tier except hardware-in-the-loop)

## License

Kerf is free software, licensed under the [GNU General Public License v3.0 or later](LICENSE).
