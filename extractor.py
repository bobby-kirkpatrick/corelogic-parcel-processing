"""County archive extraction for the parcel processing pipeline.

``CountyExtractor`` is the only component with no ArcPy dependency.  It
matches zipped county shapefiles from the CoreLogic raw data directory to
each active state using FIPS codes embedded in the archive filenames, and
unpacks them into per-state temp folders for the merge step that follows.

Archive filename convention (CoreLogic format)::

    XXX{FIPS}{rest_of_name}.zip

where characters at index [3:5] are the two-digit state FIPS code.

Each state extraction is checkpointed individually so that re-runs skip
states that were fully extracted before a failure occurred.
"""

import logging
import os
import shutil
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed

from checkpoint import STEP_EXTRACTED
from context import ProcessingContext
from exceptions import ExtractionError

logger = logging.getLogger(__name__)


class CountyExtractor:
    """Unpacks CoreLogic county archives into per-state temp staging folders.

    Args:
        ctx: Shared pipeline context.  Reads ``raw_data_location``,
            ``temp_folder``, and ``state_codes``.
    """

    def __init__(self, ctx: ProcessingContext):
        self._ctx = ctx

    def extract(self) -> None:
        """Extract county archives for all active states.

        When ``ctx.parallel_workers > 1``, all states are extracted
        concurrently using a ``ThreadPoolExecutor`` (extraction is I/O-bound
        and does not require ArcPy, so threads are sufficient).  Otherwise
        states are processed sequentially.

        Raises:
            ExtractionError: If one or more states fail to extract.  The
                error message lists every failed state so all problems are
                surfaced in a single pass.
        """
        if self._ctx.parallel_workers > 1:
            self._extract_parallel()
        else:
            for state, fips in self._ctx.state_codes.items():
                self._extract_state(state, fips)

    # ------------------------------------------------------------------
    # Parallel extraction
    # ------------------------------------------------------------------

    def _extract_parallel(self) -> None:
        """Extract all states concurrently using a ``ThreadPoolExecutor``.

        Submits one ``_extract_state`` call per state, collects results as
        they complete, and accumulates any failures rather than stopping at
        the first error.  A summary ``ExtractionError`` is raised at the end
        if any state failed, so the pipeline can log and bail out cleanly.

        Raises:
            ExtractionError: If any state extraction raised an exception.
        """
        workers = min(self._ctx.parallel_workers, len(self._ctx.state_codes))
        logger.info(
            "Extracting %d state(s) with up to %d parallel thread(s)",
            len(self._ctx.state_codes),
            workers,
        )

        failures: list[str] = []

        with ThreadPoolExecutor(max_workers=workers) as pool:
            future_to_state = {
                pool.submit(self._extract_state, state, fips): state
                for state, fips in self._ctx.state_codes.items()
            }
            for future in as_completed(future_to_state):
                state = future_to_state[future]
                try:
                    future.result()
                except ExtractionError:
                    failures.append(state)
                except Exception as exc:
                    # Catch anything not already wrapped in ExtractionError
                    # (e.g. an unexpected RuntimeError) so one state's failure
                    # does not abort the remaining futures.
                    logger.error("%s: unexpected extraction error: %s", state, exc)
                    failures.append(state)

        if failures:
            raise ExtractionError(
                f"Extraction failed for {len(failures)} state(s): "
                f"{', '.join(sorted(failures))}"
            )

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _extract_state(self, state: str, fips: str) -> None:
        """Extract all county archives for a single state.

        Skips the state if it is already checkpointed or if the temp folder
        exists from a previous partial run.  In dry-run mode only logs the
        intended action without touching the filesystem.

        Args:
            state: Two-letter state abbreviation (e.g. ``'AR'``).
            fips: Two-digit FIPS code used to match archive filenames
                (e.g. ``'05'``).

        Raises:
            ExtractionError: If the temp folder cannot be created or an
                archive cannot be unpacked.
        """
        if self._ctx.checkpoint and self._ctx.checkpoint.is_done(STEP_EXTRACTED, state):
            logger.info("%s: extraction already checkpointed, skipping", state)
            return

        if self._ctx.dry_run:
            logger.info("DRY RUN: %s: would extract county archives for FIPS '%s'", state, fips)
            return

        temp_state_folder = os.path.join(self._ctx.temp_folder, f'{state}_temp')
        try:
            if os.path.exists(temp_state_folder):
                logger.info("%s: temp folder already exists, skipping extraction", state)
            else:
                os.mkdir(temp_state_folder)

                matched   = 0
                bad_files = 0
                for filename in os.listdir(self._ctx.raw_data_location):
                    if filename[3:5] != fips:
                        continue
                    archive_path = os.path.join(self._ctx.raw_data_location, filename)
                    try:
                        shutil.unpack_archive(archive_path, temp_state_folder)
                        matched += 1
                    except (zlib.error, zipfile.BadZipFile, shutil.ReadError, OSError) as exc:
                        # Log and skip corrupted / unreadable archives so the
                        # rest of the state's counties can still be extracted.
                        logger.warning(
                            "%s: skipping corrupted archive %s — %s: %s",
                            state, filename, type(exc).__name__, exc,
                        )
                        bad_files += 1

                if matched == 0 and bad_files == 0:
                    logger.warning("%s: no county archives matched FIPS '%s'", state, fips)
                else:
                    logger.info(
                        "%s: extracted %d county archive(s)%s",
                        state,
                        matched,
                        f" ({bad_files} corrupted archive(s) skipped)" if bad_files else "",
                    )

            if self._ctx.checkpoint:
                self._ctx.checkpoint.mark_done(STEP_EXTRACTED, state)

        except OSError as e:
            logger.error("Extraction failed for %s (FIPS %s): %s", state, fips, e)
            raise ExtractionError(f"Failed to extract counties for {state}") from e
