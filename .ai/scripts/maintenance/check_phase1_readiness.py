"""Read-only Phase-1 metadata check; no records, feature edits or migrations."""
import sys
from . import check_phase0_readiness as foundation

REQUIRED={**foundation.REQUIRED,
 "org_users":{"user_id","tenant_id","email","status"},
 "org_plans":foundation.REQUIRED["org_plans"]|{"status"},
 "org_devices":foundation.REQUIRED["org_devices"]|{"status","revoked_at","activation_claimed_at"},
 "org_licenses":foundation.REQUIRED["org_licenses"]|{"status","valid_from","valid_until"},
 "org_auth_sessions":foundation.REQUIRED["org_auth_sessions"]|{"user_id","created_at","revoked_at","session_expires_at","refresh_expires_at"},
 "mst_branch_products":foundation.REQUIRED["mst_branch_products"]|{"is_available"},
 "org_features":{"feature_id","feature_code","status","is_system_owner_only"},
 "org_plan_entitlements":{"plan_id","feature_id","is_enabled"},
 "org_user_branches":{"user_id","tenant_id","branch_id","role_code","status","access_from","access_until"},
 "mst_customers":{"customer_id","tenant_id","branch_id","status"},
 "mst_suppliers":{"supplier_id","tenant_id","client_record_id","record_version","supplier_code","supplier_name","contact_name","phone_e164","email","address_line","gstin","status"},
 "ops_documents":{"document_id","tenant_id","branch_id","doc_type","doc_number","request_key","doc_status","supplier_id","customer_id","created_by_user_id","document_note","subtotal_amount","grand_total_amount","posted_at"},
 "ops_document_items":{"line_id","document_id","tenant_id","branch_id","line_number","product_id","product_name_snapshot","unit_symbol_snapshot","quantity","unit_price","line_subtotal","line_total"},
 "inv_stock_movements":{"movement_id","document_id","document_line_id","tenant_id","branch_id","product_id","movement_type","quantity_change"},
 "inv_stock_balances":{"tenant_id","branch_id","product_id","on_hand_qty","balance_version"},
 "fin_payments":{"payment_id","document_id","tenant_id","branch_id","payment_request_key","direction","payment_method","payment_status","amount","confirmed_at"},
 "fin_cash_sessions":{"session_id","tenant_id","branch_id","drawer_code","opened_by_user_id","closed_by_user_id","opening_amount","counted_close_amount","session_status","closed_at"},
 "fin_cash_entries":{"cash_entry_id","session_id","tenant_id","branch_id","entry_key","entry_kind","direction","amount","source_payment_id","entered_by_user_id","note"}}
INDEXES=foundation.REQUIRED_INDEX|{
 ("mst_suppliers","uq_mst_supplier_tenant_code"),("mst_suppliers","uq_mst_supplier_tenant_client"),
 ("ops_documents","uq_ops_doc_branch_request"),("ops_documents","uq_ops_doc_branch_no"),
 ("ops_document_items","uq_ops_item_doc_line"),("inv_stock_movements","uq_inv_move_once"),
 ("inv_stock_balances","PRIMARY"),("fin_payments","uq_fin_pay_branch_request"),
 ("fin_cash_entries","uq_fin_ce_branch_key"),("fin_cash_entries","uq_fin_ce_source_payment")}


def main():
    print("KALLAH PHASE1 READINESS - READ-ONLY METADATA; NO DDL OR BUSINESS RECORDS")
    try:
        ok=foundation.check(REQUIRED,INDEXES)
    except foundation.DiagnosticRequired as error:
        print("PHASE1_DIAGNOSTIC_REQUIRED category="+error.category+" stage="+error.stage,file=sys.stderr)
        print("Schema UNKNOWN; inspect configuration/connectivity/permissions privately.",file=sys.stderr)
        return 2
    print("PHASE1_METADATA_READY" if ok else "PHASE1_METADATA_GAPS_OR_NOT_VISIBLE")
    print("Metadata is not migration correctness, backup, grants, stock baseline or licensed end-to-end acceptance.")
    return 0 if ok else 1

if __name__=='__main__':raise SystemExit(main())
