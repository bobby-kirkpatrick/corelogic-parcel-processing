"""ArcPy geoprocessing operations for the parcel processing pipeline.

``ParcelProcessor`` contains all direct ArcPy calls in the pipeline.  Isolating
the GIS work here means the other components (extraction, workspace setup,
manifest writing) can be tested without an ArcGIS Pro licence, and the ArcPy
surface is small enough to mock effectively in integration tests.

Processing sequence per state:

1. **merge_counties** — merge all county shapefiles into a single state feature
   class inside the state's File Geodatabase.
2. **add_fields** — add computed attribute fields and populate them with
   calculated values (parcel area, normalised mail address, zip truncation).
3. **calc_govt_overlap** — intersect parcels with government land, dissolve the
   result by parcel, calculate the overlap percentage, and write it back to the
   parcel feature class.

Each method checkpoints per state so a failure on state *N* of 50 does not
require reprocessing states 1 through *N-1*.

Parallel execution
------------------
When ``ctx.parallel_workers > 1``, each method dispatches pending states to a
``ProcessPoolExecutor``.  ArcPy is **not** thread-safe, but each worker process
gets its own Python interpreter and therefore its own ArcPy/licence instance,
making process-based parallelism safe.

All ArcPy logic lives in module-level ``_worker_*`` functions rather than class
methods because ``ProcessPoolExecutor`` on Windows uses *spawn* to create
subprocesses, which requires every submitted callable to be picklable — and
bound instance methods are not.
"""

import arcpy
import logging
import os
import shutil
import time
from concurrent.futures import ProcessPoolExecutor, as_completed

from checkpoint import STEP_FIELDS, STEP_MERGED, STEP_OVERLAP
from constants import (
    DISSOLVE_EXCLUDE_FIELDS,
    GH_PARCEL_ACRES_FIELD,
    MAIL_ADDR_FIELD,
    MAIL_ZIP_FIELD,
    OVERLAP_ACRES_FIELD,
    OVERLAP_FIELDS,
    OVERLAP_PERC_FIELD,
    PARCEL_FIELDS,
    PARCEL_ID_FIELD,
)
from context import ProcessingContext
from exceptions import GISProcessingError

logger = logging.getLogger(__name__)


# ===========================================================================
# Module-level worker functions
# (must be at module scope so ProcessPoolExecutor can pickle them on Windows)
# ===========================================================================

def _worker_merge(state: str, temp_folder: str, output: str) -> tuple[str, str, int]:
    """Merge county shapefiles into a single state feature class.

    Designed to run in a subprocess spawned by ``ProcessPoolExecutor``.  All
    arguments and the return value must be picklable.

    Args:
        state: Two-letter state abbreviation (used for logging only).
        temp_folder: Absolute path to the per-state temp staging folder
            containing the unpacked ``.shp`` files.
        output: Absolute ArcPy path for the output feature class inside the
            state's File Geodatabase.

    Returns:
        A three-tuple ``(state, output_path, shapefile_count)``.  A count of
        ``0`` means the output already existed and was not recreated.

    Raises:
        arcpy.ExecuteError: If the ArcPy Merge operation fails.
        OSError: If the temp folder cannot be listed or removed.
        RuntimeError: If no shapefiles are found in the temp folder.
    """
    import arcpy  # re-import inside worker process

    if arcpy.Exists(output):
        return state, output, 0

    shapefiles = [
        os.path.join(temp_folder, f)
        for f in os.listdir(temp_folder)
        if f.endswith('.shp')
    ]
    if not shapefiles:
        raise RuntimeError(f"{state}: no shapefiles found in {temp_folder}")

    arcpy.Merge_management(shapefiles, output)
    shutil.rmtree(temp_folder, ignore_errors=True)
    return state, output, len(shapefiles)


def _worker_add_fields(state: str, path: str) -> str:
    """Add schema fields and calculate their values on a merged state layer.

    Designed to run in a subprocess spawned by ``ProcessPoolExecutor``.

    Args:
        state: Two-letter state abbreviation (used for logging only).
        path: Absolute ArcPy path to the merged state feature class.

    Returns:
        The state abbreviation on success (allows the caller to identify which
        future completed).

    Raises:
        arcpy.ExecuteError: If any ArcPy field operation fails.
        RuntimeError: If an unexpected runtime error occurs.
    """
    import arcpy  # re-import inside worker process
    from constants import (
        GH_PARCEL_ACRES_FIELD,
        MAIL_ADDR_FIELD,
        MAIL_ZIP_FIELD,
        PARCEL_FIELDS,
    )

    existing = {f.name for f in arcpy.ListFields(path)}
    to_add   = [f.to_list() for f in PARCEL_FIELDS if f.name not in existing]

    if to_add:
        arcpy.management.AddFields(path, to_add)

    arcpy.CalculateFields_management(
        in_table=path,
        expression_type="PYTHON3",
        fields=[
            [GH_PARCEL_ACRES_FIELD, "!shape.area@acres!"],
            [MAIL_ADDR_FIELD, "!MAIL_NBR! + ' ' + !MAIL_DIR! + ' ' + !MAIL_STR! + ' ' + !MAIL_MODE!"],
            [MAIL_ZIP_FIELD, f"!{MAIL_ZIP_FIELD}![:5]"],
        ],
    )
    arcpy.management.CalculateField(
        path, MAIL_ADDR_FIELD,
        f"' '.join(!{MAIL_ADDR_FIELD}!.split())",
        "PYTHON3",
    )
    return state


def _worker_overlap(
    state: str,
    path: str,
    govt_land: str,
    gdb: str,
) -> tuple[str, float]:
    """Calculate the government-land overlap percentage for each parcel.

    Designed to run in a subprocess spawned by ``ProcessPoolExecutor``.

    Intermediate feature classes are given deterministic names so that ArcPy's
    ``Exists`` check allows the worker to resume from the last completed
    sub-step if a previous run failed partway through.

    Args:
        state: Two-letter state abbreviation.
        path: Absolute ArcPy path to the merged state parcel feature class.
        govt_land: Absolute ArcPy path to the government land feature class
            for this state.
        gdb: Absolute path to the state's File Geodatabase (used to locate
            intermediate layers).

    Returns:
        A two-tuple ``(state, elapsed_seconds)``.

    Raises:
        arcpy.ExecuteError: If any ArcPy operation fails.
        KeyError: If a required field is missing from the feature class.
        RuntimeError: For unexpected runtime errors.
    """
    import arcpy  # re-import inside worker process
    from constants import (
        DISSOLVE_EXCLUDE_FIELDS,
        GH_PARCEL_ACRES_FIELD,
        OVERLAP_ACRES_FIELD,
        OVERLAP_FIELDS,
        OVERLAP_PERC_FIELD,
        PARCEL_ID_FIELD,
    )

    t0             = time.perf_counter()
    dissolved_govt = os.path.join(gdb, f'{state}_dissolved_govt_features')
    intx_output    = os.path.join(gdb, f'{state}_govt_private_intx')
    dissolved_intx = os.path.join(gdb, f'{state}_dissolved_intx_private_govt_features')

    if arcpy.Exists(dissolved_govt):
        pass  # already done in a previous (partial) run
    else:
        arcpy.Dissolve_management(govt_land, dissolved_govt)

    if arcpy.Exists(intx_output):
        pass
    else:
        arcpy.Intersect_analysis([dissolved_govt, path], intx_output)

    intx_fields     = [f.name for f in arcpy.ListFields(intx_output)]
    dissolve_fields = [f for f in intx_fields if f not in DISSOLVE_EXCLUDE_FIELDS]

    if arcpy.Exists(dissolved_intx):
        pass
    else:
        arcpy.Dissolve_management(intx_output, dissolved_intx, dissolve_fields)

    existing = {f.name for f in arcpy.ListFields(dissolved_intx)}
    to_add   = [f.to_list() for f in OVERLAP_FIELDS if f.name not in existing]
    if to_add:
        arcpy.management.AddFields(dissolved_intx, to_add)

    arcpy.management.CalculateField(
        dissolved_intx, OVERLAP_ACRES_FIELD, "!shape.area@acres!", "PYTHON3"
    )
    arcpy.management.CalculateField(
        dissolved_intx, OVERLAP_PERC_FIELD,
        f"(!{OVERLAP_ACRES_FIELD}! / !{GH_PARCEL_ACRES_FIELD}!) * 100",
        "PYTHON3",
    )

    overlap_dict: dict[str, float] = {}
    with arcpy.da.SearchCursor(dissolved_intx, [PARCEL_ID_FIELD, OVERLAP_PERC_FIELD]) as cursor:
        for row in cursor:
            overlap_dict[row[0]] = row[1]

    with arcpy.da.UpdateCursor(path, [PARCEL_ID_FIELD, OVERLAP_PERC_FIELD]) as cursor:
        for row in cursor:
            row[1] = overlap_dict.get(row[0], 0)
            cursor.updateRow(row)

    arcpy.Delete_management([dissolved_govt, intx_output, dissolved_intx])
    return state, time.perf_counter() - t0


# ===========================================================================
# ParcelProcessor class
# ===========================================================================

class ParcelProcessor:
    """Executes ArcPy geoprocessing for merging, field calculation, and overlap analysis.

    Args:
        ctx: Shared pipeline context.  Reads ``parcel_folder``, ``temp_folder``,
            ``quarter``, ``state_codes``, ``state_data``, ``dry_run``,
            ``parallel_workers``, and ``checkpoint``.
    """

    def __init__(self, ctx: ProcessingContext):
        self._ctx = ctx

    # ------------------------------------------------------------------
    # Public pipeline methods
    # ------------------------------------------------------------------

    def merge_counties(self) -> dict[str, str]:
        """Merge per-county shapefiles into one feature class per state.

        Reads shapefiles from each state's temp staging folder, merges them
        into the state's File Geodatabase, and removes the temp folder on
        success.  States that are already checkpointed or whose output already
        exists are skipped.

        When ``ctx.parallel_workers > 1``, pending states are dispatched to a
        ``ProcessPoolExecutor`` so multiple merges run concurrently — each in
        its own ArcGIS Pro process with its own licence checkout.

        Returns:
            A dict mapping state abbreviation → absolute path to the merged
            feature class, e.g. ``{'AR': 'D:\\...\\AR_parcels_Q2_2026.gdb\\AR_parcels'}``.
            States that could not be merged are omitted from the dict.
        """
        merged:  dict[str, str]         = {}
        pending: dict[str, tuple]       = {}

        for state in self._ctx.state_codes:
            gdb    = self._gdb_path(state)
            output = os.path.join(gdb, f'{state}_parcels')

            if self._ctx.checkpoint and self._ctx.checkpoint.is_done(STEP_MERGED, state):
                logger.info("%s: merge already checkpointed, skipping", state)
                merged[state] = output
                continue

            if self._ctx.dry_run:
                logger.info("DRY RUN: %s: would merge county shapefiles → %s", state, output)
                merged[state] = output
                continue

            temp_folder = os.path.join(self._ctx.temp_folder, f'{state}_temp')
            pending[state] = (temp_folder, output)

        if pending:
            if self._ctx.parallel_workers > 1:
                self._merge_parallel(pending, merged)
            else:
                self._merge_sequential(pending, merged)

        logger.info("Merge complete for %d state(s): %s", len(merged), list(merged.keys()))
        return merged

    def add_fields(self, merged: dict[str, str]) -> None:
        """Add schema fields and calculate their values for each merged state layer.

        Fields added are defined in ``constants.PARCEL_FIELDS``.  Fields that
        already exist in the schema are skipped, making this method safe to re-run.

        Calculations performed:

        * ``gh_parcel_acres`` — shape area converted to acres.
        * ``mail_addr`` — concatenation of CoreLogic address component fields,
          collapsed to single spaces.
        * ``MAIL_ZIP`` — truncated to the first five characters.

        When ``ctx.parallel_workers > 1``, pending states are dispatched to a
        ``ProcessPoolExecutor``.

        Args:
            merged: Dict of ``{state: feature_class_path}`` returned by
                ``merge_counties()``.
        """
        pending: dict[str, str] = {}

        for state, path in merged.items():
            if self._ctx.checkpoint and self._ctx.checkpoint.is_done(STEP_FIELDS, state):
                logger.info("%s: field processing already checkpointed, skipping", state)
                continue

            if self._ctx.dry_run:
                logger.info("DRY RUN: %s: would add and calculate parcel fields", state)
                continue

            pending[state] = path

        if pending:
            if self._ctx.parallel_workers > 1:
                self._fields_parallel(pending)
            else:
                self._fields_sequential(pending)

    def calc_govt_overlap(self, merged: dict[str, str]) -> None:
        """Calculate the percentage of each parcel covered by government land.

        For each state the method:

        1. Dissolves the government land layer into a single footprint polygon.
        2. Intersects the dissolved footprint with the parcel layer.
        3. Dissolves the intersection by parcel to aggregate multi-part govt
           polygons within a single parcel.
        4. Calculates overlap acres and percentage on the dissolved intersection.
        5. Joins the percentage back to the parcel layer via a SearchCursor /
           UpdateCursor pair keyed on ``parcel_id``.
        6. Deletes all intermediate layers from the GDB.

        Intermediate layers use deterministic names so the method can resume
        from the last completed sub-step on re-run.

        When ``ctx.parallel_workers > 1``, pending states are dispatched to a
        ``ProcessPoolExecutor``.

        Args:
            merged: Dict of ``{state: feature_class_path}`` returned by
                ``merge_counties()``.

        Raises:
            GISProcessingError: If any state's overlap calculation raises an
                unrecoverable exception.
        """
        pending: dict[str, tuple] = {}

        for state, path in merged.items():
            if self._ctx.checkpoint and self._ctx.checkpoint.is_done(STEP_OVERLAP, state):
                logger.info("%s: overlap calculation already checkpointed, skipping", state)
                continue

            if self._ctx.dry_run:
                logger.info("DRY RUN: %s: would calculate govt land overlap", state)
                continue

            if state not in self._ctx.state_data:
                logger.warning("%s: no govt_land in config, skipping overlap", state)
                continue

            govt_land = self._ctx.state_data[state]['govt_land']
            gdb       = self._gdb_path(state)
            pending[state] = (path, govt_land, gdb)

        if pending:
            if self._ctx.parallel_workers > 1:
                self._overlap_parallel(pending)
            else:
                self._overlap_sequential(pending)

    # ------------------------------------------------------------------
    # Sequential helpers
    # ------------------------------------------------------------------

    def _merge_sequential(
        self,
        pending: dict[str, tuple],
        merged: dict[str, str],
    ) -> None:
        """Run merge sequentially for all pending states."""
        for state, (temp_folder, output) in pending.items():
            try:
                _, output_path, count = _worker_merge(state, temp_folder, output)
                if count == 0:
                    logger.info("%s: merged output already exists, skipping", state)
                else:
                    logger.info("%s: merged %d shapefile(s)", state, count)
                merged[state] = output_path
                if self._ctx.checkpoint:
                    self._ctx.checkpoint.mark_done(STEP_MERGED, state)
            except RuntimeError as e:
                logger.warning("%s: skipping merge — %s", state, e)
            except arcpy.ExecuteError as e:
                logger.error("%s: ArcPy merge failed: %s", state, e)
            except OSError as e:
                logger.error("%s: filesystem error during merge: %s", state, e)

    def _fields_sequential(self, pending: dict[str, str]) -> None:
        """Run field addition sequentially for all pending states."""
        for state, path in pending.items():
            try:
                _worker_add_fields(state, path)
                logger.info("%s: fields calculated", state)
                if self._ctx.checkpoint:
                    self._ctx.checkpoint.mark_done(STEP_FIELDS, state)
            except arcpy.ExecuteError as e:
                logger.error("%s: ArcPy error during field processing: %s", state, e)
            except RuntimeError as e:
                logger.error("%s: runtime error during field processing: %s", state, e)

    def _overlap_sequential(self, pending: dict[str, tuple]) -> None:
        """Run govt overlap sequentially for all pending states.

        Raises:
            GISProcessingError: On any ArcPy or runtime error.
        """
        for state, (path, govt_land, gdb) in pending.items():
            try:
                _, elapsed = _worker_overlap(state, path, govt_land, gdb)
                logger.info("%s: overlap complete (%.1fs)", state, elapsed)
                if self._ctx.checkpoint:
                    self._ctx.checkpoint.mark_done(STEP_OVERLAP, state)
            except arcpy.ExecuteError as e:
                logger.error("%s: ArcPy error during overlap: %s", state, e)
                raise GISProcessingError(f"Overlap calculation failed for {state}") from e
            except (KeyError, RuntimeError) as e:
                logger.error("%s: error during overlap: %s", state, e)
                raise GISProcessingError(f"Overlap calculation failed for {state}") from e

    # ------------------------------------------------------------------
    # Parallel helpers
    # ------------------------------------------------------------------

    def _merge_parallel(
        self,
        pending: dict[str, tuple],
        merged: dict[str, str],
    ) -> None:
        """Dispatch merge workers concurrently via ``ProcessPoolExecutor``.

        Args:
            pending: Dict of ``{state: (temp_folder, output)}`` for states
                that still need to be merged.
            merged: Accumulator dict; successful results are added here.
        """
        workers = min(self._ctx.parallel_workers, len(pending))
        logger.info(
            "Merging %d state(s) with up to %d parallel worker(s)",
            len(pending),
            workers,
        )
        with ProcessPoolExecutor(max_workers=workers) as pool:
            future_to_state = {
                pool.submit(_worker_merge, state, temp_folder, output): state
                for state, (temp_folder, output) in pending.items()
            }
            for future in as_completed(future_to_state):
                state = future_to_state[future]
                try:
                    _, output_path, count = future.result()
                    if count == 0:
                        logger.info("%s: merged output already exists, skipping", state)
                    else:
                        logger.info("%s: merged %d shapefile(s)", state, count)
                    merged[state] = output_path
                    if self._ctx.checkpoint:
                        self._ctx.checkpoint.mark_done(STEP_MERGED, state)
                except RuntimeError as e:
                    logger.warning("%s: skipping merge — %s", state, e)
                except Exception as e:
                    logger.error("%s: merge failed: %s", state, e)

    def _fields_parallel(self, pending: dict[str, str]) -> None:
        """Dispatch field-calculation workers concurrently via ``ProcessPoolExecutor``.

        Args:
            pending: Dict of ``{state: feature_class_path}`` for states that
                still need field processing.
        """
        workers = min(self._ctx.parallel_workers, len(pending))
        logger.info(
            "Adding fields for %d state(s) with up to %d parallel worker(s)",
            len(pending),
            workers,
        )
        with ProcessPoolExecutor(max_workers=workers) as pool:
            future_to_state = {
                pool.submit(_worker_add_fields, state, path): state
                for state, path in pending.items()
            }
            for future in as_completed(future_to_state):
                state = future_to_state[future]
                try:
                    future.result()
                    logger.info("%s: fields calculated", state)
                    if self._ctx.checkpoint:
                        self._ctx.checkpoint.mark_done(STEP_FIELDS, state)
                except Exception as e:
                    logger.error("%s: field processing failed: %s", state, e)

    def _overlap_parallel(self, pending: dict[str, tuple]) -> None:
        """Dispatch overlap workers concurrently via ``ProcessPoolExecutor``.

        Collects all failures before raising so the log captures every failed
        state in one run.

        Args:
            pending: Dict of ``{state: (path, govt_land, gdb)}`` for states
                that still need overlap calculation.

        Raises:
            GISProcessingError: If any state raises during overlap calculation.
                The exception message lists all failed states.
        """
        workers = min(self._ctx.parallel_workers, len(pending))
        logger.info(
            "Calculating overlap for %d state(s) with up to %d parallel worker(s)",
            len(pending),
            workers,
        )
        failures: list[str] = []

        with ProcessPoolExecutor(max_workers=workers) as pool:
            future_to_state = {
                pool.submit(_worker_overlap, state, path, govt_land, gdb): state
                for state, (path, govt_land, gdb) in pending.items()
            }
            for future in as_completed(future_to_state):
                state = future_to_state[future]
                try:
                    _, elapsed = future.result()
                    logger.info("%s: overlap complete (%.1fs)", state, elapsed)
                    if self._ctx.checkpoint:
                        self._ctx.checkpoint.mark_done(STEP_OVERLAP, state)
                except Exception as e:
                    logger.error("%s: overlap failed: %s", state, e)
                    failures.append(state)

        if failures:
            raise GISProcessingError(
                f"Overlap calculation failed for {len(failures)} state(s): "
                f"{', '.join(sorted(failures))}"
            )

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _gdb_path(self, state: str) -> str:
        """Return the absolute path to the state's File Geodatabase.

        Args:
            state: Two-letter state abbreviation.

        Returns:
            Absolute path string, e.g.
            ``'D:\\processed_data\\corelogic_parcels_Q2_2026\\AR_parcels_Q2_2026.gdb'``.
        """
        return os.path.join(self._ctx.parcel_folder, f'{state}_parcels_{self._ctx.quarter}.gdb')
