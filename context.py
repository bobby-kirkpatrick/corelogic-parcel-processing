"""Shared runtime context for the parcel processing pipeline.

``ProcessingContext`` is a dataclass that acts as the single source of truth
for all configuration values, derived paths, and mutable pipeline state.
Passing one context object to each component rather than growing method
signatures keeps the API stable as new fields are added and makes dry-run /
checkpoint behaviour easy to implement in one place.

The two mutable fields — ``parcel_folder`` and ``temp_folder`` — start as
empty strings and are populated by ``WorkspaceManager.setup()`` before any
other component runs.  The ``checkpoint`` field is attached in
``main.acquire_parcels()`` after the context is constructed.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from checkpoint import Checkpoint


def _current_quarter() -> str:
    """Return the fiscal-quarter label for the current month and year.

    Returns:
        A string of the form ``'Q{1-4}_{YYYY}'``, e.g. ``'Q2_2026'``.
    """
    month = time.strftime("%m")
    year = time.strftime("%Y")
    if month in ('01', '02', '03'):
        return f'Q1_{year}'
    elif month in ('04', '05', '06'):
        return f'Q2_{year}'
    elif month in ('07', '08', '09'):
        return f'Q3_{year}'
    else:
        return f'Q4_{year}'


@dataclass
class ProcessingContext:
    """Immutable configuration and mutable pipeline state for a single run.

    Attributes:
        raw_data_location: Directory containing the CoreLogic zipped county
            shapefiles (``RAW_DATA_LOCATION`` in ``.env``).
        data_workspace: Root output directory for geodatabases and temp files
            (``DATA_WORKSPACE`` in ``.env``).
        parcel_manifest: Absolute path to the JSON manifest file
            (``PARCEL_MANIFEST`` in ``.env``).
        state_codes: Mapping of state abbreviation → FIPS code for every
            active state, e.g. ``{'AR': '05', 'KY': '21'}``.
        state_data: Mapping of state abbreviation → config dict containing at
            minimum a ``'govt_land'`` ArcPy path, e.g.
            ``{'AR': {'govt_land': 'D:\\...\\AR_Government_Land'}}``.
        quarter: Quarter label derived from the run date, e.g. ``'Q2_2026'``.
            Used to name output folders and geodatabases.
        parcel_folder: Absolute path to the quarterly output folder; set by
            ``WorkspaceManager.setup()``.
        temp_folder: Absolute path to the temp staging folder; set by
            ``WorkspaceManager.setup()``.
        dry_run: When ``True``, all components log their intended actions but
            make no filesystem or GIS changes.
        parallel_workers: Maximum number of states to process concurrently.
            ``1`` (default) means strictly sequential execution.  Values of
            2–4 are recommended; extraction uses threads while GIS operations
            use separate processes (each requiring its own ArcGIS licence).
        checkpoint: Checkpoint instance used to persist and detect completed
            steps; attached in ``main.acquire_parcels()``.
    """

    raw_data_location: str
    data_workspace: str
    parcel_manifest: str
    state_codes: dict[str, str]
    state_data: dict[str, dict]
    quarter: str = field(default_factory=_current_quarter)
    parcel_folder: str = ''
    temp_folder: str = ''
    dry_run: bool = False
    parallel_workers: int = 1
    checkpoint: Checkpoint | None = None

    @classmethod
    def from_config(
        cls,
        config: dict,
        dry_run: bool = False,
        parallel_workers: int = 1,
    ) -> ProcessingContext:
        """Construct a ``ProcessingContext`` from the dict returned by ``load_config()``.

        Args:
            config: The configuration dictionary produced by
                ``config_manager.load_config()``.
            dry_run: Passed through to the ``dry_run`` field; see attribute docs.
            parallel_workers: Maximum concurrent states.  ``1`` disables
                parallelism entirely.  Recommended range is 2–4.

        Returns:
            A fully initialised ``ProcessingContext`` with ``parcel_folder``,
            ``temp_folder``, and ``checkpoint`` still at their defaults.
        """
        params = config['acquisition_processing_parameters']
        return cls(
            raw_data_location=params['raw data location'],
            data_workspace=params['data_workspace'],
            parcel_manifest=params['parcel_manifest'],
            state_codes=config['state_codes'],
            state_data=config['states'],
            dry_run=dry_run,
            parallel_workers=max(1, parallel_workers),
        )
