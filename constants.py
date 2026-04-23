"""Field schema definitions and name constants for the parcel pipeline.

``PARCEL_FIELDS`` and ``OVERLAP_FIELDS`` define every ArcGIS field added to
feature classes during processing.  Storing them here as ``FieldDefinition``
objects means the schema is declared once and referenced by name throughout
the codebase — renaming a field or changing its length requires a single edit
in this file rather than a grep across all components.

``DISSOLVE_EXCLUDE_FIELDS`` lists the geometry-management fields that ArcPy
injects into every feature class and that must be excluded from dissolve
operations to avoid duplicating geometry keys.

The ``*_FIELD`` string constants eliminate magic strings from component code
and provide a single authoritative location for field name changes.
"""

from field_definition import FieldDefinition

# Fields added to every merged state parcel feature class.
PARCEL_FIELDS: tuple[FieldDefinition, ...] = (
    FieldDefinition('gh_govt',         'TEXT',   length=10),   # government land flag
    FieldDefinition('gh_parcel_acres', 'DOUBLE'),              # computed parcel area in acres
    FieldDefinition('unit_nm',         'TEXT',   length=150),  # government unit name
    FieldDefinition('gh_govtype',      'TEXT',   length=150),  # government land type
    FieldDefinition('mail_addr',       'TEXT',   length=50),   # normalised mailing address
    FieldDefinition('overlap_perc',    'DOUBLE'),              # % of parcel covered by govt land
)

# Fields added to the dissolved intersection layer during overlap calculation.
OVERLAP_FIELDS: tuple[FieldDefinition, ...] = (
    FieldDefinition('overlap_acres', 'DOUBLE'),  # intersection area in acres
    FieldDefinition('overlap_perc',  'DOUBLE'),  # intersection as % of parcel area
)

# ArcPy injects these fields into every feature class; they must not be used
# as dissolve keys because they are unique per-feature and would prevent merging.
DISSOLVE_EXCLUDE_FIELDS: frozenset[str] = frozenset({'OBJECTID', 'Shape_Length', 'Shape_Area'})

# Field name constants — import these instead of using raw strings in components.
PARCEL_ID_FIELD       = 'parcel_id'       # unique parcel identifier
OVERLAP_PERC_FIELD    = 'overlap_perc'    # government overlap percentage
OVERLAP_ACRES_FIELD   = 'overlap_acres'   # government overlap area
GH_PARCEL_ACRES_FIELD = 'gh_parcel_acres' # total parcel area
MAIL_ADDR_FIELD       = 'mail_addr'       # normalised mailing address
MAIL_ZIP_FIELD        = 'MAIL_ZIP'        # source zip code field (CoreLogic schema)
