"""Catálogo de produtos e avaliações de matching."""
import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "products",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("supplier_id", sa.String(32), sa.ForeignKey("suppliers.id"), nullable=False),
        sa.Column("supplier_sku", sa.String(100), nullable=False),
        sa.Column("manufacturer", sa.String(240)),
        sa.Column("manufacturer_code", sa.String(100)),
        sa.Column("ean", sa.String(14)),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("normalized_description", sa.Text(), nullable=False),
        sa.Column("category", sa.String(240)),
        sa.Column("vehicle_compatibility", sa.JSON(), nullable=False),
        sa.Column("technical_attributes", sa.JSON(), nullable=False),
        sa.Column("unit", sa.String(100)),
        sa.Column("packaging", sa.String(100)),
        sa.Column("units_per_package", sa.Numeric(16, 6)),
        sa.Column("alternate_codes", sa.JSON(), nullable=False),
        sa.Column("cross_references", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("supplier_id", "supplier_sku"),
    )
    op.create_table(
        "product_search_keys",
        sa.Column("key", sa.String(360), primary_key=True),
        sa.Column("product_id", sa.String(32), sa.ForeignKey("products.id"), primary_key=True),
    )
    op.create_table(
        "product_matches",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("product_a_id", sa.String(32), sa.ForeignKey("products.id"), nullable=False),
        sa.Column("product_b_id", sa.String(32), sa.ForeignKey("products.id"), nullable=False),
        sa.Column("assessment", sa.JSON(), nullable=False),
        sa.Column("review", sa.JSON()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("product_a_id", "product_b_id"),
    )
    op.create_index("ix_product_matches_product_b_id", "product_matches", ["product_b_id"])


def downgrade() -> None:
    op.drop_index("ix_product_matches_product_b_id", table_name="product_matches")
    op.drop_table("product_matches")
    op.drop_table("product_search_keys")
    op.drop_table("products")
