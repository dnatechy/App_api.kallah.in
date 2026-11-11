"""Read-only reconciliation of existing cash-paid Expense references."""
from sqlalchemy import text
from app.modules.phase1.service import paise


def expense_entry_valid(db, scope, entry):
    eid = entry.get('source_expense_id')
    if (eid is None or entry.get('source_payment_id') is not None or
            entry['direction'] != 'out'):
        return False
    expense = db.execute(text('''SELECT expense_status,paid_method,paid_at,amount,tax_amount
        FROM fin_expenses WHERE tenant_id=:tid AND branch_id=:bid AND expense_id=:eid'''),
        {**scope, 'eid': eid}).mappings().first()
    if (expense is None or expense['expense_status'] != 'paid' or
            expense['paid_method'] != 'cash' or expense['paid_at'] is None or
            paise(expense['tax_amount']) != 0 or paise(expense['amount']) <= 0 or
            paise(expense['amount']) != paise(entry['amount'])):
        return False
    # A retained payment reference may debit the drawer exactly once.
    return db.execute(text('''SELECT COUNT(*) FROM fin_cash_entries
        WHERE tenant_id=:tid AND branch_id=:bid AND source_expense_id=:eid'''),
        {**scope, 'eid': eid}).scalar() == 1
