"""core communication

Revision ID: 0001
Revises: 
Create Date: 2026-12-31 10:04:59.356892
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0001'
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('audit_log',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('actor_id', sa.UUID(as_uuid=False), nullable=True),
    sa.Column('actor_account', sa.String(), nullable=True),
    sa.Column('action', sa.String(), nullable=False),
    sa.Column('object_kind', sa.String(), nullable=False),
    sa.Column('object_id', sa.String(), nullable=False),
    sa.Column('channel_id', sa.UUID(as_uuid=False), nullable=True),
    sa.Column('data', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('request_id', sa.String(), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_audit_log_actor_id'), 'audit_log', ['actor_id'], unique=False)
    op.create_index(op.f('ix_audit_log_at'), 'audit_log', ['at'], unique=False)
    op.create_index(op.f('ix_audit_log_channel_id'), 'audit_log', ['channel_id'], unique=False)
    op.create_table('connections',
    sa.Column('id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('person_id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('replica', sa.String(), nullable=False),
    sa.Column('client', sa.String(), nullable=False),
    sa.Column('seen_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    prefixes=['UNLOGGED']
    )
    op.create_index(op.f('ix_connections_person_id'), 'connections', ['person_id'], unique=False)
    op.create_index(op.f('ix_connections_replica'), 'connections', ['replica'], unique=False)
    op.create_table('persons',
    sa.Column('id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('kind', sa.String(), nullable=False),
    sa.Column('display_name', sa.String(), nullable=False),
    sa.Column('email', sa.String(), nullable=True),
    sa.Column('email_verified', sa.Boolean(), nullable=False),
    sa.Column('merged_into', sa.UUID(as_uuid=False), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('last_seen_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['merged_into'], ['persons.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_persons_email', 'persons', [sa.literal_column('lower(email)')], unique=False, postgresql_where=sa.text('email_verified'))
    op.create_table('broadcasts',
    sa.Column('id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('author_id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('client_id', sa.UUID(as_uuid=False), nullable=True),
    sa.Column('title', sa.String(), nullable=False),
    sa.Column('text', sa.Text(), nullable=False),
    sa.Column('priority', sa.String(), nullable=False),
    sa.Column('targets', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('ack_required', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('cancelled_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('cancelled_by', sa.UUID(as_uuid=False), nullable=True),
    sa.CheckConstraint("priority in ('info','warning','critical','emergency')", name='ck_broadcasts_priority'),
    sa.ForeignKeyConstraint(['author_id'], ['persons.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['cancelled_by'], ['persons.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('author_id', 'client_id', name='uq_broadcasts_client_id')
    )
    op.create_index(op.f('ix_broadcasts_expires_at'), 'broadcasts', ['expires_at'], unique=False)
    op.create_table('channels',
    sa.Column('id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('kind', sa.String(), nullable=False),
    sa.Column('slug', sa.String(), nullable=True),
    sa.Column('name', sa.String(), nullable=False),
    sa.Column('topic', sa.Text(), nullable=False),
    sa.Column('scope', sa.String(), nullable=True),
    sa.Column('entity', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('external_key', sa.String(), nullable=True),
    sa.Column('direct_key', sa.String(), nullable=True),
    sa.Column('default_subscribed', sa.Boolean(), nullable=False),
    sa.Column('retention_days', sa.Integer(), nullable=True),
    sa.Column('last_seq', sa.BigInteger(), nullable=False),
    sa.Column('purged_seq', sa.BigInteger(), nullable=False),
    sa.Column('created_by', sa.UUID(as_uuid=False), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('last_message_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('archived_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("kind in ('public','restricted','private','direct','group','announcement','feed','argus')", name='ck_channels_kind'),
    sa.ForeignKeyConstraint(['created_by'], ['persons.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('direct_key'),
    sa.UniqueConstraint('external_key'),
    sa.UniqueConstraint('slug')
    )
    op.create_index('ix_channels_entity', 'channels', [sa.literal_column("(entity->>'uid')")], unique=False)
    op.create_index(op.f('ix_channels_scope'), 'channels', ['scope'], unique=False)
    op.create_table('identities',
    sa.Column('issuer', sa.String(), nullable=False),
    sa.Column('subject', sa.String(), nullable=False),
    sa.Column('person_id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('login', sa.String(), nullable=True),
    sa.Column('linked_by', sa.String(), nullable=False),
    sa.Column('linked_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['person_id'], ['persons.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('issuer', 'subject')
    )
    op.create_index(op.f('ix_identities_person_id'), 'identities', ['person_id'], unique=False)
    op.create_table('link_codes',
    sa.Column('code_hash', sa.String(), nullable=False),
    sa.Column('person_id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['person_id'], ['persons.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('code_hash')
    )
    op.create_index(op.f('ix_link_codes_person_id'), 'link_codes', ['person_id'], unique=False)
    op.create_table('person_rights',
    sa.Column('person_id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('issuer', sa.String(), nullable=False),
    sa.Column('scopes', postgresql.ARRAY(sa.String()), nullable=False),
    sa.Column('capabilities', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('is_admin', sa.Boolean(), nullable=False),
    sa.Column('seen_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['person_id'], ['persons.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('person_id', 'issuer')
    )
    op.create_table('service_tokens',
    sa.Column('id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('person_id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('token_hash', sa.String(), nullable=False),
    sa.Column('scopes', postgresql.ARRAY(sa.String()), nullable=False),
    sa.Column('channel_ids', postgresql.ARRAY(sa.UUID(as_uuid=False)), nullable=False),
    sa.Column('message_types', postgresql.ARRAY(sa.String()), nullable=False),
    sa.Column('may_broadcast', sa.Boolean(), nullable=False),
    sa.Column('created_by', sa.UUID(as_uuid=False), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_used_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['created_by'], ['persons.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['person_id'], ['persons.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('token_hash')
    )
    op.create_index(op.f('ix_service_tokens_person_id'), 'service_tokens', ['person_id'], unique=False)
    op.create_table('broadcast_receipts',
    sa.Column('broadcast_id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('person_id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('delivered_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('acknowledged_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['broadcast_id'], ['broadcasts.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['person_id'], ['persons.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('broadcast_id', 'person_id')
    )
    op.create_table('memberships',
    sa.Column('channel_id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('person_id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('role', sa.String(), nullable=False),
    sa.Column('subscribed', sa.Boolean(), nullable=False),
    sa.Column('favorite', sa.Boolean(), nullable=False),
    sa.Column('notify', sa.String(), nullable=False),
    sa.Column('muted_until', sa.DateTime(timezone=True), nullable=True),
    sa.Column('visible_from_seq', sa.BigInteger(), nullable=False),
    sa.Column('last_read_seq', sa.BigInteger(), nullable=False),
    sa.Column('last_delivered_seq', sa.BigInteger(), nullable=False),
    sa.Column('joined_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("notify in ('all','mentions','none')", name='ck_memberships_notify'),
    sa.CheckConstraint("role in ('member','publisher','moderator','owner')", name='ck_memberships_role'),
    sa.ForeignKeyConstraint(['channel_id'], ['channels.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['person_id'], ['persons.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('channel_id', 'person_id')
    )
    op.create_index(op.f('ix_memberships_person_id'), 'memberships', ['person_id'], unique=False)
    op.create_table('messages',
    sa.Column('id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('channel_id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('seq', sa.BigInteger(), nullable=False),
    sa.Column('change_seq', sa.BigInteger(), nullable=False),
    sa.Column('type', sa.String(), nullable=False),
    sa.Column('schema_version', sa.Integer(), nullable=False),
    sa.Column('author_id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('client_id', sa.UUID(as_uuid=False), nullable=True),
    sa.Column('text', sa.Text(), nullable=False),
    sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('severity', sa.String(), nullable=True),
    sa.Column('priority', sa.String(), nullable=True),
    sa.Column('refs', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('source', sa.String(), nullable=True),
    sa.Column('event_id', sa.String(), nullable=True),
    sa.Column('correlation_id', sa.String(), nullable=True),
    sa.Column('actions', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('thread_id', sa.UUID(as_uuid=False), nullable=True),
    sa.Column('reply_to', sa.UUID(as_uuid=False), nullable=True),
    sa.Column('reply_count', sa.Integer(), nullable=False),
    sa.Column('last_reply_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('revision', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('edited_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('deleted_by', sa.UUID(as_uuid=False), nullable=True),
    sa.Column('search', postgresql.TSVECTOR(), sa.Computed("to_tsvector('simple', text)", persisted=True), nullable=True),
    sa.ForeignKeyConstraint(['author_id'], ['persons.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['channel_id'], ['channels.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['deleted_by'], ['persons.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['reply_to'], ['messages.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['thread_id'], ['messages.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('author_id', 'client_id', name='uq_messages_client_id'),
    sa.UniqueConstraint('channel_id', 'seq', name='uq_messages_channel_seq')
    )
    op.create_index('ix_messages_channel_change', 'messages', ['channel_id', 'change_seq'], unique=False)
    op.create_index('ix_messages_created', 'messages', ['created_at'], unique=False)
    op.create_index('ix_messages_refs', 'messages', ['refs'], unique=False, postgresql_using='gin', postgresql_ops={'refs': 'jsonb_path_ops'})
    op.create_index('ix_messages_search', 'messages', ['search'], unique=False, postgresql_using='gin')
    op.create_index('ix_messages_thread', 'messages', ['thread_id', 'seq'], unique=False)
    op.create_index('uq_messages_event', 'messages', ['channel_id', 'source', 'event_id'], unique=True, postgresql_where=sa.text('event_id is not null'))
    op.create_table('attachments',
    sa.Column('id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('channel_id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('message_id', sa.UUID(as_uuid=False), nullable=True),
    sa.Column('uploaded_by', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('name', sa.String(), nullable=False),
    sa.Column('media_type', sa.String(), nullable=False),
    sa.Column('size', sa.BigInteger(), nullable=False),
    sa.Column('sha256', sa.String(), nullable=False),
    sa.Column('storage_key', sa.String(), nullable=False),
    sa.Column('position', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['channel_id'], ['channels.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['message_id'], ['messages.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['uploaded_by'], ['persons.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_attachments_channel_id'), 'attachments', ['channel_id'], unique=False)
    op.create_index(op.f('ix_attachments_message_id'), 'attachments', ['message_id'], unique=False)
    op.create_table('broadcast_targets',
    sa.Column('broadcast_id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('channel_id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('message_id', sa.UUID(as_uuid=False), nullable=True),
    sa.ForeignKeyConstraint(['broadcast_id'], ['broadcasts.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['channel_id'], ['channels.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['message_id'], ['messages.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('broadcast_id', 'channel_id')
    )
    op.create_index(op.f('ix_broadcast_targets_channel_id'), 'broadcast_targets', ['channel_id'], unique=False)
    op.create_table('mentions',
    sa.Column('message_id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('person_id', sa.UUID(as_uuid=False), nullable=False),
    sa.ForeignKeyConstraint(['message_id'], ['messages.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['person_id'], ['persons.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('message_id', 'person_id')
    )
    op.create_index(op.f('ix_mentions_person_id'), 'mentions', ['person_id'], unique=False)
    op.create_table('message_revisions',
    sa.Column('message_id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('revision', sa.Integer(), nullable=False),
    sa.Column('text', sa.Text(), nullable=False),
    sa.Column('replaced_by', sa.UUID(as_uuid=False), nullable=True),
    sa.Column('replaced_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['message_id'], ['messages.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['replaced_by'], ['persons.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('message_id', 'revision')
    )
    op.create_table('notifications',
    sa.Column('id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('person_id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('kind', sa.String(), nullable=False),
    sa.Column('channel_id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('message_id', sa.UUID(as_uuid=False), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('read_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['channel_id'], ['channels.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['message_id'], ['messages.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['person_id'], ['persons.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('person_id', 'message_id', name='uq_notifications_message')
    )
    op.create_index(op.f('ix_notifications_channel_id'), 'notifications', ['channel_id'], unique=False)
    op.create_index('ix_notifications_person', 'notifications', ['person_id', 'created_at'], unique=False)
    op.create_table('reactions',
    sa.Column('message_id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('person_id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('emoji', sa.String(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['message_id'], ['messages.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['person_id'], ['persons.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('message_id', 'person_id', 'emoji')
    )

    # The audit log only grows. The retention job (app/maintenance.py) says so in its own transaction before it removes
    # what is past its time; nothing else may, whatever the program does.
    op.execute("""
        create function audit_log_guard() returns trigger language plpgsql as $$
        begin
            if tg_op = 'DELETE' and current_setting('connect.audit_retention', true) = 'on' then
                return old;
            end if;
            raise exception 'the audit log cannot be changed (%)', tg_op;
        end $$
    """)
    op.execute("create trigger audit_log_rows before update or delete on audit_log for each row execute function audit_log_guard()")
    op.execute("create trigger audit_log_table before truncate on audit_log for each statement execute function audit_log_guard()")


def downgrade() -> None:
    op.drop_table('reactions')
    op.drop_index('ix_notifications_person', table_name='notifications')
    op.drop_index(op.f('ix_notifications_channel_id'), table_name='notifications')
    op.drop_table('notifications')
    op.drop_table('message_revisions')
    op.drop_index(op.f('ix_mentions_person_id'), table_name='mentions')
    op.drop_table('mentions')
    op.drop_index(op.f('ix_broadcast_targets_channel_id'), table_name='broadcast_targets')
    op.drop_table('broadcast_targets')
    op.drop_index(op.f('ix_attachments_message_id'), table_name='attachments')
    op.drop_index(op.f('ix_attachments_channel_id'), table_name='attachments')
    op.drop_table('attachments')
    op.drop_index('uq_messages_event', table_name='messages', postgresql_where=sa.text('event_id is not null'))
    op.drop_index('ix_messages_thread', table_name='messages')
    op.drop_index('ix_messages_search', table_name='messages', postgresql_using='gin')
    op.drop_index('ix_messages_refs', table_name='messages', postgresql_using='gin', postgresql_ops={'refs': 'jsonb_path_ops'})
    op.drop_index('ix_messages_created', table_name='messages')
    op.drop_index('ix_messages_channel_change', table_name='messages')
    op.drop_table('messages')
    op.drop_index(op.f('ix_memberships_person_id'), table_name='memberships')
    op.drop_table('memberships')
    op.drop_table('broadcast_receipts')
    op.drop_index(op.f('ix_service_tokens_person_id'), table_name='service_tokens')
    op.drop_table('service_tokens')
    op.drop_table('person_rights')
    op.drop_index(op.f('ix_link_codes_person_id'), table_name='link_codes')
    op.drop_table('link_codes')
    op.drop_index(op.f('ix_identities_person_id'), table_name='identities')
    op.drop_table('identities')
    op.drop_index(op.f('ix_channels_scope'), table_name='channels')
    op.drop_index('ix_channels_entity', table_name='channels')
    op.drop_table('channels')
    op.drop_index(op.f('ix_broadcasts_expires_at'), table_name='broadcasts')
    op.drop_table('broadcasts')
    op.drop_index('ix_persons_email', table_name='persons', postgresql_where=sa.text('email_verified'))
    op.drop_table('persons')
    op.drop_index(op.f('ix_connections_replica'), table_name='connections')
    op.drop_index(op.f('ix_connections_person_id'), table_name='connections')
    op.drop_table('connections')
    op.drop_index(op.f('ix_audit_log_channel_id'), table_name='audit_log')
    op.drop_index(op.f('ix_audit_log_at'), table_name='audit_log')
    op.drop_index(op.f('ix_audit_log_actor_id'), table_name='audit_log')
    op.drop_table('audit_log')
    op.execute('drop function audit_log_guard()')
