# HUB release governance

Repository: datamines2210-coder/hub

## Promotion

Feature, hotfix and governance branches must enter develop
through a pull request.

Promote develop to staging, then staging to main.

Every promotion must pass HUB CI.

Production deployment is a separate authorized operation.

## Security

Production Git credentials must be read-only.
Never commit credentials, runtime databases or backups.
Use repository-scoped, temporary administrative credentials.

## Subscription limitation

The current private repository subscription does not enforce
branch or tag protection. Pull request promotion is an
operational requirement, not a server-enforced guarantee.

Do not bypass CI, rewrite release history or modify the
original baseline tag.

## Baseline

hub-baseline-20261205 remains the original source baseline.

The historical baseline manifest must not be rewritten to
represent later releases.

## CI limitations

Initial CI validates Python syntax, JSON, repository hygiene,
common credential patterns and pull request promotion sources.

It is not a full application regression or security audit.
