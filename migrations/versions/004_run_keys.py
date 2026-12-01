"""other people's SSH keys on a run's host

Revision ID: 004
Revises: 003
Create Date: 2026-11-30
"""
from alembic import op

revision = "004"
down_revision = "003"
branch_labels = None
depends_on = None

_ACTIONS = "'build', 'resume', 'release', 'release_and_build', 'delete_keypair'"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE experiments.run_keys (
            run_id       uuid        NOT NULL
                         REFERENCES experiments.runs (run_id) ON DELETE CASCADE,
            fingerprint  text        NOT NULL,
            public_key   text        NOT NULL,
            added_at     timestamptz NOT NULL DEFAULT now(),
            installed_at timestamptz,
            PRIMARY KEY (run_id, fingerprint)
        )
    """)
    op.execute(f"""
        ALTER TABLE audit.decisions
            DROP CONSTRAINT decisions_action_check,
            ADD CONSTRAINT decisions_action_check
                CHECK (action IN ({_ACTIONS}, 'add_ssh_keys'))
    """)
    _comment("run_id", "The run released, resumed, or given SSH keys.")
    _comment(
        "detail",
        "The agent's step, the run's state and failure, a revision's change, "
        "and the fingerprints of added SSH keys.",
    )


def downgrade() -> None:
    op.execute(f"""
        ALTER TABLE audit.decisions
            DROP CONSTRAINT decisions_action_check,
            ADD CONSTRAINT decisions_action_check CHECK (action IN ({_ACTIONS})) NOT VALID
    """)
    _comment("run_id", "The run released or resumed.")
    _comment("detail", "The agent's step, the run's state and failure, and a revision's change.")
    op.execute("DROP TABLE experiments.run_keys")


def _comment(column: str, says: str) -> None:
    op.execute(f"COMMENT ON COLUMN audit.decisions.{column} IS $${says}$$")
