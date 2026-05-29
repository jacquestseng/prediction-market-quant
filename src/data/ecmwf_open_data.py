"""ECMWF Open Data provider — companion to gfs_ensemble.py.

ECMWF released its ENS (51-member) and HRES forecasts on the Open
Data programme in 2026. The free tier covers 0.4° gridded fields, 4
cycles per day (00/06/12/18Z), out to 240 hours. Per the NCEP TIGGE
verification dataset, ECMWF ENS beats GEFS on day-1 CRPS for ~80% of
US stations, so combining the two is the right move — but ECMWF alone
already covers a lot of ground.

This file is currently a STUB in the audit-50 cold-start build. The
strategy ships with the MockEnsembleProvider so paper-mode validation
doesn't depend on live data flow. When the operator wires live
forecasts, the cleanest path is:

  1. ``pip install ecmwf-opendata`` (the official Python client).
  2. Replace the stub ``fetch_members`` below with a real call.
  3. Update ``CompositeProvider`` wiring in the strategy factory.

Reference:
  https://www.ecmwf.int/en/forecasts/datasets/open-data
  ROADMAP.md §4.1
"""
from __future__ import annotations

from datetime import date as date_cls
from typing import Optional

from src.core.logging import get_logger
from src.data.ensemble_forecast import (
    CachedFileProvider,
    EnsembleForecast,
    EnsembleProvider,
    Variable,
)

logger = get_logger(__name__)


class ECMWFOpenDataProvider(EnsembleProvider):
    """ECMWF Open Data provider stub.

    Same fail-CLOSED semantics as ``NomadsGEFSProvider``: returns None
    on any failure, caller skips the market.
    """

    def __init__(
        self,
        *,
        cache: Optional[CachedFileProvider] = None,
        n_members: int = 51,
    ) -> None:
        self.cache = cache or CachedFileProvider()
        self.n_members = n_members

    def fetch(
        self,
        *,
        station: str,
        valid_date: date_cls,
        variable: Variable,
    ) -> Optional[EnsembleForecast]:
        # Cache short-circuit only — same posture as GEFS provider.
        return self.cache.fetch(
            station=station, valid_date=valid_date, variable=variable,
        )

    def prefetch(
        self,
        *,
        station: str,
        valid_date: date_cls,
        variable: Variable,
    ) -> Optional[EnsembleForecast]:
        logger.info(
            "ecmwf_prefetch_stub_called",
            extra={
                "station": station,
                "valid_date": valid_date.isoformat(),
                "variable": variable,
                "hint": (
                    "Live ECMWF Open Data fetch is not yet implemented; "
                    "see module docstring for the integration path."
                ),
            },
        )
        return None


__all__ = ["ECMWFOpenDataProvider"]
