"""analytics: the series shared with txwtf under txwtf's names (P11 section 6.2)

Revision ID: 0005
Revises: 0004
Created: 2026-12-05

The stored samples are renamed, so history reads under the new names:
users -> sessions.active, country.<cc> -> sessions.active{country=<cc>} (? -> ZZ),
client.<tag> -> clients{family=<tag>}, connections.<proto> -> connections.live{proto=<proto>},
logins -> logins{result=ok}, bytes_in/bytes_out -> bytes.in/bytes.out,
blocked.flood/blocked.ban -> refusals{reason=rate_limit|ban}, refusal.<reason> ->
refusals{reason=<reason>} (banned -> ban, location -> country). refusal.flood and refusal.banned
are dropped: blocked.flood held them (with flood control's dropped messages), and blocked.ban was
refusal.banned. Data only; the schema is unchanged.
"""

import sqlalchemy as sa
from alembic import op

revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None

METRIC_MAX = 128  # analytics.metric's length
RENAMED = {
    'users': 'sessions.active',
    'connections.nmdc': 'connections.live{proto=nmdc}',
    'connections.nmdcs': 'connections.live{proto=nmdcs}',
    'logins': 'logins{result=ok}',
    'bytes_in': 'bytes.in',
    'bytes_out': 'bytes.out',
    'blocked.flood': 'refusals{reason=rate_limit}',
    'blocked.ban': 'refusals{reason=ban}',
}
DROPPED = ('refusal.flood', 'refusal.banned')
REASONS = {'flood': 'rate_limit', 'banned': 'ban', 'location': 'country'}

analytics = sa.table('analytics', sa.column('metric', sa.String))


def new_name(metric: str):
    if metric in RENAMED:
        return RENAMED[metric]
    if metric.startswith('country.'):
        cc = metric[len('country.'):]
        return 'sessions.active{country=%s}' % ('ZZ' if cc == '?' else cc)
    if metric.startswith('client.'):
        return 'clients{family=%s}' % metric[len('client.'):]
    if metric.startswith('refusal.'):
        reason = metric[len('refusal.'):]
        return 'refusals{reason=%s}' % REASONS.get(reason, reason)
    return None


def old_name(metric: str):
    back = {v: k for k, v in RENAMED.items()}
    if metric in back:
        return back[metric]
    for prefix, old in (('sessions.active{country=', 'country.'), ('clients{family=', 'client.'),
                        ('refusals{reason=', 'refusal.')):
        if metric.startswith(prefix) and metric.endswith('}'):
            value = metric[len(prefix):-1]
            if old == 'country.' and value == 'ZZ':
                value = '?'
            if old == 'refusal.':
                value = {v: k for k, v in REASONS.items()}.get(value, value)
            return old + value
    return None


def _rename(names) -> None:
    conn = op.get_bind()
    metrics = [r[0] for r in conn.execute(sa.select(analytics.c.metric).distinct())]
    mapping = {}
    for m in metrics:
        n = names(m)
        if n is not None and n != m:
            mapping[m] = n[:METRIC_MAX]
    if mapping:  # one pass over the table
        conn.execute(analytics.update()
                     .where(analytics.c.metric.in_(list(mapping)))
                     .values(metric=sa.case(mapping, value=analytics.c.metric)))


def upgrade() -> None:
    conn = op.get_bind()
    conn.execute(analytics.delete().where(analytics.c.metric.in_(DROPPED)))
    _rename(new_name)


def downgrade() -> None:
    # The new total of logins (with the failed ones) would mix with the old one, which had none.
    op.get_bind().execute(analytics.delete().where(analytics.c.metric == 'logins'))
    _rename(old_name)
