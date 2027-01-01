"""Read-only model for the replica of the SDE database (EVE's static item data).

One database serves every market: what an item is does not depend on where it is sold. The SDE
builder (a separate repository) owns this schema; the model maps only the columns the API reads.
tests/fixtures/sde_schema.sql holds the upstream DDL.
"""

from sqlalchemy import Boolean, Integer, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class SdeBase(DeclarativeBase):
    pass


class SdeType(SdeBase):
    """One published item type."""

    __tablename__ = "sdetypes"

    type_id: Mapped[int] = mapped_column("typeID", Integer, primary_key=True)
    # Not unique: a few types share a name.
    type_name: Mapped[str | None] = mapped_column("typeName", String)
    # 1 when a published blueprint makes the type and it is practical to build, so faction modules
    # are 0. NULL for some types (gases).
    is_buildable: Mapped[bool | None] = mapped_column(Boolean)
