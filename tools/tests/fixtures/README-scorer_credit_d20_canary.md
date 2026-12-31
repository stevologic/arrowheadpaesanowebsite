# Frozen D20 canary: pre-salvage 2026-12-21-0955

`scorer_credit_d20_canary_2026-12-21-0955.json` is a frozen pre-salvage copy of
`data/narrative_editions/2026-12-21-0955.json` taken from develop
`9df8739c3832a46c8110b695fdcd58d75164d350`.

It is D20's positive (must-flag) canary for
`FrozenScorerCredit.test_e11_unchanged_archives_stay_at_today_lists` when
`changed=True`. The published edition's unnamed-kicker sentences were the
factual error the salvage corrects; the live file therefore must not be the
forced-check fixture.

Do not track live content. Do not rename this file to `edition_*.json` (R5
glob). Loaders, Hugo, `--check-edition`, and archive replay read
`data/narrative_editions/` only.
