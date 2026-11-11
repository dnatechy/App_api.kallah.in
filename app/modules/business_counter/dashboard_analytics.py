"""Read-only exact Dashboard aggregates from the same bounded report sources."""
from datetime import datetime, timedelta, timezone

from app.core.errors import ApiError
from . import reports

CONTRACTS = {**reports.DASHBOARD_CONTRACTS, 'purchases': ('dashboard.view', 'purchase.history')}


def read(session, kind, *, period='today', date_from=None, date_to=None, trend='0'):
    if kind not in CONTRACTS:
        raise ApiError(404, 'DASHBOARD_SOURCE_UNAVAILABLE', 'Unsupported dashboard source')
    if (period not in ('today', 'last_7_days', 'last_30_days', 'custom')
            or trend not in ('0', '1') or (trend == '1' and kind != 'sales')):
        raise ApiError(400, 'INVALID_DASHBOARD_PERIOD', 'Invalid dashboard period or trend')
    today = datetime.now(timezone.utc).date()
    if period == 'custom':
        start, last = reports._date(date_from).date(), reports._date(date_to).date()
    else:
        if date_from is not None or date_to is not None:
            raise ApiError(400, 'INVALID_DASHBOARD_PERIOD', 'Preset periods do not accept custom dates')
        last = today
        start = today - timedelta(days={'today': 0, 'last_7_days': 6, 'last_30_days': 29}[period])
    if not 0 <= (last - start).days <= 30:
        raise ApiError(400, 'INVALID_DASHBOARD_PERIOD', 'Select at most 31 calendar dates')
    required = () if period == 'today' else ('dashboard.week_month_trends',)
    if period == 'custom':
        required += ('reports.date_range',)
    contracts = {kind: CONTRACTS[kind] + (('dashboard.week_month_trends',) if trend == '1' else ())}

    def summarize(metadata, records, digest, authorization):
        series = []
        # Zero days are known empty only after the ENTIRE bounded source read.
        # An empty source produces an empty chart, not a synthetic trend.
        if trend == '1' and records:
            amounts = {}
            for row in records:
                try:
                    day = datetime.fromisoformat(row['recorded_at']).date().isoformat()
                except (TypeError, ValueError):
                    raise ApiError(409, 'REPORT_RECONCILIATION_REQUIRED', 'Source timestamp requires review') from None
                if day < start.isoformat() or day > last.isoformat():
                    raise ApiError(409, 'REPORT_RECONCILIATION_REQUIRED', 'Source date differs from the requested period')
                value, count = amounts.get(day, (0, 0))
                amounts[day] = (value + int(row['amount_paise']), count + 1)
            for offset in range((last - start).days + 1):
                day = (start + timedelta(days=offset)).isoformat()
                value, count = amounts.get(day, (0, 0))
                series.append({'date': day, 'amount_paise': str(value), 'document_count': str(count)})
            if sum(int(p['amount_paise']) for p in series) != int(metadata['totals']['posted_gross_paise']):
                raise ApiError(409, 'REPORT_RECONCILIATION_REQUIRED', 'Dashboard buckets do not reconcile')
        return {'authorization': authorization, **metadata, 'period': period, 'complete': True, 'cached': False,
                'snapshot': digest, 'generated_at_utc': datetime.now(timezone.utc).isoformat(),
                'grain': 'day', 'trend_included': trend == '1', 'series': series}

    return reports._read(session, kind, contracts=contracts, date_from=start.isoformat(), date_to=last.isoformat(),
                         period_features=required, summarize=summarize)
