from flask import Blueprint, g, request, make_response
from app.core.errors import ApiError
from app.core.response import success
from app.core.security import require_authentication
from . import service

blueprint = Blueprint('business_counter', __name__)


def query(*keys):
    if set(request.args) - set(keys) or any(len(request.args.getlist(k)) != 1 for k in request.args):
        raise ApiError(400, 'INVALID_INPUT', 'Unsupported or repeated filter; current scope required')
    return request.args.to_dict()


@blueprint.post('/business/operations')
@require_authentication
def operation():
    query()
    return success(service.post(g.auth_session, request.get_json(silent=True)))


@blueprint.get('/business/receipts/<operation_id>')
@require_authentication
def receipt(operation_id):
    query()
    return success(service.receipt(g.auth_session, operation_id))


@blueprint.get('/cash/sessions')
@require_authentication
def cash_sessions():
    return success(service.cash_sessions(g.auth_session, **query('before_session_id', 'limit')))


@blueprint.get('/cash/sessions/<int:session_id>/entries')
@require_authentication
def cash_entries(session_id):
    return success(service.cash_entries(g.auth_session, session_id, **query('after_entry_id', 'limit', 'snapshot')))


@blueprint.get('/sales')
@require_authentication
def sales():
    return success(service.sales(g.auth_session, **query('before_document_id', 'limit', 'search', 'status')))


@blueprint.get('/sales/<int:document_id>')
@require_authentication
def sale(document_id):
    query()
    return success(service.sale_detail(g.auth_session, document_id))


@blueprint.get('/sales/customers')
@require_authentication
def customers():
    return success(service.customers(g.auth_session, **query('after_customer_id', 'limit', 'search')))


@blueprint.get('/customers')
@require_authentication
def customer_directory():
    return success(service.customer_directory(g.auth_session, **query('after_customer_id', 'limit', 'search', 'status')))


@blueprint.get('/business/directories/<module>')
@require_authentication
def business_module_directory(module):
    from . import module_views
    return success(module_views.read(g.auth_session, module, **query('limit')))


@blueprint.get('/employees')
@require_authentication
def employees():
    return success(service.employees(g.auth_session, **query('after_assignment_id', 'limit', 'search')))


@blueprint.get('/assets')
@require_authentication
def assets():
    from .assets import directory
    return success(directory(g.auth_session, **query('after_asset_id', 'limit', 'search', 'status')))


@blueprint.get('/employees/<int:user_id>/profile')
@require_authentication
def employee_profile(user_id):
    from .employees import profile
    query()
    return success(profile(g.auth_session, user_id))


@blueprint.get('/employees/<int:user_id>/attendance')
@require_authentication
def employee_attendance(user_id):
    from .employees import attendance
    return success(attendance(g.auth_session, user_id, **query('before_attendance_id', 'limit')))


@blueprint.get('/employees/clock')
@require_authentication
def employee_clock():
    from .employees import clock
    query()
    return success(clock(g.auth_session))


@blueprint.get('/orders')
@require_authentication
def orders():
    from .orders import read
    return success(read(g.auth_session, **query('before_order_id', 'status', 'limit')))


@blueprint.get('/orders/<int:order_id>')
@require_authentication
def order_detail(order_id):
    from .orders import read
    query()
    return success(read(g.auth_session, order_id))


@blueprint.get('/expenses')
@require_authentication
def expenses():
    from .expenses import read
    return success(read(g.auth_session, **query('before_expense_id', 'status', 'search', 'limit')))


@blueprint.get('/reports/<kind>')
@require_authentication
def source_report(kind):
    from .reports import read
    return success(read(g.auth_session, kind, **query('date_from', 'date_to', 'offset', 'limit', 'snapshot')))


@blueprint.get('/reports/stock')
@require_authentication
def stock_report():
    from app.core.business_catalog import catalog
    return success(catalog(g.auth_session, _features=('reports.stock_on_hand', 'inventory.view'),
                           **query('after_product_id', 'limit')))


@blueprint.post('/reports/<kind>/export')
@require_authentication
def report_export(kind):
    from .report_export import read
    query()
    response = make_response(success(read(g.auth_session, kind, request.get_json(silent=True))))
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Pragma'] = 'no-cache'
    return response


@blueprint.get('/administration/activity')
@require_authentication
def business_activity():
    from .activity import read
    return success(read(g.auth_session, **query('before_record_id', 'limit')))


@blueprint.get('/dashboard/sources/<kind>')
@require_authentication
def dashboard_source(kind):
    from .reports import dashboard
    query()
    return success(dashboard(g.auth_session, kind))


@blueprint.get('/dashboard/analytics/<kind>')
@require_authentication
def dashboard_analytics(kind):
    from .dashboard_analytics import read
    response = make_response(success(read(g.auth_session, kind, **query('period','date_from','date_to','trend'))))
    response.headers['Cache-Control'] = 'no-store'
    return response


@blueprint.get('/expenses/<int:expense_id>')
@require_authentication
def expense_detail(expense_id):
    from .expenses import read
    query()
    return success(read(g.auth_session, expense_id))


@blueprint.get('/assets/<int:asset_id>')
@require_authentication
def asset_detail(asset_id):
    from .assets import detail
    query()
    return success(detail(g.auth_session, asset_id))


@blueprint.get('/assets/maintenance-queue')
@require_authentication
def maintenance_queue():
    from .maintenance_queue import read
    return success(read(g.auth_session, **query('before_maintenance_id', 'limit')))


@blueprint.get('/assets/<int:asset_id>/purchase-details')
@require_authentication
def asset_purchase_details(asset_id):
    from .assets import purchase_details
    query()
    return success(purchase_details(g.auth_session, asset_id))


@blueprint.get('/assets/<int:asset_id>/maintenance')
@require_authentication
def asset_maintenance(asset_id):
    from .assets import maintenance
    return success(maintenance(g.auth_session, asset_id, **query('before_maintenance_id', 'limit')))


@blueprint.get('/assets/<int:asset_id>/expenses')
@require_authentication
def asset_expenses(asset_id):
    from .assets import expenses
    return success(expenses(g.auth_session, asset_id, **query('after_expense_id', 'limit')))


@blueprint.get('/branches/profile')
@require_authentication
def branch_profile():
    from .branches import read
    query()
    return success(read(g.auth_session))


@blueprint.get('/branches/preferences/<section>')
@require_authentication
def branch_preferences(section):
    from .preferences import read
    query()
    return success(read(g.auth_session, section))


@blueprint.get('/branches/devices')
@require_authentication
def branch_devices():
    from .branch_devices import read
    return success(read(g.auth_session, **query('after_device_id', 'limit')))


@blueprint.get('/branches/staff')
@require_authentication
def branch_staff():
    from .branch_staff import read
    return success(read(g.auth_session, **query('after_assignment_id', 'limit')))


@blueprint.get('/returns')
@require_authentication
def return_register():
    from .returns import read
    return success(read(g.auth_session, **query('before_document_id', 'limit')))


@blueprint.get('/returns/<int:return_id>')
@require_authentication
def return_details(return_id):
    from .returns import read
    query()
    return success(read(g.auth_session, return_id))


@blueprint.get('/customers/<int:customer_id>')
@require_authentication
def customer_detail(customer_id):
    query()
    return success(service.customer_detail(g.auth_session, customer_id))


@blueprint.get('/customers/<int:customer_id>/history')
@require_authentication
def customer_history(customer_id):
    from .customer import history
    return success(history(g.auth_session, customer_id, **query('before_document_id', 'limit')))


@blueprint.get('/inventory/movements/<int:product_id>')
@require_authentication
def stock_movements(product_id):
    from app.core.business_catalog import movements
    return success(movements(g.auth_session, product_id, **query('before_movement_id', 'limit', 'expected_revision')))
