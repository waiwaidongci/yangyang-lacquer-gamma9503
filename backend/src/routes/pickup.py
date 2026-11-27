from typing import Any

from fastapi import APIRouter, Body, Query, Response

from src.controllers.dependencies import Actor, Db, Writer
from src.services import pickup_orders as service
from src.utils.csv_files import write_rows

router = APIRouter(tags=['pickup'])


@router.post('/pickup/evaluate')
@router.post('/pickup-probability/evaluate')
def evaluate(payload: dict, session: Db, actor: Actor):
    return service.evaluate_pickup_scenario(session, payload, actor)


@router.post('/pickup-orders', status_code=201)
@router.post('/pickup-orders/import', status_code=201)
@router.post('/pickup/orders', status_code=201)
@router.post('/pickup/import', status_code=201)
@router.post('/groups', status_code=201)
def create_order(payload: dict, session: Db, actor: Writer):
    return service.create_pickup_order(session, payload, actor)


@router.get('/pickup-orders')
@router.get('/pickup/orders')
@router.get('/groups')
def list_orders(session: Db, actor: Actor, pickable: bool = False, exportable: bool = False):
    return service.list_orders(session, only_pickable=pickable or exportable, actor=actor)


@router.get('/pickup-orders/export')
@router.get('/pickup-orders/export.csv')
@router.get('/pickup/export')
@router.get('/pickup/export.csv')
@router.get('/exports/pickup-orders')
@router.get('/exports/pickup-orders.csv')
@router.get('/export/pickup-orders')
@router.get('/export/pickup_orders')
def export_orders(session: Db, actor: Actor, format: str = Query(default='csv'),
                  fmt: str | None = Query(default=None)):
    rows = service.exportable_rows(session, actor)
    output_format = (fmt or format or 'csv').lower()
    if output_format in {'json', 'application/json'}:
        return {'rows': rows, 'count': len(rows), 'columns': service.PICKUP_EXPORT_COLUMNS}
    paused = [str(order.get("code") or order.get("id"))
              for order in service.list_orders(session, only_pickable=False, actor=actor)
              if order.get("status") == "paused"]
    response = Response(
        write_rows(service.PICKUP_EXPORT_COLUMNS, rows),
        media_type='text/csv',
        headers={'Content-Disposition': 'attachment; filename="pickup-orders-export.csv"'},
    )
    response.headers['X-Pickable-Count'] = str(len(rows))
    if paused:
        response.headers['X-Paused-Orders'] = ','.join(paused)
    return response


@router.get('/pickup-orders/{identifier}/basis')
@router.get('/pickup-orders/{identifier}/evidence')
@router.get('/pickup/orders/{identifier}/basis')
@router.get('/groups/{identifier}/basis')
def basis(identifier: str, session: Db, actor: Actor):
    return service.order_basis(session, identifier, actor)


@router.get('/pickup-orders/{identifier}/audit')
def audit_alias(identifier: str, session: Db, actor: Actor):
    return service.order_basis(session, identifier, actor)


@router.post('/pickup-orders/{identifier}/issue')
@router.post('/pickup-orders/{identifier}/reassess')
@router.post('/pickup/orders/{identifier}/issue')
@router.post('/groups/{identifier}/issue')
def issue(identifier: str, session: Db, actor: Writer, payload: dict | None = None,
          threshold: float | None = Query(default=None), version: int | None = Query(default=None)):
    data = dict(payload or {})
    if threshold is not None:
        data.setdefault('threshold', threshold)
    if version is not None:
        data.setdefault('version', version)
    return service.issue_pickup_order(session, identifier, data, actor)


@router.post('/pickup-orders/{identifier}/measurements', status_code=201)
@router.post('/pickup-orders/{identifier}/supplements', status_code=201)
@router.post('/pickup-orders/{identifier}/records', status_code=201)
@router.post('/pickup/orders/{identifier}/measurements', status_code=201)
@router.post('/groups/{identifier}/measurements', status_code=201)
def measurement(identifier: str, session: Db, actor: Writer, payload: Any = Body(...)):
    return service.record_measurement(session, identifier, payload, actor)


@router.post('/pickup-orders/{identifier}/pause')
@router.post('/pickup/orders/{identifier}/pause')
def pause(identifier: str, payload: dict | None, session: Db, actor: Writer):
    return service.pause_pickup_order(session, identifier, payload or {}, actor)


@router.post('/pickup-orders/{identifier}/resume')
@router.post('/pickup/orders/{identifier}/resume')
def resume(identifier: str, payload: dict | None, session: Db, actor: Writer):
    return service.resume_pickup_order(session, identifier, payload or {}, actor)


@router.post('/pickup-orders/{identifier}/receive')
@router.post('/pickup-orders/{identifier}/accept')
@router.post('/pickup-orders/{identifier}/pickup')
@router.post('/pickup/orders/{identifier}/receive')
@router.post('/groups/{identifier}/receive')
def receive(identifier: str, session: Db, actor: Actor, payload: dict | None = None,
            version: int | None = Query(default=None), all_dry: bool | None = Query(default=None),
            require_all_dry: bool | None = Query(default=None)):
    data = dict(payload or {})
    if version is not None:
        data.setdefault('version', version)
    if require_all_dry is not None:
        data.setdefault('require_all_dry', require_all_dry)
    if all_dry is not None:
        data.setdefault('require_all_dry', all_dry)
    return service.receive_pickup_order(session, identifier, data, actor)


@router.get('/pickup-orders/{identifier}')
@router.get('/pickup/orders/{identifier}')
@router.get('/groups/{identifier}')
def detail(identifier: str, session: Db, actor: Actor):
    return service.get_order(session, identifier, actor)
