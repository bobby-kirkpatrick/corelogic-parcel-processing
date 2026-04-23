"""Workspace setup for the parcel processing pipeline.

``WorkspaceManager`` is responsible for creating the three types of output
location required before any GIS work can begin:

1. The quarterly parcel folder (e.g. ``corelogic_parcels_Q2_2026/``).
2. A shared ``temp/`` folder for intermediate extraction staging.
3. One File Geodatabase per active state inside the parcel folder.

All three creation steps are treated as a single atomic unit from a checkpoint
perspective: if ``STEP_WORKSPACE`` is marked complete the entire method is
skipped, but the derived paths are still computed and written to the context
so that downstream components can reference them.
"""

import arcpy
import logging
import os

from checkpoint import STEP_WORKSPACE
from context import ProcessingContext
from exceptions import WorkspaceError

logger = logging.getLogger(__name__)


class WorkspaceManager:
    """Creates and validates the output folder structure for a processing run.

    Args:
        ctx: Shared pipeline context.  ``setup()`` writes ``parcel_folder``
            and ``temp_folder`` back onto this object so all downstream
            components can read them.
    """

    def __init__(self, ctx: ProcessingContext):
        self._ctx = ctx

    def setup(self) -> None:
        """Create the parcel folder, temp folder, and per-state GDBs.

        Path values are always computed and written to the context, even when
        the step is checkpointed or skipped in dry-run mode, so that downstream
        components have valid paths to work with.

        Raises:
            WorkspaceError: If a directory or GDB cannot be created.
        """
        parcel_folder = os.path.join(self._ctx.data_workspace, f'corelogic_parcels_{self._ctx.quarter}')
        temp_folder   = os.path.join(self._ctx.data_workspace, 'temp')

        if self._ctx.checkpoint and self._ctx.checkpoint.is_done(STEP_WORKSPACE):
            logger.info("Workspace setup already checkpointed, skipping")
            self._ctx.parcel_folder = parcel_folder
            self._ctx.temp_folder   = temp_folder
            return

        self._ctx.parcel_folder = self._create_folder(parcel_folder, label="Parcel folder")
        self._ctx.temp_folder   = self._create_folder(temp_folder,   label="Temp folder")
        self._create_state_gdbs()

        if self._ctx.checkpoint:
            self._ctx.checkpoint.mark_done(STEP_WORKSPACE)

    def gdb_path(self, state: str) -> str:
        """Return the absolute path to the File Geodatabase for a given state.

        Args:
            state: Two-letter state abbreviation (e.g. ``'AR'``).

        Returns:
            Absolute path string ending in ``'{state}_parcels_{quarter}.gdb'``.
        """
        return os.path.join(self._ctx.parcel_folder, f'{state}_parcels_{self._ctx.quarter}.gdb')

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _create_folder(self, path: str, label: str) -> str:
        """Create a directory at *path* if it does not already exist.

        In dry-run mode the intended action is logged but no directory is made.

        Args:
            path: Absolute directory path to create.
            label: Human-readable label used in log messages (e.g. ``'Parcel folder'``).

        Returns:
            The same *path* that was passed in, whether it was created or
            already existed.

        Raises:
            WorkspaceError: If the directory cannot be created due to an OS error.
        """
        if self._ctx.dry_run:
            logger.info("DRY RUN: would create %s: %s", label.lower(), path)
            return path
        try:
            if os.path.exists(path):
                logger.info("%s already exists: %s", label, path)
            else:
                os.mkdir(path)
                logger.info("%s created: %s", label, path)
        except OSError as e:
            raise WorkspaceError(f"Failed to create {label.lower()} '{path}': {e}") from e
        return path

    def _create_state_gdbs(self) -> None:
        """Create one File Geodatabase per active state inside the parcel folder.

        Raises:
            WorkspaceError: If ArcPy cannot create a GDB.
        """
        for state in self._ctx.state_codes:
            gdb_path = self.gdb_path(state)
            gdb_name = os.path.basename(gdb_path)
            if self._ctx.dry_run:
                logger.info("DRY RUN: would create GDB: %s", gdb_path)
                continue
            try:
                if arcpy.Exists(gdb_path):
                    logger.info("State GDB already exists: %s", gdb_path)
                else:
                    arcpy.CreateFileGDB_management(self._ctx.parcel_folder, gdb_name)
                    logger.info("State GDB created: %s", gdb_path)
            except arcpy.ExecuteError as e:
                logger.error("Failed to create GDB for %s: %s", state, e)
                raise WorkspaceError(f"GDB creation failed for {state}") from e
