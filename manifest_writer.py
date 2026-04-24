"""Parcel layer manifest writer for the parcel processing pipeline.

``ManifestWriter`` maintains a JSON file that maps each processed state
abbreviation to the absolute ArcPy path of its parcel feature class.  This
manifest is consumed by downstream workflows that need to locate the output
layers without traversing the filesystem.

Manifest format::

    {
      "AR": "D:\\...\\corelogic_parcels_Q2_2026\\AR_parcels_Q2_2026.gdb\\AR_parcels",
      "KY": "D:\\...\\corelogic_parcels_Q2_2026\\KY_parcels_Q2_2026.gdb\\KY_parcels"
    }

If the manifest file does not yet exist it is created from scratch.  Existing
entries for states that are not part of the current run are preserved.
"""

import arcpy
import json
import logging
import os

from checkpoint import STEP_MANIFEST
from context import ProcessingContext

logger = logging.getLogger(__name__)


class ManifestWriter:
    """Reads and writes the parcel layer manifest JSON file.

    Args:
        ctx: Shared pipeline context.  Reads ``parcel_folder``,
            ``parcel_manifest``, ``dry_run``, and ``checkpoint``.
    """

    def __init__(self, ctx: ProcessingContext):
        self._ctx = ctx

    def update(self) -> None:
        """Scan the output GDBs and write updated paths to the manifest file.

        Walks every ``.gdb`` entry in the parcel output folder, reads the
        first feature class from each geodatabase, and maps the two-letter
        state abbreviation (derived from the feature class name) to its full
        ArcPy path.  The result is merged with any existing manifest entries
        and written back to disk.

        Skips execution if the step is already checkpointed or if dry-run mode
        is active.
        """
        if self._ctx.checkpoint and self._ctx.checkpoint.is_done(STEP_MANIFEST):
            logger.info("Manifest update already checkpointed, skipping")
            return

        if self._ctx.dry_run:
            logger.info("DRY RUN: would update parcel manifest at %s", self._ctx.parcel_manifest)
            return

        manifest = self._load_manifest()

        for entry in os.listdir(self._ctx.parcel_folder):
            if not entry.endswith('.gdb'):
                continue
            gdb_path = os.path.join(self._ctx.parcel_folder, entry)
            try:
                arcpy.env.workspace = gdb_path
                feature_classes = arcpy.ListFeatureClasses()
                if not feature_classes:
                    logger.warning("No feature classes found in %s", gdb_path)
                    continue

                fc_path      = os.path.join(gdb_path, feature_classes[0])
                abbreviation = feature_classes[0][:2].upper()
                manifest[abbreviation] = fc_path
                logger.info("Manifest updated: %s → %s", abbreviation, fc_path)

            except arcpy.ExecuteError as e:
                logger.error("Failed to list feature classes in %s: %s", gdb_path, e)

        with open(self._ctx.parcel_manifest, 'w') as f:
            json.dump(manifest, f, indent=2)
        logger.info("Manifest written to %s", self._ctx.parcel_manifest)

        if self._ctx.checkpoint:
            self._ctx.checkpoint.mark_done(STEP_MANIFEST)

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _load_manifest(self) -> dict:
        """Load the existing manifest from disk, or return an empty dict.

        An empty or whitespace-only file is treated the same as a missing file
        and returns ``{}``.  This handles the case where the manifest was
        created (e.g. by a previous partial run) but never populated.

        Returns:
            The parsed manifest dict, or ``{}`` if the file does not exist or
            is empty.

        Raises:
            json.JSONDecodeError: If the file exists, is non-empty, but
                contains invalid JSON.
        """
        try:
            with open(self._ctx.parcel_manifest, 'r') as f:
                content = f.read()
        except FileNotFoundError:
            return {}

        if not content.strip():
            logger.debug("Manifest file is empty, starting fresh")
            return {}

        try:
            return json.loads(content)
        except json.JSONDecodeError as e:
            logger.error("Manifest file contains invalid JSON: %s", e)
            raise
