"""Default-off paired reader on the existing private values/core application.

The established internal-ingress/OIDC invoker boundary is mandatory. This
factory does not authenticate a caller from headers or enable public ingress.
Local ASGI tests cannot certify Cloud Run caller authorization.
"""
from contextlib import asynccontextmanager
from time import perf_counter
from typing import Literal

from fastapi import Depends, HTTPException, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
import psycopg

from mfdataindia.api.app import _REQUEST_METRICS
from mfdataindia.datasets.policy import DatasetError
from mfdataindia.tagging.values_app import create_app as create_values_app
from . import contract, paired_reads as reads, read_schemas as s


def create_app(dsn=None, *, enable_paired_reads=False):
    """Opt-in is trusted Python configuration, never a request or environment flag."""
    if type(enable_paired_reads) is not bool:
        raise ValueError('INVALID_NSE_PAIRED_CONFIGURATION')
    app = create_values_app(dsn)
    if not enable_paired_reads:
        return app

    def run(callback):
        metrics = _REQUEST_METRICS.get()
        waiting = perf_counter()
        try:
            with app.state.db_pool.connection() as conn:
                started = perf_counter()
                if metrics is not None:
                    metrics.pool_wait_ms += (started - waiting) * 1000
                try:
                    with conn.transaction():
                        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                        conn.execute("SET LOCAL statement_timeout='10s'; SET LOCAL lock_timeout='5s'; "
                                     "SET LOCAL TIME ZONE 'UTC'; SET LOCAL DateStyle='ISO,YMD'")
                        return callback(conn)
                finally:
                    if metrics is not None:
                        metrics.db_ms += (perf_counter() - started) * 1000
        except reads.PairedReadError as error:
            reason = str(error)
            reason = reason if reason in reads.ERROR_CODES else 'NSE_PAIRED_READ_UNAVAILABLE'
            status = (409 if reason == 'NSE_PAIRED_HEAD_CHANGED' else 422 if reason in {
                'INVALID_NSE_PAIRED_QUERY', 'INVALID_NSE_PAIRED_CURSOR'} else 503)
            raise HTTPException(status, detail=reason) from None
        except (psycopg.Error, contract.ImportError, DatasetError, ValueError, TypeError, KeyError):
            raise HTTPException(503, detail='NSE_PAIRED_READ_UNAVAILABLE') from None

    previous_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with previous_lifespan(application):
            # Startup observation is required, and is not cached for requests.
            run(reads.verify_access)
            yield

    app.router.lifespan_context = lifespan
    previous_validation = app.exception_handlers[RequestValidationError]

    @app.exception_handler(RequestValidationError)
    async def validation(request, error):
        if request.url.path.startswith(reads.PREFIX + '/'):
            return JSONResponse(status_code=422, content={'detail': 'INVALID_NSE_PAIRED_QUERY'})
        return await previous_validation(request, error)

    def parameters(request: Request):
        keys = [key for key, _ in request.query_params.multi_items()]
        if len(keys) != len(set(keys)) or not set(keys) <= {'view', 'limit', 'cursor'}:
            raise HTTPException(422, detail='INVALID_NSE_PAIRED_QUERY')

    errors = {status: {'model': s.PairedError} for status in (409, 422, 503)}

    @app.get(reads.PREFIX + '/funds/{code}', response_model=s.PairedPage,
             responses=errors, dependencies=[Depends(parameters)])
    def fund(code: int = Path(gt=0, lt=2**31),
             view: Literal['confirmed', 'candidates'] = Query('confirmed'),
             limit: int = Query(50, ge=1, le=reads.MAX_PAGE),
             cursor: str | None = Query(None, min_length=1, max_length=reads.MAX_CURSOR_BYTES * 2)):
        return run(lambda conn: reads.page(conn, 'AMFI_VARIANT', str(code),
                                           view=view, limit=limit, cursor=cursor))

    @app.get(reads.PREFIX + '/families/{tlws_mf_id}', response_model=s.PairedPage,
             responses=errors, dependencies=[Depends(parameters)])
    def family(tlws_mf_id: str = Path(min_length=1, max_length=256, pattern=r'^[^\x00-\x1f\x7f]+$'),
               view: Literal['confirmed', 'candidates'] = Query('confirmed'),
               limit: int = Query(50, ge=1, le=reads.MAX_PAGE),
               cursor: str | None = Query(None, min_length=1, max_length=reads.MAX_CURSOR_BYTES * 2)):
        return run(lambda conn: reads.page(conn, 'PINNED_FAMILY', tlws_mf_id,
                                           view=view, limit=limit, cursor=cursor))

    return app


def create_enabled_app(dsn=None):
    """Explicit server-factory selection; deployment remains separately approved."""
    return create_app(dsn, enable_paired_reads=True)
