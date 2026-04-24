"""Per-state, per-step checkpoint system for resume-on-failure.

The ``Checkpoint`` class persists pipeline progress to a JSON file after every
successfully completed step.  On re-run the file is loaded and completed steps
are skipped, so a failure mid-run does not require reprocessing already-finished
states.

Checkpoint file location::

    {DATA_WORKSPACE}/parcel_checkpoint_{quarter}.json

File schema example::

    {
      "workspace_setup": true,
      "states": {
        "AR": {
          "extracted": true,
          "merged": true,
          "fields_added": false
        },
        "KY": {}
      }
    }

Step name constants (``STEP_*``) are imported by each pipeline component that
records progress, keeping the string values in one authoritative place.

To restart a run from scratch, delete the checkpoint file or remove the
relevant state entry from it.
"""
from __future__ import annotations

import json
import logging
import os
import threading

logger = logging.getLogger(__name__)

# Pipeline step identifiers written to the checkpoint file.
STEP_WORKSPACE = 'workspace_setup'
STEP_EXTRACTED = 'extracted'
STEP_MERGED    = 'merged'
STEP_FIELDS    = 'fields_added'
STEP_OVERLAP   = 'overlap_calculated'
STEP_MANIFEST  = 'manifest_updated'


class Checkpoint:
    """Reads and writes pipeline progress to a JSON checkpoint file.

    Each call to ``mark_done()`` immediately persists the updated state to
    disk, so a crash between steps loses at most the progress of the
    current step.

    Args:
        path: Absolute path to the checkpoint JSON file.
        dry_run: When ``True``, ``mark_done()`` updates in-memory state but
            never writes to disk, keeping the filesystem unchanged.

    Example::

        cp = Checkpoint.load('/data/parcel_checkpoint_Q2_2026.json')
        if not cp.is_done(STEP_EXTRACTED, 'AR'):
            # ... perform extraction ...
            cp.mark_done(STEP_EXTRACTED, 'AR')
    """

    def __init__(self, path: str, dry_run: bool = False):
        self.path = path
        self.dry_run = dry_run
        self._data: dict = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Pickle support (required for ProcessPoolExecutor on Windows)
    # ------------------------------------------------------------------

    def __getstate__(self) -> dict:
        """Return picklable state, excluding the non-picklable threading lock."""
        state = self.__dict__.copy()
        del state['_lock']
        return state

    def __setstate__(self, state: dict) -> None:
        """Restore instance state and recreate the threading lock after unpickling."""
        self.__dict__.update(state)
        self._lock = threading.Lock()

    @classmethod
    def load(cls, path: str, dry_run: bool = False) -> 'Checkpoint':
        """Load an existing checkpoint file, or start fresh if none exists.

        Args:
            path: Path to the checkpoint JSON file.
            dry_run: Passed through to the returned instance; see class docs.

        Returns:
            A ``Checkpoint`` instance populated from the file on disk, or an
            empty instance if the file does not yet exist.
        """
        cp = cls(path=path, dry_run=dry_run)
        if os.path.exists(path):
            with open(path) as f:
                cp._data = json.load(f)
            logger.info("Resuming from checkpoint: %s", path)
        return cp

    def is_done(self, step: str, state: str | None = None) -> bool:
        """Return ``True`` if the given step has been marked complete.

        Args:
            step: One of the ``STEP_*`` constants defined in this module.
            state: Two-letter state abbreviation for per-state steps, or
                ``None`` for pipeline-wide steps (e.g. ``STEP_WORKSPACE``).

        Returns:
            ``True`` if the step was previously marked done, ``False`` otherwise.
        """
        if state:
            return self._data.get('states', {}).get(state, {}).get(step, False)
        return self._data.get(step, False)

    def mark_done(self, step: str, state: str | None = None) -> None:
        """Record a step as complete and persist the checkpoint to disk.

        This method is thread-safe: concurrent calls from multiple worker
        threads or processes will not corrupt the checkpoint file.

        Args:
            step: One of the ``STEP_*`` constants defined in this module.
            state: Two-letter state abbreviation for per-state steps, or
                ``None`` for pipeline-wide steps.
        """
        with self._lock:
            if state:
                self._data.setdefault('states', {}).setdefault(state, {})[step] = True
            else:
                self._data[step] = True
            if not self.dry_run:
                self._save()

    def _save(self) -> None:
        """Write the current checkpoint state to disk."""
        with open(self.path, 'w') as f:
            json.dump(self._data, f, indent=2)
        logger.debug("Checkpoint saved: %s", self.path)
