"""Typed descriptor for an ArcGIS feature class field.

``arcpy.management.AddFields()`` expects a list-of-lists where each inner list
is positional with no named parameters.  ``FieldDefinition`` wraps those
positions as named, typed attributes so field schemas are self-documenting
and immune to accidental argument transposition.

Usage example::

    from field_definition import FieldDefinition

    f = FieldDefinition('mail_addr', 'TEXT', length=50)
    arcpy.management.AddFields(path, [f.to_list()])
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FieldDefinition:
    """Immutable descriptor for a single ArcGIS feature class field.

    Attributes:
        name: Field name as it will appear in the feature class schema.
        field_type: ArcGIS field type string (e.g. ``'TEXT'``, ``'DOUBLE'``,
            ``'LONG'``).
        alias: Optional human-readable display name shown in ArcGIS Pro table
            views.  Defaults to an empty string (no alias).
        length: Maximum character count for ``TEXT`` fields; ignored for
            numeric types.  ``None`` lets ArcPy apply its default length.
        domain: Optional coded-value or range domain name to attach to the
            field.  ``None`` means no domain.
        nullable: Controls null-value acceptance; ``''`` defers to the ArcPy
            default (nullable).
    """

    name: str
    field_type: str
    alias: str = ''
    length: int | None = None
    domain: str | None = None
    nullable: str = ''

    def to_list(self) -> list:
        """Return the positional list format required by ``arcpy.management.AddFields()``.

        Returns:
            A six-element list ``[name, field_type, alias, length, domain, nullable]``
            in the order ArcPy expects.
        """
        return [self.name, self.field_type, self.alias, self.length, self.domain, self.nullable]
