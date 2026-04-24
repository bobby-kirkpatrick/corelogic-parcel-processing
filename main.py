"""Entry point and orchestrator for the CoreLogic parcel processing pipeline.

Responsibilities:

* Parse CLI arguments (``--states``, ``--dry-run``, ``--log-level``).
* Load and validate configuration via ``config_manager.load_config()``.
* Construct a ``ProcessingContext`` and attach a ``Checkpoint`` instance.
* Run the five-stage pipeline in order:
  workspace setup → extraction → merge → field processing → overlap calculation.
* Write the parcel layer manifest on success.
* Translate domain exceptions into ``CRITICAL`` log messages and non-zero
  exit codes so callers (schedulers, CI) can detect failures reliably.

Usage::

    python main.py [--states STATE ...] [--workers N] [--dry-run] [--log-level LEVEL]
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time

from checkpoint import Checkpoint
from config_manager import load_config
from context import ProcessingContext
from exceptions import ConfigValidationError, ExtractionError, GISProcessingError, WorkspaceError
from extractor import CountyExtractor
from gis_processor import ParcelProcessor
from manifest_writer import ManifestWriter
from workspace_manager import WorkspaceManager


def _parse_args() -> argparse.Namespace:
    """Define and parse command-line arguments.

    Returns:
        Parsed namespace with attributes ``states``, ``dry_run``, and
        ``log_level``.
    """
    parser = argparse.ArgumentParser(
        description='CoreLogic parcel processing pipeline',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            'examples:\n'
            '  python main.py\n'
            '  python main.py --states AR KY TX\n'
            '  python main.py --workers 4\n'
            '  python main.py --workers 3 --states AR KY TX LA\n'
            '  python main.py --dry-run --states AR\n'
            '  python main.py --log-level DEBUG'
        ),
    )
    parser.add_argument(
        '--states', nargs='+', metavar='STATE',
        help='state abbreviations to process (overrides ACTIVE_STATES in .env)',
    )
    parser.add_argument(
        '--dry-run', action='store_true',
        help='log planned operations without executing any GIS or filesystem changes',
    )
    parser.add_argument(
        '--log-level', choices=['DEBUG', 'INFO', 'WARNING', 'ERROR'], default='INFO',
        help='logging verbosity (default: INFO)',
    )
    parser.add_argument(
        '--workers', type=int, default=1, metavar='N',
        help=(
            'number of states to process concurrently (default: 1). '
            'Extraction uses threads; GIS operations use separate processes, '
            'each requiring its own ArcGIS Pro licence. Recommended range: 2–4.'
        ),
    )
    return parser.parse_args()


def _configure_logging(log_level: str = 'INFO') -> None:
    """Configure the root logger with console and file handlers.

    Both handlers share the same format.  The log file is always written at
    the level specified; the console reflects the same level.

    Args:
        log_level: One of ``'DEBUG'``, ``'INFO'``, ``'WARNING'``, ``'ERROR'``.
    """
    logging.basicConfig(
        level=getattr(logging, log_level),
        format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler('parcel_processing.log', encoding='utf-8'),
        ],
    )


def _apply_state_filter(config: dict, states: list[str], logger: logging.Logger) -> dict | None:
    """Filter the loaded config to only the requested states.

    Args:
        config: Full config dict from ``load_config()``.
        states: List of state abbreviations from the ``--states`` CLI argument.
        logger: Logger for error output.

    Returns:
        The mutated config dict restricted to *states*, or ``None`` if any
        requested abbreviation is not recognised.
    """
    states = [s.upper() for s in states]
    valid   = set(config['state_codes'].keys())
    invalid = set(states) - valid
    if invalid:
        logger.error(
            "Unknown state code(s): %s — valid options are: %s",
            ', '.join(sorted(invalid)),
            ', '.join(sorted(valid)),
        )
        return None
    config['state_codes'] = {s: config['state_codes'][s] for s in states}
    config['states']      = {s: config['states'][s] for s in states if s in config['states']}
    return config


def acquire_parcels(config: dict, dry_run: bool = False, workers: int = 1) -> None:
    """Run the full parcel processing pipeline for the given configuration.

    Constructs a ``ProcessingContext``, attaches a ``Checkpoint``, and
    executes all pipeline stages in order.  Individual stage failures are
    either caught per-state (non-fatal) or allowed to propagate as domain
    exceptions (fatal).

    Args:
        config: Validated configuration dict from ``load_config()``.
        dry_run: When ``True``, all components log their intended actions but
            make no GIS or filesystem changes.
        workers: Maximum number of states to process concurrently.  ``1``
            (default) means strictly sequential execution.
    """
    ctx = ProcessingContext.from_config(config, dry_run=dry_run, parallel_workers=workers)

    checkpoint_path = os.path.join(ctx.data_workspace, f'parcel_checkpoint_{ctx.quarter}.json')
    ctx.checkpoint  = Checkpoint.load(checkpoint_path, dry_run=dry_run)

    WorkspaceManager(ctx).setup()
    CountyExtractor(ctx).extract()

    processor = ParcelProcessor(ctx)
    merged    = processor.merge_counties()
    processor.add_fields(merged)
    processor.calc_govt_overlap(merged)

    ManifestWriter(ctx).update()


def main() -> None:
    """Parse arguments, load config, and run the pipeline.

    Exits with a non-zero status code on any fatal error so that schedulers
    and CI systems can detect failures reliably.
    """
    args = _parse_args()
    _configure_logging(args.log_level)
    logger = logging.getLogger(__name__)

    try:
        config = load_config()
    except ConfigValidationError as e:
        logger.critical("Configuration is invalid — cannot start: %s", e)
        sys.exit(1)

    if args.states:
        config = _apply_state_filter(config, args.states, logger)
        if config is None:
            sys.exit(1)

    if args.dry_run:
        logger.info("DRY RUN mode — no files or GIS layers will be created or modified")

    if args.workers > 1:
        logger.info(
            "Parallel mode enabled — up to %d concurrent worker(s). "
            "Each GIS worker checks out its own ArcGIS Pro licence.",
            args.workers,
        )

    t0 = time.perf_counter()
    try:
        acquire_parcels(config, dry_run=args.dry_run, workers=args.workers)
    except WorkspaceError as e:
        logger.critical("Workspace setup failed: %s", e)
        sys.exit(1)
    except ExtractionError as e:
        logger.critical("County extraction failed: %s", e)
        sys.exit(1)
    except GISProcessingError as e:
        logger.critical("GIS processing failed: %s", e)
        sys.exit(1)

    logger.info("Run complete in %.1f seconds", time.perf_counter() - t0)


if __name__ == '__main__':
    main()
