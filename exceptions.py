"""Custom exception hierarchy for the CoreLogic parcel processing pipeline.

Raising domain-specific exceptions lets callers in ``main.py`` catch and
surface meaningful messages without inspecting arcpy or OS internals directly.
Each exception maps to a distinct failure stage so the top-level handler can
report exactly where the pipeline broke.
"""


class ConfigValidationError(Exception):
    """Raised when configuration loaded from ``.env`` or ``config.yaml`` is invalid.

    Common causes include missing required environment variables, filesystem
    paths that do not exist, or unrecognised state codes in ``ACTIVE_STATES``.
    This exception is always raised before any GIS work begins, so catching it
    means the run never started.
    """


class WorkspaceError(Exception):
    """Raised when a required output directory or File Geodatabase cannot be created.

    Typically caused by insufficient filesystem permissions or a path that
    refers to a non-existent parent directory.
    """


class ExtractionError(Exception):
    """Raised when a county archive cannot be unpacked to the temp staging folder.

    Wraps ``OSError`` and ``shutil.ReadError`` so callers do not need to
    import ``shutil`` to handle extraction failures.
    """


class GISProcessingError(Exception):
    """Raised when an ArcPy geoprocessing operation fails unrecoverably.

    Wraps ``arcpy.ExecuteError`` so callers in ``main.py`` do not need to
    import arcpy to handle GIS failures.  Only raised when the failure
    prevents the current state from completing; non-fatal per-state errors
    are logged and skipped instead.
    """
