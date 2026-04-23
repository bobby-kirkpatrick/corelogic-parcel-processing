"""Configuration loader and validator for the parcel processing pipeline.

Configuration is split across two sources:

* ``.env`` (or environment variables) — secrets and machine-specific paths
  that must not be committed to version control.
* ``config.yaml`` — the static state registry mapping abbreviations to FIPS
  codes and SDE feature dataset names.

``load_config()`` merges both sources, validates that required paths exist on
disk, resolves government-land feature class paths from the SDE connection
string, and returns a single ``dict`` that the rest of the pipeline consumes.

Typical usage::

    from config_manager import load_config
    config = load_config()
"""

import os
import logging
from pathlib import Path

import yaml
from dotenv import load_dotenv

from exceptions import ConfigValidationError

logger = logging.getLogger(__name__)

_CONFIG_YAML = Path(__file__).parent / 'config.yaml'


def load_config() -> dict:
    """Load, validate, and assemble the full pipeline configuration.

    Reads environment variables (via ``.env`` if present), validates all
    required keys and filesystem paths, then builds government-land ArcPy
    paths for every active state from the SDE connection template.

    Active states are determined by the ``ACTIVE_STATES`` environment variable
    (comma-separated abbreviations).  If ``ACTIVE_STATES`` is empty or unset,
    all 50 states in ``config.yaml`` are included.

    Returns:
        A dict with three top-level keys:

        * ``'states'`` — ``{abbr: {'govt_land': '<arcpy_path>'}}``.
        * ``'acquisition_processing_parameters'`` — raw data location,
          workspace, and manifest paths.
        * ``'state_codes'`` — ``{abbr: fips_code}`` for every active state.

    Raises:
        ConfigValidationError: If any required environment variable is missing,
            a required directory does not exist, or ``ACTIVE_STATES`` contains
            an unrecognised state code.
    """
    load_dotenv()

    required_vars = ['RAW_DATA_LOCATION', 'DATA_WORKSPACE', 'PARCEL_MANIFEST', 'SDE_CONNECTION']
    missing = [v for v in required_vars if not os.getenv(v)]
    if missing:
        raise ConfigValidationError(f"Missing required environment variables: {', '.join(missing)}")

    raw_data        = os.environ['RAW_DATA_LOCATION']
    data_workspace  = os.environ['DATA_WORKSPACE']
    parcel_manifest = os.environ['PARCEL_MANIFEST']
    sde_connection  = os.environ['SDE_CONNECTION']
    active_states_env = os.getenv('ACTIVE_STATES', '').strip()

    _validate_filesystem_paths(raw_data, data_workspace, parcel_manifest, sde_connection)

    with open(_CONFIG_YAML, 'r') as f:
        state_registry: dict = yaml.safe_load(f)['states']

    if active_states_env:
        active_keys = [s.strip().upper() for s in active_states_env.split(',') if s.strip()]
        invalid = [s for s in active_keys if s not in state_registry]
        if invalid:
            raise ConfigValidationError(f"Unknown state codes in ACTIVE_STATES: {', '.join(invalid)}")
    else:
        active_keys = list(state_registry.keys())

    logger.info("Processing %d state(s): %s", len(active_keys), ', '.join(active_keys))

    states: dict[str, dict] = {}
    state_codes: dict[str, str] = {}
    for abbr in active_keys:
        entry = state_registry[abbr]
        sde_name = entry['sde_name']
        govt_land = os.path.join(
            sde_connection,
            f'entgdb.sde.{sde_name}',
            f'entgdb.sde.{abbr}_Government_Land',
        )
        states[abbr] = {'govt_land': govt_land}
        state_codes[abbr] = entry['fips']

    return {
        'states': states,
        'acquisition_processing_parameters': {
            'raw data location': raw_data,
            'data_workspace': data_workspace,
            'parcel_manifest': parcel_manifest,
        },
        'state_codes': state_codes,
    }


def _validate_filesystem_paths(
    raw_data: str,
    data_workspace: str,
    parcel_manifest: str,
    sde_connection: str,
) -> None:
    """Validate that required filesystem paths are accessible before the run starts.

    The SDE connection file is checked with a warning rather than an error
    because it may only be resolvable inside the ArcGIS Pro Python environment.

    Args:
        raw_data: Path to the CoreLogic raw data directory.
        data_workspace: Path to the output workspace directory.
        parcel_manifest: Path to the JSON manifest file (parent dir must exist).
        sde_connection: Path to the ArcGIS ``.sde`` connection file.

    Raises:
        ConfigValidationError: If ``raw_data`` or ``data_workspace`` are not
            accessible directories, or if the manifest's parent directory does
            not exist.
    """
    errors = []

    if not os.path.isdir(raw_data):
        errors.append(f"RAW_DATA_LOCATION is not an accessible directory: {raw_data}")

    if not os.path.isdir(data_workspace):
        errors.append(f"DATA_WORKSPACE is not an accessible directory: {data_workspace}")

    manifest_dir = os.path.dirname(parcel_manifest)
    if manifest_dir and not os.path.isdir(manifest_dir):
        errors.append(f"PARCEL_MANIFEST parent directory does not exist: {manifest_dir}")

    if not os.path.exists(sde_connection):
        logger.warning(
            "SDE_CONNECTION file not found at '%s' — ArcPy will validate at runtime",
            sde_connection,
        )

    if errors:
        raise ConfigValidationError("Configuration errors:\n  " + "\n  ".join(errors))
