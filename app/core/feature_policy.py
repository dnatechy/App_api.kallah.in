"""Shared online feature decisions. Catalog eligibility never creates a grant.

Callers load current authenticated scope from their own trust domain. This
module neither provisions permissions nor issues offline authority.
"""
from dataclasses import dataclass
import hashlib
import re
import unicodedata


PLAN_LEVELS = {'mini': 1, 'silver': 2, 'gold': 3, 'diamond': 4}
MODULES = frozenset(('dashboard', 'sales', 'purchase', 'supplier', 'customer',
    'inventory', 'cash', 'assets', 'admin', 'expense', 'returns', 'employee',
    'orders', 'branches', 'reports', 'credit'))

# Original 15 feature groups keep their existing stable module keys.
# All additional groups (including Credit) come directly from org_features.
# Admin deliberately includes license.*
# and permissions.* as well as admin.*; prefix-only gates would miss them.
MODULE_GROUPS = {
    'Dashboard': 'dashboard', 'Sales & Billing': 'sales',
    'Purchase': 'purchase', 'Supplier': 'supplier',
    'Customer': 'customer', 'Inventory & Stock': 'inventory',
    'Cash Handling': 'cash', 'Asset & Maintenance': 'assets',
    'Admin': 'admin', 'Expense': 'expense',
    'Returns & Refunds': 'returns', 'Employee Management': 'employee',
    'Orders Management': 'orders', 'Branch Management': 'branches',
    'Reports & Analytics': 'reports', 'Credit': 'credit',
}


def module_from_group(group):
    """Stable module identity for EVERY distinct org_features.feature_group.

    Existing 15 names retain their historical ID and UI mapping. Other groups
    are not filtered: 'Credit' -> 'credit'. Complex/unicode names receive a
    deterministic hash suffix to avoid slug collisions and length overflow.
    """
    if not isinstance(group, str) or not group.strip():
        return 'uncategorized'
    group = group.strip()
    existing = MODULE_GROUPS.get(group)
    if existing is not None:
        return existing
    normalized = unicodedata.normalize('NFKD', group)
    ascii_name = normalized.encode('ascii', 'ignore').decode('ascii')
    slug = re.sub(r'[^a-z0-9]+', '_', ascii_name.lower()).strip('_')
    digest = hashlib.sha256(group.encode('utf-8')).hexdigest()[:10]
    # A single unseen word (Credit, etc.) can use its readable ID, unless it
    # clashes with one of the 15 legacy IDs (sales, supplier, admin ...).
    legacy_local_ids = {'administration', 'suppliers', 'customers',
                        'expenses', 'employees'}
    if (re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', group)
            and slug not in MODULES and slug not in legacy_local_ids
            and len(slug) <= 64):
        return slug
    return f"{(slug or 'group')[:53]}_{digest}"


def module_for_feature(feature):
    """Prefer the Hosting module identity; retain legacy mapping for old fixtures."""
    module_code = feature.get('module_code')
    if isinstance(module_code, str) and re.fullmatch(r'[a-z][a-z0-9_]{0,63}', module_code):
        return module_code
    group = feature.get('feature_group')
    if isinstance(group, str) and group.strip():
        return module_from_group(group)
    # Backward compatibility for synthetic records with no feature_group.
    prefix = (feature.get('feature_code') or '').split('.', 1)[0]
    if prefix in ('license', 'permissions'):
        return 'admin'
    return prefix if prefix in MODULES else module_from_group(group)


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason_code: str
    reason: str


def enabled(value):
    return value is True or value == 1 or value == '1'


def eligible_for_plan(feature, plan):
    try:
        floor = int(str(feature.get('min_plan_level')))
    except (ValueError, TypeError):
        return False
    return bool(plan and feature.get('status') == 'active'
                and not enabled(feature.get('is_system_owner_only'))
                and 1 <= floor <= 4
                and PLAN_LEVELS.get(plan.get('plan_code'), 0) >= floor)


def plan_feature_enabled(feature, plan, entitlement):
    return bool(plan and plan.get('status') == 'active'
                and eligible_for_plan(feature, plan) and enabled(entitlement))


def evaluate(feature, plan, entitlement, branch_override, roles, rules, *,
             tenant_id, branch_id, user_id, scope_active=True, module_override=None):
    """Plan -> branch -> current role/user; equal-priority denials win.

    Only rules for the exact tenant, current branch or tenant scope, current
    user or role scope, current role and exact feature can participate.
    System recovery must use its separate trust flow, never this business gate.
    """
    if not scope_active or not roles:
        return Decision(False, 'INACTIVE_SCOPE', 'Inactive scope or no current branch role')
    roles = {r.strip().lower() for r in roles if isinstance(r, str) and r.strip()}
    if not roles:
        return Decision(False, 'INACTIVE_SCOPE', 'Inactive scope or no current branch role')
    if feature.get('status') != 'active':
        return Decision(False, 'FEATURE_INACTIVE', 'Feature is inactive')
    if feature.get('module_status') not in (None, 'active'):
        return Decision(False, 'MODULE_DISABLED', 'Module is disabled in the platform catalogue')
    if enabled(feature.get('is_system_owner_only')):
        return Decision(False, 'SYSTEM_CONTROL', 'System control requires its separate recovery flow')
    if not plan or plan.get('status') != 'active':
        return Decision(False, 'LICENSE_OR_PLAN_INACTIVE', 'No current active licensed plan')
    if not eligible_for_plan(feature, plan):
        return Decision(False, 'PLAN_TIER_DENIED', 'Feature is outside the licensed plan tier')
    if not enabled(entitlement):
        return Decision(False, 'PLAN_ENTITLEMENT_REQUIRED', 'An explicit enabled plan entitlement is required')
    if module_override is not None and not enabled(module_override):
        return Decision(False, 'MODULE_DISABLED', 'Entire business module disabled for this branch')
    if branch_override is not None and not enabled(branch_override):
        return Decision(False, 'BRANCH_DISABLED', 'Feature disabled for this branch')
    owner = 'owner' in roles
    if not owner and feature.get('feature_code') == 'purchase.receive_post':
        return Decision(False, 'POSTING_POLICY_UNAPPROVED',
                        'Staff purchase posting requires separately approved limits and policy')
    if not owner and feature.get('feature_code') in ('purchase.create', 'purchase.draft_edit', 'purchase.draft_cancel'):
        roles = set(roles) & {'manager', 'senior_employee'}
        if not roles:
            return Decision(False, 'ROLE_ACTION_RESTRICTED', 'Current role is limited to explicitly granted Purchase reads')
    matches = [r for r in rules
               if r['tenant_id'] == tenant_id and r['branch_id'] in (0, branch_id)
               and r['user_id'] in (0, user_id)
               and isinstance(r.get('role_code'), str)
               and r['role_code'].strip().lower() in roles
               and r['feature_id'] == feature['feature_id']]
    if not matches:
        if owner:
            return Decision(True, 'OWNER_WITHIN_PLAN_BRANCH',
                            'Tenant Owner default within enabled plan and branch; no scoped override')
        return Decision(False, 'ROLE_GRANT_REQUIRED', 'An explicit current branch role grant is required')
    def rank(rule):
        return int(rule['branch_id'] != 0) * 2 + int(rule['user_id'] != 0)
    priority = max(map(rank, matches))
    allowed = all(enabled(r['is_allowed']) for r in matches if rank(r) == priority)
    return Decision(allowed, 'ROLE_GRANTED' if allowed else 'ROLE_DENIED',
                    'Authoritative scoped rule (deny wins at equal priority)')


def evaluate_catalog(features, plan, entitlements, branch_overrides, roles, rules,
                     module_overrides=None, **scope):
    module_overrides = module_overrides or {}
    decisions = {f['feature_code']: evaluate(f, plan, entitlements.get(f['feature_id']),
        branch_overrides.get(f['feature_id']), roles, rules,
        module_override=module_overrides.get(module_for_feature(f)), **scope) for f in features}
    # An action or alternate deep link cannot bypass its disabled module view.
    by_code = {feature['feature_code']: feature for feature in features}
    for code, decision in list(decisions.items()):
        prefix = code.split('.', 1)[0]
        parent = prefix + '.view'
        feature = by_code[code]
        if (decision.allowed and '.' in code and code != parent
                and module_for_feature(feature) == prefix):
            gate = decisions.get(parent)
            if gate is None or not gate.allowed:
                decisions[code] = Decision(False, 'PARENT_FEATURE_DENIED',
                                           'Parent module access is restricted')
    return decisions
