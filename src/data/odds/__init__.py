"""Sharp-bookmaker odds data layer (audit-67) for the sharp-anchored sports
market-making strategy.

Decoded from the operator-supplied Reddit spec + research
(notes/sharp_anchored_sports_mm_analysis_2026-06-06.md): get the SHARP CONSENSUS
fair probability for a sports match (de-vigged bookmaker odds), and MAKE markets
on Kalshi/PM at fair ± offset. This package is the DATA half:

  - devig.py       : pure odds math (decimal/American ↔ probability, 2-way de-vig)
  - provider.py    : the OddsProvider ABC + a file provider (offline/test) + the
                     The-Odds-API provider (the real source, API-key gated)
  - fair_value.py  : aggregate multiple books' de-vigged probs into ONE robust
                     consensus fair probability per event

The strategy + event-mapping consume this package; it has NO dependency on the
strategy or the venues (clean one-way layering). READ-ONLY: no orders here.
"""
