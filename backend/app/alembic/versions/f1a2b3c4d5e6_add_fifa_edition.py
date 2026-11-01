"""Add fifa edition dimension and edition-scoped reference data

Revision ID: f1a2b3c4d5e6
Revises: e5f6a7b8c9d0
Create Date: 2026-11-01 19:00:00.000000

Hand-written on purpose: autogenerate does not reliably produce the partial
unique indexes or the FC 26 backfill (PLAN Part B).
"""
import uuid
from typing import NamedTuple

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'f1a2b3c4d5e6'
down_revision = 'e5f6a7b8c9d0'
branch_labels = None
depends_on = None

FC26_ID = uuid.UUID('11111111-1111-4111-8111-111111111111')
FC27_ID = uuid.UUID('22222222-2222-4222-8222-222222222222')

EDITIONS = (
    (FC26_ID, 'fc26', 'EA Sports FC 26', 2026, True, 1, 'manual'),
    (FC27_ID, 'fc27', 'EA Sports FC 27', 2027, False, 2, 'sofifa'),
)

EDITION_SCOPED_TABLES = ('fifaleague', 'fifateam', 'fifotecaroom', 'fifotecamatch')


class EditionIndex(NamedTuple):
    """Explicit constraint/index identities (no name interpolation)."""

    constraint: str
    table: str
    index_name: str


EDITION_INDEXES = (
    EditionIndex(
        'fk_fifaleague_edition_id', 'fifaleague', 'ix_fifaleague_edition_id'
    ),
    EditionIndex('fk_fifateam_edition_id', 'fifateam', 'ix_fifateam_edition_id'),
    EditionIndex(
        'fk_fifotecaroom_edition_id', 'fifotecaroom', 'ix_fifotecaroom_edition_id'
    ),
    EditionIndex(
        'fk_fifotecamatch_edition_id', 'fifotecamatch', 'ix_fifotecamatch_edition_id'
    ),
)


# Single-column table constructs, one per edition-scoped table. Kept explicit
# (rather than built from a loop) so no identifier name is ever interpolated
# into a statement.
FIFALEAGUE = sa.table('fifaleague', sa.column('edition_id'))
FIFATEAM = sa.table('fifateam', sa.column('edition_id'))
FIFOTECAROOM = sa.table('fifotecaroom', sa.column('edition_id'))
FIFOTECAMATCH = sa.table('fifotecamatch', sa.column('edition_id'))


def upgrade() -> None:
    # 1. fifaedition
    op.create_table(
        'fifaedition',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('code', sa.String(length=16), nullable=False),
        sa.Column('name', sa.String(length=64), nullable=False),
        sa.Column('season_year', sa.Integer(), nullable=False),
        sa.Column(
            'is_current', sa.Boolean(), nullable=False, server_default=sa.text('false')
        ),
        sa.Column('released_at', sa.Date(), nullable=True),
        sa.Column('sort_order', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('source', sa.String(length=16), nullable=False, server_default='manual'),
        sa.Column('source_version_id', sa.Integer(), nullable=True),
        sa.Column('source_scraped_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_fifaedition_code', 'fifaedition', ['code'], unique=True)

    # 2. exactly-one-current invariant
    op.create_index(
        'uq_fifaedition_one_current',
        'fifaedition',
        ['is_current'],
        unique=True,
        postgresql_where=sa.text('is_current'),
    )

    # 3. seed the two editions
    fifaedition_t = sa.table(
        'fifaedition',
        sa.column('id'),
        sa.column('code'),
        sa.column('name'),
        sa.column('season_year'),
        sa.column('is_current'),
        sa.column('sort_order'),
        sa.column('source'),
    )
    op.bulk_insert(
        fifaedition_t,
        [
            {
                'id': row[0],
                'code': row[1],
                'name': row[2],
                'season_year': row[3],
                'is_current': row[4],
                'sort_order': row[5],
                'source': row[6],
            }
            for row in EDITIONS
        ],
    )

    # 4-6. nullable edition columns on the four tables
    op.add_column('fifaleague', sa.Column('edition_id', sa.Uuid(), nullable=True))
    op.add_column(
        'fifaleague', sa.Column('sofifa_league_id', sa.Integer(), nullable=True)
    )
    op.add_column(
        'fifaleague',
        sa.Column('tier', sa.Integer(), nullable=False, server_default='1'),
    )
    op.add_column(
        'fifaleague',
        sa.Column(
            'is_spin_eligible',
            sa.Boolean(),
            nullable=False,
            server_default=sa.text('true'),
        ),
    )

    op.add_column('fifateam', sa.Column('edition_id', sa.Uuid(), nullable=True))
    op.add_column('fifateam', sa.Column('sofifa_team_id', sa.Integer(), nullable=True))
    op.add_column('fifateam', sa.Column('ea_overall', sa.Integer(), nullable=True))

    op.add_column('fifotecaroom', sa.Column('edition_id', sa.Uuid(), nullable=True))
    op.add_column('fifotecamatch', sa.Column('edition_id', sa.Uuid(), nullable=True))

    # 7. backfill — everything that exists today is FC 26
    fc26_subquery = (
        sa.select(fifaedition_t.c.id)
        .where(fifaedition_t.c.code == 'fc26')
        .scalar_subquery()
    )
    op.execute(FIFALEAGUE.update().values(edition_id=fc26_subquery))
    op.execute(FIFATEAM.update().values(edition_id=fc26_subquery))
    op.execute(FIFOTECAROOM.update().values(edition_id=fc26_subquery))
    op.execute(FIFOTECAMATCH.update().values(edition_id=fc26_subquery))

    # 8. drop the old global unique on fifaleague.name.
    #    There is no unique constraint on fifateam (PLAN RV4).
    op.drop_constraint('fifaleague_name_key', 'fifaleague', type_='unique')

    # 9. new uniques / partial uniques
    op.create_unique_constraint(
        'uq_fifaleague_edition_name_country',
        'fifaleague',
        ['edition_id', 'name', 'country'],
    )
    op.create_index(
        'uq_fifaleague_edition_sofifa',
        'fifaleague',
        ['edition_id', 'sofifa_league_id'],
        unique=True,
        postgresql_where=sa.text('sofifa_league_id IS NOT NULL'),
    )
    op.create_unique_constraint(
        'uq_fifateam_edition_league_name',
        'fifateam',
        ['edition_id', 'league_id', 'name'],
    )
    op.create_index(
        'uq_fifateam_edition_sofifa',
        'fifateam',
        ['edition_id', 'sofifa_team_id'],
        unique=True,
        postgresql_where=sa.text('sofifa_team_id IS NOT NULL'),
    )

    # 10. tighten to NOT NULL
    for table_name in EDITION_SCOPED_TABLES:
        op.alter_column(table_name, 'edition_id', nullable=False)

    # 11. foreign keys + indexes
    for entry in EDITION_INDEXES:
        op.create_foreign_key(
            entry.constraint,
            entry.table,
            'fifaedition',
            ['edition_id'],
            ['id'],
            ondelete='RESTRICT',
        )
        op.create_index(entry.index_name, entry.table, ['edition_id'])


def downgrade() -> None:
    # Refuse to drop the edition dimension while non-FC 26 data exists.
    conn = op.get_bind()

    def count_non_fc26(target: sa.sql.TableClause) -> int:
        count_query = (
            sa.select(sa.func.count())
            .select_from(target)
            .where(target.c.edition_id != FC26_ID)
        )
        return int(conn.scalar(count_query) or 0)

    non_fc26 = (
        count_non_fc26(FIFALEAGUE)
        + count_non_fc26(FIFATEAM)
        + count_non_fc26(FIFOTECAROOM)
        + count_non_fc26(FIFOTECAMATCH)
    )

    if non_fc26:
        raise RuntimeError(
            f'Refusing to downgrade: {non_fc26} row(s) reference a non-FC 26 '
            'edition. Delete non-FC 26 data first.'
        )

    for entry in EDITION_INDEXES:
        op.drop_index(entry.index_name, table_name=entry.table)
        op.drop_constraint(entry.constraint, entry.table, type_='foreignkey')

    op.drop_index('uq_fifateam_edition_sofifa', table_name='fifateam')
    op.drop_constraint('uq_fifateam_edition_league_name', 'fifateam', type_='unique')
    op.drop_index('uq_fifaleague_edition_sofifa', table_name='fifaleague')
    op.drop_constraint(
        'uq_fifaleague_edition_name_country', 'fifaleague', type_='unique'
    )

    op.create_unique_constraint('fifaleague_name_key', 'fifaleague', ['name'])

    op.drop_column('fifotecamatch', 'edition_id')
    op.drop_column('fifotecaroom', 'edition_id')
    op.drop_column('fifateam', 'ea_overall')
    op.drop_column('fifateam', 'sofifa_team_id')
    op.drop_column('fifateam', 'edition_id')
    op.drop_column('fifaleague', 'is_spin_eligible')
    op.drop_column('fifaleague', 'tier')
    op.drop_column('fifaleague', 'sofifa_league_id')
    op.drop_column('fifaleague', 'edition_id')

    op.drop_index('uq_fifaedition_one_current', table_name='fifaedition')
    op.drop_index('ix_fifaedition_code', table_name='fifaedition')
    op.drop_table('fifaedition')
